from datetime import datetime, date, timezone
from decimal import Decimal
from io import BytesIO
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
import openpyxl
from app.db.session import get_db
from app.db.models import (
    User, Sample, SampleEvent, SampleRejection, HomeCollection,
    Camp, CampRate, Registration
)
from app.core.security import get_current_user, resolve_location_scope
from app.services.audit import write_audit

router = APIRouter(prefix="/samples", tags=["Samples"])


@router.get("")
def list_samples(
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    q = db.query(Sample).filter(Sample.lab_id == user.lab_id)
    if scope_loc:
        q = q.filter(Sample.location_id == scope_loc)
    if status and status != "All":
        q = q.filter(Sample.status == status)
    samples = q.order_by(Sample.id.desc()).limit(200).all()
    out = []
    for s in samples:
        reg = s.registration
        pat = reg.patient if reg else None
        if search:
            sq = search.lower().strip()
            if sq not in s.barcode.lower() and (not pat or (sq not in pat.name.lower() and sq not in pat.mr_number.lower())) and (not reg or sq not in reg.lab_number.lower()):
                continue
        out.append({
            "id": s.id,
            "barcode": s.barcode,
            "sample_type": s.sample_type,
            "container": s.container,
            "status": s.status,
            "lab_number": reg.lab_number if reg else "",
            "mr_number": pat.mr_number if pat else "",
            "patient_name": pat.name if pat else "",
            "priority": reg.priority if reg else "Routine",
            "location_name": s.location.name if s.location else "",
            "collected_at": s.collected_at.isoformat() if s.collected_at else None,
            "received_at": s.received_at.isoformat() if s.received_at else None,
            "created_at": s.created_at.isoformat(),
        })
    return out


class SampleStatusUpdate(BaseModel):
    status: str  # Pending, Collected, Received, Processing, Completed
    note: Optional[str] = None


@router.patch("/{sample_id}/status")
def update_sample_status(
    sample_id: int,
    payload: SampleStatusUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, None)
    s = db.query(Sample).filter(Sample.id == sample_id, Sample.lab_id == user.lab_id).first()
    if not s or (scope_loc and s.location_id != scope_loc):
        raise HTTPException(status_code=404, detail="Sample not found")
    old_status = s.status
    if old_status == "Processing" and payload.status == "Completed":
        raise HTTPException(status_code=400, detail="Samples in Processing move to Completed automatically when results are entered")
    s.status = payload.status
    if payload.status == "Collected" and not s.collected_at:
        s.collected_at = datetime.now(timezone.utc).replace(tzinfo=None)
        s.collected_by = user.id
    if payload.status == "Received" and not s.received_at:
        s.received_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(SampleEvent(sample_id=s.id, status=payload.status, note=payload.note, by_user=user.id))
    write_audit(db, user, "UPDATE_SAMPLE_STATUS", "sample", s.id, old_value=old_status, new_value=payload.status)
    db.commit()
    return {"id": s.id, "status": s.status}


class SampleRejectRequest(BaseModel):
    reason: str
    notes: Optional[str] = None


@router.post("/{sample_id}/reject")
def reject_sample(
    sample_id: int,
    payload: SampleRejectRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    s = db.query(Sample).filter(Sample.id == sample_id, Sample.lab_id == user.lab_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Sample not found")
    s.status = "Rejected"
    db.add(SampleRejection(sample_id=s.id, reason=payload.reason, notes=payload.notes, rejected_by=user.id))
    db.add(SampleEvent(sample_id=s.id, status="Rejected", note=f"{payload.reason}: {payload.notes or ''}", by_user=user.id))
    write_audit(db, user, "REJECT_SAMPLE", "sample", s.id, new_value=payload.reason)
    db.commit()
    return {"id": s.id, "status": "Rejected"}


@router.get("/home-collections")
def list_home_collections(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    scope_loc = resolve_location_scope(user, None)
    q = db.query(HomeCollection).filter(HomeCollection.lab_id == user.lab_id)
    if scope_loc:
        q = q.filter(HomeCollection.location_id == scope_loc)
    rows = q.order_by(HomeCollection.id.desc()).all()
    return [
        {
            "id": h.id,
            "patient_name": h.patient_name,
            "mobile": h.mobile,
            "address": h.address,
            "slot_at": h.slot_at.isoformat(),
            "collector_name": h.collector_name,
            "tests_summary": h.tests_summary,
            "amount_collected": float(h.amount_collected),
            "status": h.status,
            "remarks": h.remarks,
        }
        for h in rows
    ]


class HomeCollectionCreate(BaseModel):
    patient_name: str
    mobile: str
    address: str
    slot_at: Optional[str] = None
    collector_name: Optional[str] = None
    tests_summary: Optional[str] = None
    amount_collected: float = 0.0
    status: str = "Assigned"
    remarks: Optional[str] = None


@router.post("/home-collections")
def create_home_collection(
    payload: HomeCollectionCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    loc_id = resolve_location_scope(user, None) or 1
    dt = datetime.fromisoformat(payload.slot_at) if payload.slot_at else datetime.now(timezone.utc).replace(tzinfo=None)
    hc = HomeCollection(
        lab_id=user.lab_id,
        location_id=loc_id,
        patient_name=payload.patient_name,
        mobile=payload.mobile,
        address=payload.address,
        slot_at=dt,
        collector_name=payload.collector_name,
        tests_summary=payload.tests_summary,
        amount_collected=Decimal(str(payload.amount_collected)),
        status=payload.status,
        remarks=payload.remarks,
    )
    db.add(hc)
    db.commit()
    db.refresh(hc)
    return {"id": hc.id}


@router.patch("/home-collections/{hc_id}")
def update_home_collection_status(hc_id: int, status: str = Query(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    hc = db.query(HomeCollection).filter(HomeCollection.id == hc_id, HomeCollection.lab_id == user.lab_id).first()
    if not hc:
        raise HTTPException(status_code=404, detail="Home collection visit not found")
    hc.status = status
    write_audit(db, user, "UPDATE_HOME_COLLECTION", "home_collection", hc.id, new_value=status)
    db.commit()
    return {"id": hc.id, "status": hc.status}


@router.delete("/home-collections/{hc_id}")
def delete_home_collection(hc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    hc = db.query(HomeCollection).filter(HomeCollection.id == hc_id, HomeCollection.lab_id == user.lab_id).first()
    if not hc:
        raise HTTPException(status_code=404, detail="Home collection visit not found")
    db.delete(hc)
    db.commit()
    return {"deleted": True}


@router.get("/camps")
def list_camps(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    camps = db.query(Camp).filter(Camp.lab_id == user.lab_id).order_by(Camp.id.desc()).all()
    return [
        {
            "id": c.id,
            "name": c.name,
            "camp_date": c.camp_date.isoformat(),
            "venue": c.venue,
            "staff_assigned": c.staff_assigned,
            "expenses": float(c.expenses),
            "status": c.status,
            "rates": [
                {
                    "test_id": cr.test_id,
                    "test_code": cr.test.code,
                    "test_name": cr.test.name,
                    "base_rate": float(cr.test.base_rate),
                    "rate": float(cr.rate),
                }
                for cr in db.query(CampRate).filter(CampRate.camp_id == c.id).all()
            ],
        }
        for c in camps
    ]


class CampRateItem(BaseModel):
    test_id: int
    rate: float


class CampCreate(BaseModel):
    name: str
    camp_date: str
    venue: Optional[str] = None
    staff_assigned: Optional[str] = None
    expenses: float = 0.0
    status: str = "Active"
    rates: List[CampRateItem] = []


@router.post("/camps")
def create_camp(payload: CampCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    loc_id = resolve_location_scope(user, None)
    if not loc_id:
        from app.db.models import Location
        main_loc = db.query(Location).filter(Location.lab_id == user.lab_id, Location.is_main == True).first()
        loc_id = main_loc.id if main_loc else 1
    camp = Camp(
        lab_id=user.lab_id,
        location_id=loc_id,
        name=payload.name.strip(),
        camp_date=date.fromisoformat(payload.camp_date),
        venue=payload.venue,
        staff_assigned=payload.staff_assigned,
        expenses=Decimal(str(payload.expenses or 0)),
        status=payload.status,
    )
    db.add(camp)
    db.flush()
    for r in payload.rates:
        db.add(CampRate(camp_id=camp.id, test_id=r.test_id, rate=Decimal(str(r.rate))))
    write_audit(db, user, "CREATE_CAMP", "camp", camp.name)
    db.commit()
    db.refresh(camp)
    return {"id": camp.id, "name": camp.name}


@router.put("/camps/{camp_id}")
def update_camp(camp_id: int, payload: CampCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    camp = db.query(Camp).filter(Camp.id == camp_id, Camp.lab_id == user.lab_id).first()
    if not camp:
        raise HTTPException(status_code=404, detail="Camp not found")
    if camp.status == "Completed":
        raise HTTPException(status_code=400, detail="Completed camps cannot be edited")
    camp.name = payload.name.strip()
    camp.camp_date = date.fromisoformat(payload.camp_date)
    camp.venue = payload.venue
    camp.staff_assigned = payload.staff_assigned
    camp.expenses = Decimal(str(payload.expenses or 0))
    camp.status = payload.status
    if payload.rates is not None:
        db.query(CampRate).filter(CampRate.camp_id == camp.id).delete()
        for r in payload.rates:
            db.add(CampRate(camp_id=camp.id, test_id=r.test_id, rate=Decimal(str(r.rate))))
    write_audit(db, user, "UPDATE_CAMP", "camp", camp.name)
    db.commit()
    return {"updated": True, "id": camp.id}


@router.delete("/camps/{camp_id}")
def delete_camp(camp_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    camp = db.query(Camp).filter(Camp.id == camp_id, Camp.lab_id == user.lab_id).first()
    if not camp:
        raise HTTPException(status_code=404, detail="Camp not found")
    db.delete(camp)
    write_audit(db, user, "DELETE_CAMP", "camp", camp.name)
    db.commit()
    return {"deleted": True}


@router.get("/camps/{camp_id}/export")
def export_camp_excel(
    camp_id: int,
    kind: str = Query("records"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    camp = db.query(Camp).filter(Camp.id == camp_id, Camp.lab_id == user.lab_id).first()
    if not camp:
        raise HTTPException(status_code=404, detail="Camp not found")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Camp-{kind}"
    if kind == "tests":
        ws.append(["Test Code", "Test Name", "Camp Rate"])
        for cr in db.query(CampRate).filter(CampRate.camp_id == camp.id).all():
            ws.append([cr.test.code, cr.test.name, float(cr.rate)])
    else:
        ws.append(["Camp Name", "Date", "Venue", "Staff", "Expenses", "Status"])
        ws.append([camp.name, camp.camp_date.isoformat(), camp.venue, camp.staff_assigned, float(camp.expenses), camp.status])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=camp-{camp.id}-{kind}.xlsx"},
    )
