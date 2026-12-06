from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import (
    Machine,
    MachineException,
    MachineMessage,
    MachineTestMapping,
    Parameter,
    User,
)
from app.db.session import get_db
from app.services.audit import write_audit
from .service import ingest_machine_payload

router = APIRouter(prefix="/machine-integration", tags=["Machine Integration"])


class MachineStatusIn(BaseModel):
    status: str  # Online, Offline, Maintenance


class MappingCreateIn(BaseModel):
    machine_id: int
    machine_code: str
    parameter_id: int
    unit_override: Optional[str] = None


class IngestIn(BaseModel):
    machine_id: Optional[int] = None
    protocol: Optional[str] = None
    raw_payload: str


class ResolveExceptionIn(BaseModel):
    resolution: Optional[str] = "Resolved manually"


@router.get("/status")
def integration_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    machines = db.query(Machine).filter(Machine.lab_id == user.lab_id).all()
    mappings_count = db.query(MachineTestMapping).filter(MachineTestMapping.lab_id == user.lab_id).count()
    pending_exceptions = (
        db.query(MachineException)
        .filter(MachineException.lab_id == user.lab_id, MachineException.status == "Pending")
        .count()
    )
    messages_count = db.query(MachineMessage).filter(MachineMessage.lab_id == user.lab_id).count()
    return {
        "total_machines": len(machines),
        "online_machines": sum(1 for m in machines if m.status == "Online"),
        "mappings_count": mappings_count,
        "pending_exceptions": pending_exceptions,
        "messages_count": messages_count,
    }


@router.post("/machines/{machine_id}/heartbeat")
def machine_heartbeat(machine_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = db.query(Machine).filter(Machine.id == machine_id, Machine.lab_id == user.lab_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Machine not found")
    m.last_heartbeat = datetime.now(timezone.utc).replace(tzinfo=None)
    m.status = "Online"
    db.commit()
    return {"id": m.id, "status": m.status, "last_heartbeat": m.last_heartbeat.isoformat()}


@router.patch("/machines/{machine_id}/status")
def update_machine_status(
    machine_id: int,
    payload: MachineStatusIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    m = db.query(Machine).filter(Machine.id == machine_id, Machine.lab_id == user.lab_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Machine not found")
    m.status = payload.status
    write_audit(db, user, "UPDATE_MACHINE_STATUS", "machine", m.name, new_value=payload.status)
    db.commit()
    return {"id": m.id, "status": m.status}


@router.get("/mappings")
def list_mappings(
    machine_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(MachineTestMapping).filter(MachineTestMapping.lab_id == user.lab_id)
    if machine_id:
        q = q.filter(MachineTestMapping.machine_id == machine_id)
    rows = q.order_by(MachineTestMapping.id.desc()).all()
    return [
        {
            "id": r.id,
            "machine_id": r.machine_id,
            "machine_name": r.machine.name if r.machine else "",
            "machine_code": r.machine_code,
            "parameter_id": r.parameter_id,
            "parameter_name": r.parameter.name if r.parameter else "",
            "unit_override": r.unit_override,
        }
        for r in rows
    ]


@router.post("/mappings")
def create_mapping(payload: MappingCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = db.query(Machine).filter(Machine.id == payload.machine_id, Machine.lab_id == user.lab_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Machine not found")
    param = db.query(Parameter).filter(Parameter.id == payload.parameter_id, Parameter.lab_id == user.lab_id).first()
    if not param:
        raise HTTPException(status_code=404, detail="Parameter not found")
    code = payload.machine_code.strip()
    existing = (
        db.query(MachineTestMapping)
        .filter(MachineTestMapping.machine_id == m.id, MachineTestMapping.machine_code == code)
        .first()
    )
    if existing:
        existing.parameter_id = param.id
        existing.unit_override = payload.unit_override
        db.commit()
        return {"id": existing.id, "machine_code": existing.machine_code, "parameter_id": existing.parameter_id}

    mapping = MachineTestMapping(
        lab_id=user.lab_id,
        machine_id=m.id,
        machine_code=code,
        parameter_id=param.id,
        unit_override=payload.unit_override,
    )
    db.add(mapping)
    write_audit(db, user, "CREATE_MACHINE_MAPPING", "machine_mapping", f"{m.name}:{code}")
    db.commit()
    db.refresh(mapping)
    return {"id": mapping.id, "machine_code": mapping.machine_code, "parameter_id": mapping.parameter_id}


@router.delete("/mappings/{mapping_id}")
def delete_mapping(mapping_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(MachineTestMapping)
        .filter(MachineTestMapping.id == mapping_id, MachineTestMapping.lab_id == user.lab_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Mapping not found")
    db.delete(row)
    db.commit()
    return {"deleted": True}


@router.post("/ingest")
def ingest_message(payload: IngestIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    machine = None
    if payload.machine_id:
        machine = db.query(Machine).filter(Machine.id == payload.machine_id, Machine.lab_id == user.lab_id).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine not found")
    return ingest_machine_payload(
        db=db,
        lab_id=user.lab_id,
        machine=machine,
        raw_payload=payload.raw_payload,
        protocol=payload.protocol,
        user=user,
    )


@router.get("/messages")
def list_messages(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(MachineMessage)
        .filter(MachineMessage.lab_id == user.lab_id)
        .order_by(MachineMessage.id.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": r.id,
            "machine_id": r.machine_id,
            "machine_name": r.machine.name if r.machine else "Gateway",
            "protocol": r.protocol,
            "barcode": r.barcode,
            "status": r.status,
            "matched_count": r.matched_count,
            "summary": r.summary,
            "received_at": r.received_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/exceptions/{exception_id}/resolve")
def resolve_exception(
    exception_id: int,
    payload: ResolveExceptionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ex = (
        db.query(MachineException)
        .filter(MachineException.id == exception_id, MachineException.lab_id == user.lab_id)
        .first()
    )
    if not ex:
        raise HTTPException(status_code=404, detail="Machine exception not found")
    ex.status = "Resolved"
    ex.resolution = payload.resolution
    write_audit(db, user, "RESOLVE_MACHINE_EXCEPTION", "machine_exception", ex.id, new_value=payload.resolution)
    db.commit()
    return {"id": ex.id, "status": ex.status}
