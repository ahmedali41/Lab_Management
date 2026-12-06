from datetime import datetime
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.db.models import User, QCLot, QCRun, Equipment, Machine, MachineException, MachineMessage, MachineTestMapping
from app.core.security import get_current_user
from app.services.rules_engine import evaluate_westgard
from app.services.audit import write_audit

router = APIRouter(prefix="/qc", tags=["Quality Control & Machines"])


@router.get("/lots")
def list_qc_lots(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lots = db.query(QCLot).filter(QCLot.lab_id == user.lab_id).all()
    return [
        {
            "id": l.id,
            "parameter_id": l.parameter_id,
            "parameter_name": l.parameter.name,
            "level": l.level,
            "lot_no": l.lot_no,
            "expiry_date": l.expiry_date.isoformat(),
            "target_mean": float(l.target_mean),
            "sd": float(l.sd),
        }
        for l in lots
    ]


class QCLotCreateIn(BaseModel):
    parameter_id: int
    level: str = "Level 1 (Normal)"
    lot_no: str
    expiry_date: str
    target_mean: float
    sd: float


@router.post("/lots")
def create_qc_lot(payload: QCLotCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from datetime import date as dt_date
    lot = QCLot(
        lab_id=user.lab_id,
        parameter_id=payload.parameter_id,
        level=payload.level,
        lot_no=payload.lot_no.strip(),
        expiry_date=dt_date.fromisoformat(payload.expiry_date),
        target_mean=Decimal(str(payload.target_mean)),
        sd=Decimal(str(payload.sd)),
    )
    db.add(lot)
    write_audit(db, user, "CREATE_QC_LOT", "qc_lot", lot.lot_no)
    db.commit()
    db.refresh(lot)
    return {"id": lot.id, "lot_no": lot.lot_no}


@router.get("/runs")
def list_qc_runs(
    lot_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(QCRun).filter(QCRun.lab_id == user.lab_id)
    if lot_id:
        q = q.filter(QCRun.lot_id == lot_id)
    runs = q.order_by(QCRun.run_at.desc()).limit(100).all()
    return [
        {
            "id": r.id,
            "lot_id": r.lot_id,
            "lot_no": r.lot.lot_no,
            "level": r.lot.level,
            "parameter_name": r.lot.parameter.name,
            "machine_name": r.machine.name if r.machine else "Manual",
            "target_mean": float(r.lot.target_mean),
            "sd": float(r.lot.sd),
            "obtained_value": float(r.obtained_value),
            "cv_pct": float(r.cv_pct) if r.cv_pct is not None else 0.0,
            "status": r.status,
            "westgard_rule": r.westgard_rule,
            "corrective_action": r.corrective_action,
            "run_at": r.run_at.isoformat(),
        }
        for r in runs
    ]


class AddQCRunRequest(BaseModel):
    lot_id: int
    machine_id: Optional[int] = None
    obtained_value: float
    corrective_action: Optional[str] = None


@router.post("/runs")
def add_qc_run(payload: AddQCRunRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lot = db.query(QCLot).filter(QCLot.id == payload.lot_id, QCLot.lab_id == user.lab_id).first()
    if not lot:
        raise HTTPException(status_code=404, detail="QC Lot not found")
    recent = db.query(QCRun).filter(QCRun.lot_id == lot.id).order_by(QCRun.run_at.desc()).limit(10).all()
    val = Decimal(str(payload.obtained_value))
    status_res, rule = evaluate_westgard(val, Decimal(lot.target_mean), Decimal(lot.sd), recent)
    cv = (Decimal(lot.sd) / Decimal(lot.target_mean) * Decimal("100")).quantize(Decimal("0.01")) if lot.target_mean else Decimal("0")
    run = QCRun(
        lab_id=user.lab_id,
        lot_id=lot.id,
        machine_id=payload.machine_id,
        obtained_value=val,
        cv_pct=cv,
        status=status_res,
        westgard_rule=rule,
        corrective_action=payload.corrective_action,
        performed_by=user.id,
    )
    db.add(run)
    write_audit(db, user, "ADD_QC_RUN", "qc_run", lot.lot_no, new_value=f"{val} ({status_res})")
    db.commit()
    db.refresh(run)
    return {"id": run.id, "status": run.status, "westgard_rule": run.westgard_rule}


@router.delete("/runs/{run_id}")
def delete_qc_run(run_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.query(QCRun).filter(QCRun.id == run_id, QCRun.lab_id == user.lab_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="QC run not found")
    db.delete(run)
    write_audit(db, user, "DELETE_QC_RUN", "qc_run", run_id)
    db.commit()
    return {"deleted": True}


@router.get("/summary")
def qc_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    runs = db.query(QCRun).filter(QCRun.lab_id == user.lab_id).all()
    return {
        "total": len(runs),
        "passed": sum(1 for r in runs if r.status == "Pass"),
        "warning": sum(1 for r in runs if r.status == "Warning"),
        "failed": sum(1 for r in runs if r.status == "Fail"),
    }


@router.get("/equipment")
def list_equipment(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {
            "id": e.id,
            "name": e.name,
            "model": e.model,
            "serial_no": e.serial_no,
            "status": e.status,
            "next_calibration_date": e.next_calibration_date.isoformat() if e.next_calibration_date else None,
            "next_maintenance_date": e.next_maintenance_date.isoformat() if e.next_maintenance_date else None,
        }
        for e in db.query(Equipment).filter(Equipment.lab_id == user.lab_id).all()
    ]


class EquipmentCreateIn(BaseModel):
    name: str
    model: Optional[str] = None
    serial_no: Optional[str] = None
    status: str = "Operational"


@router.post("/equipment")
def create_equipment(payload: EquipmentCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    eq = Equipment(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        model=payload.model,
        serial_no=payload.serial_no,
        status=payload.status,
    )
    db.add(eq)
    write_audit(db, user, "CREATE_EQUIPMENT", "equipment", eq.name)
    db.commit()
    db.refresh(eq)
    return {"id": eq.id, "name": eq.name}


@router.delete("/equipment/{eq_id}")
def delete_equipment(eq_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    eq = db.query(Equipment).filter(Equipment.id == eq_id, Equipment.lab_id == user.lab_id).first()
    if not eq:
        raise HTTPException(status_code=404, detail="Equipment not found")
    db.delete(eq)
    db.commit()
    return {"deleted": True}


@router.get("/machines")
def list_machines(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    machines = db.query(Machine).filter(Machine.lab_id == user.lab_id).all()
    exceptions = db.query(MachineException).filter(MachineException.lab_id == user.lab_id).order_by(MachineException.id.desc()).all()
    return {
        "machines": [
            {
                "id": m.id,
                "name": m.name,
                "connection_type": m.connection_type,
                "endpoint": m.endpoint,
                "status": m.status,
                "last_heartbeat": m.last_heartbeat.isoformat() if m.last_heartbeat else None,
            }
            for m in machines
        ],
        "exceptions": [
            {
                "id": ex.id,
                "exception_type": ex.exception_type,
                "raw_payload": ex.raw_payload,
                "status": ex.status,
                "created_at": ex.created_at.isoformat(),
            }
            for ex in exceptions
        ],
    }


class MachineCreateIn(BaseModel):
    name: str
    connection_type: str = "HL7 / TCP"
    endpoint: str = "127.0.0.1:5000"
    status: str = "Online"


@router.post("/machines")
def create_machine(payload: MachineCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = Machine(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        connection_type=payload.connection_type,
        endpoint=payload.endpoint,
        status=payload.status,
    )
    db.add(m)
    write_audit(db, user, "CREATE_MACHINE", "machine", m.name)
    db.commit()
    db.refresh(m)
    return {"id": m.id, "name": m.name}


@router.delete("/machines/{machine_id}")
def delete_machine(machine_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = db.query(Machine).filter(Machine.id == machine_id, Machine.lab_id == user.lab_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Machine not found")
    db.query(MachineTestMapping).filter(MachineTestMapping.machine_id == m.id).delete()
    db.query(MachineMessage).filter(MachineMessage.machine_id == m.id).update({"machine_id": None})
    db.query(MachineException).filter(MachineException.machine_id == m.id).update({"machine_id": None})
    db.query(QCRun).filter(QCRun.machine_id == m.id).update({"machine_id": None})
    db.delete(m)
    db.commit()
    return {"deleted": True}
