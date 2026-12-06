from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
import openpyxl
from app.db.session import get_db
from app.db.models import (
    User, Invoice, Payment, Expense, RateList, Rate, Test,
    Doctor, DoctorCategoryRate, DoctorTestRate, Panel, PanelRate,
    Package, PackageTest, DoctorProfitLedger, CorporateClient, Location,
    DiscountCard, Registration, RegistrationTest, HomeCollection, Camp, AuditLog
)
from app.core.security import get_current_user, resolve_location_scope
from app.core.permissions import require_action
from app.services.audit import write_audit

router = APIRouter(tags=["Accounting & Rates"])


@router.get("/invoices")
def list_invoices(
    search: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    q = db.query(Invoice).filter(Invoice.lab_id == user.lab_id)
    if scope_loc:
        q = q.filter(Invoice.location_id == scope_loc)
    invs = q.order_by(Invoice.id.desc()).limit(200).all()
    inv_ids = [inv.id for inv in invs]
    pay_methods_by_inv: dict = {}
    if inv_ids:
        for p in db.query(Payment).filter(Payment.invoice_id.in_(inv_ids), Payment.deleted_at.is_(None)).all():
            pay_methods_by_inv.setdefault(p.invoice_id, set()).add(p.method)
    out = []
    for inv in invs:
        reg = inv.registration
        pat = reg.patient
        if search:
            sq = search.lower().strip()
            if sq not in inv.invoice_number.lower() and sq not in pat.name.lower() and sq not in pat.mr_number.lower() and sq not in reg.lab_number.lower():
                continue
        pay_methods = sorted(pay_methods_by_inv.get(inv.id, set()))
        out.append({
            "id": inv.id,
            "invoice_number": inv.invoice_number,
            "registration_id": reg.id,
            "lab_number": reg.lab_number,
            "mr_number": pat.mr_number,
            "patient_name": pat.name,
            "patient_age": pat.age_years,
            "patient_gender": pat.gender,
            "patient_mobile": pat.mobile,
            "patient_type": reg.patient_type,
            "doctor_name": reg.doctor.name if reg.doctor else "Self / Walk-in",
            "panel_name": reg.panel.name if reg.panel else None,
            "location_name": inv.location.name if inv.location else "",
            "location_code": inv.location.code if inv.location else "",
            "location_type": inv.location.payment_type if inv.location else "Main Lab",
            "subtotal": float(inv.subtotal),
            "discount_amount": float(inv.discount_amount),
            "discount_beared_by_lab_pct": float(inv.discount_beared_by_lab_pct),
            "discount_beared_by_center_pct": float(inv.discount_beared_by_center_pct),
            "discount_lab_amount": float(inv.discount_lab_amount),
            "discount_center_amount": float(inv.discount_center_amount),
            "total": float(inv.total),
            "paid": float(inv.paid),
            "balance": float(inv.balance),
            "payment_method": ", ".join(pay_methods) if pay_methods else "Cash",
            "payment_status": "Paid" if float(inv.balance) <= 0 else ("Partial" if float(inv.paid) > 0 else "Due"),
            "issued_at": inv.issued_at.isoformat(),
            "tests": ", ".join(rt.test.code for rt in reg.tests),
            "test_items": [{"code": rt.test.code, "name": rt.test.name, "rate": float(rt.rate)} for rt in reg.tests if rt.test],
        })
    return out


@router.get("/payments")
def list_payments(
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    q = db.query(Payment).filter(Payment.lab_id == user.lab_id, Payment.deleted_at.is_(None))
    if scope_loc:
        q = q.filter(Payment.location_id == scope_loc)
    rows = q.order_by(Payment.id.desc()).limit(200).all()
    pay_ids = [str(p.id) for p in rows]
    edited_ids = set()
    if pay_ids:
        for al in db.query(AuditLog.entity_id).filter(
            AuditLog.lab_id == user.lab_id,
            AuditLog.action == "EDIT_PAYMENT",
            AuditLog.entity_id.in_(pay_ids),
        ).all():
            edited_ids.add(str(al[0]))
    return [
        {
            "id": p.id,
            "invoice_id": p.invoice_id,
            "invoice_number": p.invoice.invoice_number,
            "patient_name": p.invoice.registration.patient.name,
            "amount": float(p.amount),
            "method": p.method,
            "approval_status": p.approval_status,
            "is_edited": str(p.id) in edited_ids,
            "location_name": p.location.name if p.location else "",
            "received_by": p.receiver.full_name if p.receiver else "System",
            "paid_at": p.paid_at.isoformat(),
        }
        for p in rows
    ]


class AddPaymentRequest(BaseModel):
    amount: float
    method: str = "Cash"
    notes: Optional[str] = None


@router.post("/invoices/{invoice_id}/payments")
def add_payment(
    invoice_id: int,
    payload: AddPaymentRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "add_payment")
    inv = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.lab_id == user.lab_id).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    amt = Decimal(str(payload.amount)).quantize(Decimal("0.01"))
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    if amt > Decimal(inv.balance):
        raise HTTPException(status_code=400, detail=f"Payment amount (Rs {amt}) cannot exceed remaining invoice balance (Rs {inv.balance})")
    pay = Payment(
        lab_id=user.lab_id,
        location_id=inv.location_id,
        invoice_id=inv.id,
        amount=amt,
        method=payload.method,
        received_by=user.id,
        approval_status="Received",
        notes=payload.notes,
    )
    db.add(pay)
    inv.paid = (Decimal(inv.paid) + amt).quantize(Decimal("0.01"))
    inv.balance = max(Decimal("0.00"), Decimal(inv.total) - inv.paid)
    write_audit(db, user, "ADD_PAYMENT", "payment", inv.invoice_number, new_value=f"{amt} ({payload.method})")
    db.commit()
    return {"id": pay.id, "paid": float(inv.paid), "balance": float(inv.balance)}


class EditPaymentRequest(BaseModel):
    amount: float
    method: str
    notes: Optional[str] = None


@router.patch("/payments/{payment_id}")
def edit_payment(
    payment_id: int,
    payload: EditPaymentRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "edit_payment")
    pay = db.query(Payment).filter(Payment.id == payment_id, Payment.lab_id == user.lab_id, Payment.deleted_at.is_(None)).first()
    if not pay:
        raise HTTPException(status_code=404, detail="Payment not found")
    old_amt = Decimal(pay.amount)
    new_amt = Decimal(str(payload.amount)).quantize(Decimal("0.01"))
    if new_amt <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    inv = pay.invoice
    if new_amt > Decimal(inv.total):
        raise HTTPException(status_code=400, detail=f"Payment amount (Rs {new_amt}) cannot exceed invoice total (Rs {inv.total})")
    inv.paid = max(Decimal("0.00"), Decimal(inv.paid) - old_amt + new_amt)
    inv.balance = max(Decimal("0.00"), Decimal(inv.total) - inv.paid)
    pay.amount = new_amt
    pay.method = payload.method
    pay.notes = payload.notes
    write_audit(db, user, "EDIT_PAYMENT", "payment", pay.id, old_value=str(old_amt), new_value=f"{new_amt} ({payload.method})")
    db.commit()
    return {"id": pay.id, "amount": float(pay.amount), "method": pay.method}


@router.delete("/payments/{payment_id}")
def delete_payment(payment_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_action(db, user, "delete_payment")
    pay = db.query(Payment).filter(Payment.id == payment_id, Payment.lab_id == user.lab_id, Payment.deleted_at.is_(None)).first()
    if not pay:
        raise HTTPException(status_code=404, detail="Payment not found")
    inv = pay.invoice
    inv.paid = max(Decimal("0.00"), Decimal(inv.paid) - Decimal(pay.amount))
    inv.balance = max(Decimal("0.00"), Decimal(inv.total) - inv.paid)
    pay.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
    write_audit(db, user, "DELETE_PAYMENT", "payment", pay.id, old_value=str(pay.amount))
    db.commit()
    return {"deleted": True}


# --- Rate Lists (Center / Doctor / Panel / Settings) ---
@router.get("/rate-lists")
def list_rate_lists(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rls = db.query(RateList).filter(RateList.lab_id == user.lab_id).all()
    return [
        {
            "id": rl.id,
            "name": rl.name,
            "kind": rl.kind,
            "location_id": rl.location_id,
            "location_name": rl.location.name if rl.location else "All",
            "discount_beared_by_lab_pct": float(rl.discount_beared_by_lab_pct),
            "discount_beared_by_center_pct": float(rl.discount_beared_by_center_pct),
            "payment_pct_to_main_lab": float(rl.payment_pct_to_main_lab),
            "is_default": rl.is_default,
        }
        for rl in rls
    ]


@router.get("/rate-lists/{rate_list_id}/rates")
def get_rate_list_rates(
    rate_list_id: int,
    search: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.is_active == True).all()
    rate_rows = db.query(Rate).filter(Rate.rate_list_id == rl.id).all()
    rate_map = {r.test_id: float(r.rate) for r in rate_rows}
    share_map = {r.test_id: float(r.cc_share_pct) for r in rate_rows if r.cc_share_pct is not None}
    disc_map = {r.test_id: r.discount_beared_by for r in rate_rows if r.discount_beared_by}
    default_share = float(rl.payment_pct_to_main_lab or 0)
    out = []
    for t in tests:
        if search:
            sq = search.lower().strip()
            if sq not in t.code.lower() and sq not in t.name.lower():
                continue
        out.append({
            "test_id": t.id,
            "code": t.code,
            "name": t.name,
            "category": t.category.name if t.category else "General",
            "tat_hours": t.tat_hours,
            "base_rate": float(t.base_rate),
            "rate": rate_map.get(t.id, float(t.base_rate)),
            "cc_share_pct": share_map.get(t.id, default_share),
            "discount_beared_by": disc_map.get(t.id, "Inherit"),
        })
    return out


class BulkRateUpdate(BaseModel):
    rates: List[dict]  # [{test_id, rate}]


class ApplyPctRequest(BaseModel):
    percent_change: float  # e.g. 10 for +10%, -10 for -10%


@router.post("/rate-lists/{rate_list_id}/apply-percentage")
def apply_rate_percentage(
    rate_list_id: int,
    payload: ApplyPctRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    factor = Decimal("1.0") + Decimal(str(payload.percent_change)) / Decimal("100.0")
    tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.is_active == True).all()
    for t in tests:
        r = db.query(Rate).filter(Rate.rate_list_id == rl.id, Rate.test_id == t.id).first()
        base = Decimal(r.rate) if r else Decimal(t.base_rate)
        new_rate = max(Decimal("0.00"), (base * factor).quantize(Decimal("0.01")))
        if r:
            r.rate = new_rate
        else:
            db.add(Rate(rate_list_id=rl.id, test_id=t.id, rate=new_rate))
    write_audit(db, user, "APPLY_RATE_PERCENTAGE", "rate_list", rl.id, new_value=f"{payload.percent_change}%")
    db.commit()
    return {"applied": True}


class DuplicateRateListRequest(BaseModel):
    target_rate_list_id: int


@router.post("/rate-lists/{rate_list_id}/duplicate")
def duplicate_rate_list(
    rate_list_id: int,
    payload: DuplicateRateListRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    src = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    tgt = db.query(RateList).filter(RateList.id == payload.target_rate_list_id, RateList.lab_id == user.lab_id).first()
    if not src or not tgt:
        raise HTTPException(status_code=404, detail="Rate list not found")
    src_rates = db.query(Rate).filter(Rate.rate_list_id == src.id).all()
    db.query(Rate).filter(Rate.rate_list_id == tgt.id).delete()
    for sr in src_rates:
        db.add(Rate(rate_list_id=tgt.id, test_id=sr.test_id, rate=sr.rate))
    write_audit(db, user, "DUPLICATE_RATE_LIST", "rate_list", tgt.id, new_value=f"Copied from {src.name}")
    db.commit()
    return {"duplicated": len(src_rates)}


@router.put("/rate-lists/{rate_list_id}/rates")
def save_rate_list_rates(
    rate_list_id: int,
    payload: BulkRateUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    for item in payload.rates:
        tid = int(item["test_id"])
        val = Decimal(str(item["rate"]))
        r = db.query(Rate).filter(Rate.rate_list_id == rl.id, Rate.test_id == tid).first()
        if r:
            r.rate = val
            if item.get("cc_share_pct") is not None:
                r.cc_share_pct = Decimal(str(item["cc_share_pct"]))
            if item.get("discount_beared_by") is not None:
                r.discount_beared_by = str(item["discount_beared_by"])
        else:
            db.add(Rate(
                rate_list_id=rl.id,
                test_id=tid,
                rate=val,
                cc_share_pct=Decimal(str(item["cc_share_pct"])) if item.get("cc_share_pct") is not None else None,
                discount_beared_by=str(item["discount_beared_by"]) if item.get("discount_beared_by") is not None else None,
            ))
        if item.get("tat_hours") is not None:
            t_obj = db.query(Test).filter(Test.id == tid, Test.lab_id == user.lab_id).first()
            if t_obj:
                t_obj.tat_hours = int(item["tat_hours"])
    write_audit(db, user, "UPDATE_RATES", "rate_list", rl.id)
    db.commit()
    return {"saved": len(payload.rates)}


@router.get("/rate-lists/{rate_list_id}/import-template")
def download_rate_list_template(
    rate_list_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.is_active == True).all()
    rate_map = {r.test_id: float(r.rate) for r in db.query(Rate).filter(Rate.rate_list_id == rl.id).all()}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "RateListTemplate"
    ws.append(["test_code", "test_name", "rate"])
    for t in tests:
        ws.append([t.code, t.name, rate_map.get(t.id, float(t.base_rate))])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=rate-list-{rl.id}-template.xlsx"},
    )


@router.post("/rate-lists/{rate_list_id}/import")
async def import_rate_list_excel(
    rate_list_id: int,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Excel (.xlsx) files only — CSV is not supported")
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    content = await file.read()
    wb = openpyxl.load_workbook(BytesIO(content), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    test_by_code = {t.code.upper(): t for t in db.query(Test).filter(Test.lab_id == user.lab_id).all()}

    imported = 0
    failed = []
    for idx, row in enumerate(rows[1:], start=2):
        code = str(row[0] or "").strip().upper() if len(row) > 0 else ""
        rate_raw = row[2] if len(row) > 2 else (row[1] if len(row) > 1 else None)
        t = test_by_code.get(code)
        if not t:
            failed.append({"row": idx, "reason": f"Unknown test_code '{code}'"})
            continue
        try:
            val = Decimal(str(rate_raw))
            if val < 0:
                raise ValueError()
        except Exception:
            failed.append({"row": idx, "reason": "Invalid rate value"})
            continue
        r = db.query(Rate).filter(Rate.rate_list_id == rl.id, Rate.test_id == t.id).first()
        if r:
            r.rate = val
        else:
            db.add(Rate(rate_list_id=rl.id, test_id=t.id, rate=val))
        imported += 1

    write_audit(db, user, "IMPORT_RATES_XLSX", "rate_list", rl.id, new_value=f"imported={imported}, failed={len(failed)}")
    db.commit()
    return {"imported_count": imported, "failed_rows": failed}


class RateSettingsUpdate(BaseModel):
    discount_beared_by_lab_pct: float
    discount_beared_by_center_pct: float
    payment_pct_to_main_lab: float


@router.put("/rate-lists/{rate_list_id}/settings")
def update_rate_list_settings(
    rate_list_id: int,
    payload: RateSettingsUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if round(payload.discount_beared_by_lab_pct + payload.discount_beared_by_center_pct, 2) != 100.0:
        raise HTTPException(
            status_code=400,
            detail="Discount beared by Lab % and Discount beared by Collection Center % must total 100",
        )
    rl = db.query(RateList).filter(RateList.id == rate_list_id, RateList.lab_id == user.lab_id).first()
    if not rl:
        raise HTTPException(status_code=404, detail="Rate list not found")
    rl.discount_beared_by_lab_pct = Decimal(str(payload.discount_beared_by_lab_pct))
    rl.discount_beared_by_center_pct = Decimal(str(payload.discount_beared_by_center_pct))
    rl.payment_pct_to_main_lab = Decimal(str(payload.payment_pct_to_main_lab))
    # Apply CC Share % across all existing Rate rows in this rate list
    for r in db.query(Rate).filter(Rate.rate_list_id == rl.id).all():
        r.cc_share_pct = rl.payment_pct_to_main_lab
    write_audit(db, user, "UPDATE_RATE_SETTINGS", "rate_list", rl.id, new_value=f"CC Share {rl.payment_pct_to_main_lab}%")
    db.commit()
    return {
        "updated": True,
        "payment_pct_to_main_lab": float(rl.payment_pct_to_main_lab),
        "discount_beared_by_lab_pct": float(rl.discount_beared_by_lab_pct),
        "discount_beared_by_center_pct": float(rl.discount_beared_by_center_pct),
    }


@router.get("/panels")
def list_panels(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    panels = db.query(Panel).filter(Panel.lab_id == user.lab_id).all()
    rls = db.query(RateList).filter(RateList.lab_id == user.lab_id, RateList.panel_id.isnot(None)).all()
    rl_by_panel: dict = {}
    for r in rls:
        rl_by_panel.setdefault(r.panel_id, []).append({
            "id": r.id,
            "name": r.name,
            "discount_pct": float(getattr(r, "discount_pct", 0) or 0),
        })
    return [
        {
            "id": p.id,
            "name": p.name,
            "code": p.code,
            "contact": p.contact,
            "discount_pct": float(getattr(p, "discount_pct", 0) or 0),
            "is_active": p.is_active,
            "rate_lists": rl_by_panel.get(p.id, []),
        }
        for p in panels
    ]


class PanelCreate(BaseModel):
    name: str
    code: str
    contact: Optional[str] = None
    discount_pct: float = 0.0


@router.post("/panels")
def create_panel(payload: PanelCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if db.query(Panel).filter(Panel.lab_id == user.lab_id, Panel.code == payload.code.strip().upper()).first():
        raise HTTPException(status_code=400, detail="Panel code already exists")
    p = Panel(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        code=payload.code.strip().upper(),
        contact=payload.contact,
        discount_pct=Decimal(str(max(0.0, min(100.0, payload.discount_pct)))),
    )
    db.add(p)
    write_audit(db, user, "CREATE_PANEL", "panel", p.code)
    db.commit()
    db.refresh(p)
    return {"id": p.id, "code": p.code, "name": p.name, "discount_pct": float(p.discount_pct)}


class PanelUpdate(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    contact: Optional[str] = None
    discount_pct: Optional[float] = None


@router.put("/panels/{panel_id}")
def update_panel(panel_id: int, payload: PanelUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(Panel).filter(Panel.id == panel_id, Panel.lab_id == user.lab_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Panel not found")
    if payload.name is not None:
        p.name = payload.name.strip()
    if payload.code is not None:
        p.code = payload.code.strip().upper()
    if payload.contact is not None:
        p.contact = payload.contact
    if payload.discount_pct is not None:
        p.discount_pct = Decimal(str(max(0.0, min(100.0, payload.discount_pct))))
    write_audit(db, user, "UPDATE_PANEL", "panel", p.code, new_value=f"disc={p.discount_pct}%")
    db.commit()
    return {"updated": True, "id": p.id, "discount_pct": float(p.discount_pct)}


class PanelRateListCreateIn(BaseModel):
    name: str
    discount_pct: float = 0.0
    copy_from_rate_list_id: Optional[int] = None
    copy_from_panel_id: Optional[int] = None


@router.get("/panels/{panel_id}/rate-lists")
def list_panel_rate_lists(panel_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rls = db.query(RateList).filter(RateList.lab_id == user.lab_id, RateList.panel_id == panel_id).all()
    return [
        {"id": r.id, "name": r.name, "panel_id": r.panel_id, "discount_pct": float(getattr(r, "discount_pct", 0) or 0)}
        for r in rls
    ]


@router.post("/panels/{panel_id}/rate-lists")
def create_panel_rate_list(panel_id: int, payload: PanelRateListCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(Panel).filter(Panel.id == panel_id, Panel.lab_id == user.lab_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Panel not found")
    rl = RateList(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        panel_id=p.id,
        kind="panel",
        discount_pct=Decimal(str(max(0.0, min(100.0, payload.discount_pct)))),
    )
    db.add(rl)
    db.flush()
    if payload.copy_from_rate_list_id:
        for src in db.query(Rate).filter(Rate.rate_list_id == payload.copy_from_rate_list_id).all():
            db.add(Rate(rate_list_id=rl.id, test_id=src.test_id, rate=src.rate))
    elif payload.copy_from_panel_id:
        for pr in db.query(PanelRate).filter(PanelRate.panel_id == payload.copy_from_panel_id).all():
            db.add(Rate(rate_list_id=rl.id, test_id=pr.test_id, rate=pr.rate))
            # Also copy into target panel's PanelRate if target panel has none
            if not db.query(PanelRate).filter(PanelRate.panel_id == p.id, PanelRate.test_id == pr.test_id).first():
                db.add(PanelRate(lab_id=user.lab_id, panel_id=p.id, test_id=pr.test_id, rate=pr.rate, is_included=pr.is_included))
    write_audit(db, user, "CREATE_PANEL_RATE_LIST", "rate_list", rl.name, new_value=f"panel={p.code}")
    db.commit()
    db.refresh(rl)
    return {"id": rl.id, "name": rl.name, "discount_pct": float(rl.discount_pct)}


@router.get("/panels/{panel_id}/rates")
def get_panel_rates(panel_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(Panel).filter(Panel.id == panel_id, Panel.lab_id == user.lab_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Panel not found")
    tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.is_active == True).all()
    pr_map = {pr.test_id: pr for pr in db.query(PanelRate).filter(PanelRate.panel_id == p.id).all()}
    return [
        {
            "test_id": t.id,
            "code": t.code,
            "name": t.name,
            "category": t.category.name if t.category else "General",
            "base_rate": float(t.base_rate),
            "rate": float(pr_map[t.id].rate) if t.id in pr_map else float(t.base_rate),
            "is_included": pr_map[t.id].is_included if t.id in pr_map else True,
        }
        for t in tests
    ]


class PanelRatesUpdate(BaseModel):
    rates: List[dict]  # [{test_id, rate, is_included}]


@router.put("/panels/{panel_id}/rates")
def save_panel_rates(panel_id: int, payload: PanelRatesUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(Panel).filter(Panel.id == panel_id, Panel.lab_id == user.lab_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Panel not found")
    for item in payload.rates:
        tid = int(item["test_id"])
        val = Decimal(str(item["rate"]))
        inc = bool(item.get("is_included", True))
        pr = db.query(PanelRate).filter(PanelRate.panel_id == p.id, PanelRate.test_id == tid).first()
        if pr:
            pr.rate = val
            pr.is_included = inc
        else:
            db.add(PanelRate(lab_id=user.lab_id, panel_id=p.id, test_id=tid, rate=val, is_included=inc))
    write_audit(db, user, "UPDATE_PANEL_RATES", "panel", p.code)
    db.commit()
    return {"saved": len(payload.rates)}


class DoctorShareSave(BaseModel):
    category_name: str
    share_pct: float
    discount_beared_by: str = "Lab"  # Lab | Doctor | Shared 50/50


@router.post("/doctor-rates/{doctor_id}/save-share")
def save_doctor_share(doctor_id: int, payload: DoctorShareSave, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import TestCategory
    doc = db.query(Doctor).filter(Doctor.id == doctor_id, Doctor.lab_id == user.lab_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    doc.share_pct = Decimal(str(payload.share_pct))
    cat = db.query(TestCategory).filter(TestCategory.lab_id == user.lab_id, TestCategory.name == payload.category_name).first()
    if cat:
        dcr = db.query(DoctorCategoryRate).filter(DoctorCategoryRate.doctor_id == doc.id, DoctorCategoryRate.category_id == cat.id).first()
        if dcr:
            dcr.percent = Decimal(str(payload.share_pct))
        else:
            db.add(DoctorCategoryRate(lab_id=user.lab_id, doctor_id=doc.id, category_id=cat.id, percent=Decimal(str(payload.share_pct))))
    write_audit(db, user, "SAVE_DOCTOR_SHARE", "doctor", doc.name, new_value=f"{payload.category_name}: {payload.share_pct}% (Discount beared by: {payload.discount_beared_by})")
    db.commit()
    return {"saved": True, "share_pct": float(doc.share_pct)}


@router.get("/packages")
def list_packages(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pkgs = db.query(Package).filter(Package.lab_id == user.lab_id).all()
    out = []
    for p in pkgs:
        pts = db.query(PackageTest).filter(PackageTest.package_id == p.id).all()
        base_total = sum(float(pt.test.base_rate) for pt in pts if pt.test)
        price = float(p.price)
        disc_pct = round(((base_total - price) / base_total) * 100, 1) if base_total > 0 else 0.0
        out.append({
            "id": p.id,
            "name": p.name,
            "code": p.code,
            "price": price,
            "base_total": base_total,
            "discount_pct": max(0.0, disc_pct),
            "available_count": p.available_count,
            "given_count": p.given_count,
            "is_active": p.is_active,
            "test_ids": [pt.test_id for pt in pts],
            "tests": [pt.test.code for pt in pts if pt.test],
        })
    return out


class PackageCreateIn(BaseModel):
    name: str
    code: str
    test_ids: List[int]
    discount_pct: float = 0.0
    price: Optional[float] = None
    available_count: int = 100


@router.post("/packages")
def create_package(payload: PackageCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if db.query(Package).filter(Package.lab_id == user.lab_id, Package.code == payload.code.strip().upper()).first():
        raise HTTPException(status_code=400, detail="Package code already exists")
    selected_tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.id.in_(payload.test_ids)).all()
    base_total = sum(float(t.base_rate) for t in selected_tests)
    final_price = payload.price if payload.price is not None else round(base_total * max(0.0, 1.0 - payload.discount_pct / 100.0), 2)
    pkg = Package(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        code=payload.code.strip().upper(),
        price=final_price,
        available_count=payload.available_count,
        given_count=0,
        is_active=True,
    )
    db.add(pkg)
    db.flush()
    for t in selected_tests:
        db.add(PackageTest(package_id=pkg.id, test_id=t.id))
    write_audit(db, user, "CREATE_PACKAGE", "package", pkg.code, new_value=f"Rs {final_price}")
    db.commit()
    db.refresh(pkg)
    return {"id": pkg.id, "code": pkg.code, "price": float(pkg.price)}


class PackageUpdateIn(BaseModel):
    price: Optional[float] = None
    discount_pct: Optional[float] = None
    available_count: Optional[int] = None
    is_active: Optional[bool] = None
    test_ids: Optional[List[int]] = None


@router.put("/packages/{package_id}")
def update_package(package_id: int, payload: PackageUpdateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pkg = db.query(Package).filter(Package.id == package_id, Package.lab_id == user.lab_id).first()
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    if payload.test_ids is not None:
        db.query(PackageTest).filter(PackageTest.package_id == pkg.id).delete()
        for tid in payload.test_ids:
            db.add(PackageTest(package_id=pkg.id, test_id=int(tid)))
        db.flush()
    pts = db.query(PackageTest).filter(PackageTest.package_id == pkg.id).all()
    base_total = sum(float(pt.test.base_rate) for pt in pts if pt.test)
    if payload.discount_pct is not None and base_total > 0:
        pkg.price = round(base_total * max(0.0, 1.0 - payload.discount_pct / 100.0), 2)
    elif payload.price is not None:
        pkg.price = max(0.0, payload.price)
    if payload.available_count is not None:
        pkg.available_count = payload.available_count
    if payload.is_active is not None:
        pkg.is_active = payload.is_active
    write_audit(db, user, "UPDATE_PACKAGE", "package", pkg.code, new_value=f"Rs {pkg.price}")
    db.commit()
    return {"id": pkg.id, "price": float(pkg.price)}


@router.get("/doctor-profit")
def get_doctor_profit(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    docs = db.query(Doctor).filter(Doctor.lab_id == user.lab_id).all()
    out = []
    for d in docs:
        entries = db.query(DoctorProfitLedger).filter(DoctorProfitLedger.doctor_id == d.id).all()
        total_profit = sum(float(e.profit_amount) for e in entries)
        paid = sum(float(e.paid_amount) for e in entries)
        regs = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.doctor_id == d.id).order_by(Registration.id.desc()).all()
        patients_list = [
            {
                "lab_number": r.lab_number,
                "patient_name": r.patient.name if r.patient else "",
                "mr_number": r.patient.mr_number if r.patient else "",
                "tests": ", ".join(rt.test.code for rt in r.tests),
                "amount": sum(float(getattr(rt, "applied_rate", None) or (rt.test.base_rate if rt.test else 0)) for rt in r.tests),
                "date": r.registered_at.isoformat(),
            }
            for r in regs
        ]
        payments_list = [
            {
                "id": e.id,
                "profit_amount": float(e.profit_amount),
                "paid_amount": float(e.paid_amount),
                "status": e.status,
            }
            for e in entries
        ]
        out.append({
            "doctor_id": d.id,
            "name": d.name,
            "specialization": d.specialization,
            "share_pct": float(d.share_pct),
            "bills_count": len(entries),
            "total_profit": total_profit,
            "paid_amount": paid,
            "remaining": max(0.0, total_profit - paid),
            "patients": patients_list,
            "payments": payments_list,
        })
    return out


@router.post("/invoices/{invoice_id}/refund")
def refund_invoice(invoice_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    inv = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.lab_id == user.lab_id).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    refunded_amt = float(inv.paid or 0)
    inv.paid = Decimal("0.00")
    inv.balance = Decimal("0.00")
    inv.status = "Refunded"
    write_audit(db, user, "REFUND_INVOICE", "invoice", inv.invoice_number, new_value=f"Refunded Rs {refunded_amt}")
    db.commit()
    return {"refunded": refunded_amt, "status": inv.status}


@router.get("/corporate-clients")
def list_corporate(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {
            "id": c.id,
            "name": c.name,
            "contact_person": c.contact_person,
            "phone": c.phone,
            "billed": float(c.billed),
            "paid": float(c.paid),
            "balance": float(c.balance),
        }
        for c in db.query(CorporateClient).filter(CorporateClient.lab_id == user.lab_id).all()
    ]


@router.get("/accounting/summary")
def accounting_summary(
    report_key: str = Query("daily_collection"),
    format: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    pay_q = db.query(Payment).filter(Payment.lab_id == user.lab_id, Payment.deleted_at.is_(None))
    inv_q = db.query(Invoice).filter(Invoice.lab_id == user.lab_id)
    exp_q = db.query(Expense).filter(Expense.lab_id == user.lab_id)
    if scope_loc:
        pay_q = pay_q.filter(Payment.location_id == scope_loc)
        inv_q = inv_q.filter(Invoice.location_id == scope_loc)
        exp_q = exp_q.filter(Expense.location_id == scope_loc)

    dt_from = datetime.strptime(date_from, "%Y-%m-%d") if date_from else None
    dt_to = (datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)) if date_to else None
    if dt_from:
        pay_q = pay_q.filter(Payment.paid_at >= dt_from)
        inv_q = inv_q.filter(Invoice.issued_at >= dt_from)
        exp_q = exp_q.filter(Expense.expense_date >= dt_from.date())
    if dt_to:
        pay_q = pay_q.filter(Payment.paid_at < dt_to)
        inv_q = inv_q.filter(Invoice.issued_at < dt_to)
        exp_q = exp_q.filter(Expense.expense_date < dt_to.date())

    payments = pay_q.order_by(Payment.paid_at.desc()).all()
    invoices = inv_q.order_by(Invoice.issued_at.desc()).all()
    expenses = exp_q.order_by(Expense.expense_date.desc()).all()

    total_collected = sum(float(p.amount) for p in payments)
    total_outstanding = sum(float(i.balance) for i in invoices)
    total_discounts = sum(float(i.discount_amount) for i in invoices)
    total_expenses = sum(float(e.amount) for e in expenses)

    if format == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Accounting Summary"
        ws.append(["Invoice No", "Patient", "Total", "Paid", "Balance", "Discount", "Date"])
        for i in invoices:
            ws.append([
                i.invoice_number,
                i.registration.patient.name,
                float(i.total),
                float(i.paid),
                float(i.balance),
                float(i.discount_amount),
                i.issued_at.strftime("%Y-%m-%d %H:%M"),
            ])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename=accounting-{report_key}.xlsx"},
        )

    # Build report-specific rows & columns so every Summary Report works
    columns: List[str] = ["Item", "Detail", "Amount (Rs)"]
    rows: List[dict] = []
    if report_key in ("daily_collection", "cash_book"):
        columns = ["Time", "Invoice", "Patient", "Method", "CC", "Collected By", "Amount"]
        rows = [
            {
                "c1": p.paid_at.strftime("%d %b %Y %I:%M %p"),
                "c2": p.invoice.invoice_number if p.invoice else "—",
                "c3": p.invoice.registration.patient.name if p.invoice and p.invoice.registration else "—",
                "c4": p.method,
                "c5": p.location.name if p.location else "—",
                "c6": p.receiver.full_name if p.receiver else "Counter",
                "c7": float(p.amount),
            }
            for p in payments
        ]
    elif report_key == "payment_received":
        columns = ["Method", "Transactions", "Total Collected (Rs)"]
        by_m: dict = {}
        for p in payments:
            m = p.method or "Cash"
            by_m.setdefault(m, {"cnt": 0, "amt": 0.0})
            by_m[m]["cnt"] += 1
            by_m[m]["amt"] += float(p.amount)
        rows = [{"c1": k, "c2": v["cnt"], "c3": v["amt"]} for k, v in by_m.items()]
    elif report_key == "outstanding":
        columns = ["Invoice No", "Patient", "Total", "Paid", "Balance Due", "Issued"]
        rows = [
            {
                "c1": i.invoice_number,
                "c2": i.registration.patient.name if i.registration else "—",
                "c3": float(i.total),
                "c4": float(i.paid),
                "c5": float(i.balance),
                "c6": i.issued_at.strftime("%d %b %Y"),
            }
            for i in invoices if float(i.balance) > 0
        ]
    discount_rows: List[dict] = []
    refund_rows: List[dict] = []
    if report_key == "discounts":
        columns = ["Invoice No", "Patient", "Subtotal", "Discount", "Net Total", "Date"]
        discount_rows = [
            {
                "c1": i.invoice_number,
                "c2": i.registration.patient.name if i.registration else "—",
                "c3": float(i.subtotal),
                "c4": float(i.discount_amount),
                "c5": float(i.total),
                "c6": i.issued_at.strftime("%d %b %Y"),
            }
            for i in invoices if float(i.discount_amount) > 0
        ]
        ref_q = db.query(AuditLog).filter(AuditLog.lab_id == user.lab_id, AuditLog.action == "REFUND_INVOICE")
        if dt_from:
            ref_q = ref_q.filter(AuditLog.at >= dt_from)
        if dt_to:
            ref_q = ref_q.filter(AuditLog.at < dt_to)
        refund_rows = [
            {
                "c1": r.entity_id or "—",
                "c2": r.new_value or "Refunded",
                "c3": r.at.strftime("%d %b %Y %I:%M %p"),
            }
            for r in ref_q.order_by(AuditLog.at.desc()).all()
        ]
        rows = discount_rows
    elif report_key == "test_revenue":
        columns = ["Test Code", "Test Name", "Count", "Revenue (Rs)"]
        rt_q = db.query(RegistrationTest).join(Registration).filter(Registration.lab_id == user.lab_id)
        if scope_loc:
            rt_q = rt_q.filter(Registration.location_id == scope_loc)
        if dt_from:
            rt_q = rt_q.filter(Registration.registered_at >= dt_from)
        if dt_to:
            rt_q = rt_q.filter(Registration.registered_at < dt_to)
        by_t: dict = {}
        for rt in rt_q.all():
            if not rt.test:
                continue
            k = rt.test.code
            by_t.setdefault(k, {"name": rt.test.name, "cnt": 0, "rev": 0.0})
            by_t[k]["cnt"] += 1
            by_t[k]["rev"] += float(getattr(rt, "applied_rate", None) or getattr(rt, "rate", None) or rt.test.base_rate)
        rows = [{"c1": k, "c2": v["name"], "c3": v["cnt"], "c4": v["rev"]} for k, v in by_t.items()]
    elif report_key == "location_collection":
        columns = ["Collection Center", "Payments", "Collected (Rs)", "Remaining Due (Rs)"]
        loc_q = db.query(Location).filter(Location.lab_id == user.lab_id)
        if scope_loc:
            loc_q = loc_q.filter(Location.id == scope_loc)
        rows = []
        for l in loc_q.all():
            lp = [p for p in payments if p.location_id == l.id]
            li = [i for i in invoices if i.location_id == l.id]
            rows.append({
                "c1": l.name,
                "c2": len(lp),
                "c3": sum(float(p.amount) for p in lp),
                "c4": sum(float(i.balance) for i in li),
            })
    elif report_key == "collector_collection":
        columns = ["Collector", "Visits", "Amount Collected (Rs)"]
        hc_q = db.query(HomeCollection).filter(HomeCollection.lab_id == user.lab_id)
        if scope_loc and hasattr(HomeCollection, "location_id"):
            hc_q = hc_q.filter(HomeCollection.location_id == scope_loc)
        if dt_from:
            hc_q = hc_q.filter(HomeCollection.slot_at >= dt_from)
        if dt_to:
            hc_q = hc_q.filter(HomeCollection.slot_at < dt_to)
        by_c: dict = {}
        for h in hc_q.all():
            cn = h.collector_name or "Unassigned"
            by_c.setdefault(cn, {"cnt": 0, "amt": 0.0})
            by_c[cn]["cnt"] += 1
            by_c[cn]["amt"] += float(h.amount_collected or 0)
        rows = [{"c1": k, "c2": v["cnt"], "c3": v["amt"]} for k, v in by_c.items()]
    elif report_key == "camp_collection":
        columns = ["Camp Name", "Date", "Venue", "Expenses (Rs)", "Status"]
        camp_q = db.query(Camp).filter(Camp.lab_id == user.lab_id)
        if dt_from:
            camp_q = camp_q.filter(Camp.camp_date >= dt_from.date())
        if dt_to:
            camp_q = camp_q.filter(Camp.camp_date < dt_to.date())
        rows = [{"c1": c.name, "c2": c.camp_date.isoformat(), "c3": c.venue or "—", "c4": float(c.expenses), "c5": c.status} for c in camp_q.all()]
    elif report_key == "doctor_profit":
        columns = ["Doctor", "Share %", "Total Profit", "Paid", "Pending"]
        docs = db.query(Doctor).filter(Doctor.lab_id == user.lab_id).all()
        for d in docs:
            ents = db.query(DoctorProfitLedger).filter(DoctorProfitLedger.doctor_id == d.id).all()
            tp = sum(float(e.profit_amount) for e in ents)
            pd = sum(float(e.paid_amount) for e in ents)
            rows.append({"c1": d.name, "c2": f"{float(d.share_pct)}%", "c3": tp, "c4": pd, "c5": max(0.0, tp - pd)})
    elif report_key == "corporate_ledger":
        columns = ["Organization", "Contact", "Billed", "Paid", "Balance"]
        corps = db.query(CorporateClient).filter(CorporateClient.lab_id == user.lab_id).all()
        rows = [{"c1": c.name, "c2": c.contact_person or "—", "c3": float(c.billed), "c4": float(c.paid), "c5": float(c.balance)} for c in corps]
    elif report_key == "expenses":
        columns = ["Date", "Category", "Description", "Amount (Rs)"]
        rows = [{"c1": e.expense_date.isoformat(), "c2": e.category, "c3": e.description, "c4": float(e.amount)} for e in expenses]
    elif report_key == "profit_loss":
        columns = ["Summary Line", "Category", "Amount (Rs)"]
        rows = [
            {"c1": "Total Collected Revenue", "c2": "Income", "c3": total_collected},
            {"c1": "Total Discounts Given", "c2": "Adjustment", "c3": total_discounts},
            {"c1": "Total Expenses", "c2": "Expense", "c3": total_expenses},
            {"c1": "Net Profit / (Loss)", "c2": "Net", "c3": total_collected - total_expenses},
        ]

    return {
        "totals": {
            "collected": total_collected,
            "outstanding": total_outstanding,
            "discounts": total_discounts,
            "expenses": total_expenses,
            "net": total_collected - total_expenses,
        },
        "columns": columns,
        "rows": rows,
        "discount_rows": discount_rows,
        "refund_rows": refund_rows,
        "expenses": [
            {
                "id": e.id,
                "category": e.category,
                "description": e.description,
                "amount": float(e.amount),
                "expense_date": e.expense_date.isoformat(),
            }
            for e in expenses
        ],
    }


@router.get("/discount-cards")
def list_discount_cards(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cards = db.query(DiscountCard).filter(DiscountCard.lab_id == user.lab_id).order_by(DiscountCard.id.desc()).all()
    return [
        {
            "id": c.id,
            "card_number": c.card_number,
            "patient_name": c.patient_name,
            "family_group": c.family_group,
            "discount_pct": float(c.discount_pct),
            "max_limit": float(c.max_limit),
            "used_amount": float(c.used_amount),
            "used_count": c.used_count,
            "is_active": c.is_active,
            "created_at": c.created_at.isoformat(),
        }
        for c in cards
    ]


class DiscountCardCreateIn(BaseModel):
    patient_name: str
    family_group: Optional[str] = None
    discount_pct: float = 10.0
    max_limit: float = 5000.0


@router.post("/discount-cards")
def create_discount_card(payload: DiscountCardCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cnt = db.query(DiscountCard).filter(DiscountCard.lab_id == user.lab_id).count()
    cnum = f"DC-{1001 + cnt}"
    card = DiscountCard(
        lab_id=user.lab_id,
        card_number=cnum,
        patient_name=payload.patient_name.strip(),
        family_group=payload.family_group.strip() if payload.family_group else None,
        discount_pct=Decimal(str(payload.discount_pct)),
        max_limit=Decimal(str(payload.max_limit)),
    )
    db.add(card)
    write_audit(db, user, "CREATE_DISCOUNT_CARD", "discount_card", cnum, new_value=payload.patient_name)
    db.commit()
    db.refresh(card)
    return {"id": card.id, "card_number": card.card_number}


@router.put("/discount-cards/{card_id}/toggle")
def toggle_discount_card(card_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    card = db.query(DiscountCard).filter(DiscountCard.id == card_id, DiscountCard.lab_id == user.lab_id).first()
    if not card:
        raise HTTPException(status_code=404, detail="Discount card not found")
    card.is_active = not card.is_active
    db.commit()
    return {"id": card.id, "is_active": card.is_active}


class CorporatePayIn(BaseModel):
    amount: float
    notes: Optional[str] = None


@router.post("/corporate-clients/{client_id}/pay")
def pay_corporate_client(client_id: int, payload: CorporatePayIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.query(CorporateClient).filter(CorporateClient.id == client_id, CorporateClient.lab_id == user.lab_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Corporate client not found")
    amt = Decimal(str(payload.amount))
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    c.paid = c.paid + amt
    c.balance = max(Decimal("0.00"), c.billed - c.paid)
    write_audit(db, user, "CORPORATE_PAYMENT", "corporate_client", c.name, new_value=f"Paid Rs {amt}")
    db.commit()
    return {"id": c.id, "paid": float(c.paid), "balance": float(c.balance)}


@router.post("/doctor-profit/{doctor_id}/pay")
def pay_doctor_profit(doctor_id: int, payload: CorporatePayIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Doctor).filter(Doctor.id == doctor_id, Doctor.lab_id == user.lab_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    amt = Decimal(str(payload.amount))
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    entry = db.query(DoctorProfitLedger).filter(DoctorProfitLedger.doctor_id == doctor_id).first()
    if not entry:
        entry = DoctorProfitLedger(lab_id=user.lab_id, doctor_id=doctor_id, profit_amount=Decimal("0.00"), paid_amount=amt, status="Paid")
        db.add(entry)
    else:
        entry.paid_amount = entry.paid_amount + amt
    write_audit(db, user, "PAY_DOCTOR_BILL", "doctor", doc.name, new_value=f"Paid Rs {amt}")
    db.add(Expense(
        lab_id=user.lab_id,
        location_id=user.location_id or 1,
        category="Doctor Payment",
        description=f"Doctor Payment: {doc.name}",
        amount=amt,
        recorded_by=user.id,
    ))
    db.commit()
    return {"paid": True, "amount": float(amt)}


@router.get("/cc-bills")
def get_cc_bills_and_payments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import Location
    locs = db.query(Location).filter(Location.lab_id == user.lab_id).all()
    cc_payments = db.query(Expense).filter(Expense.lab_id == user.lab_id, Expense.category == "CC Payment").order_by(Expense.expense_date.desc()).all()
    paid_by_loc: dict = {}
    for cp in cc_payments:
        paid_by_loc[cp.location_id] = paid_by_loc.get(cp.location_id, 0.0) + float(cp.amount)

    bills = []
    for loc in locs:
        invs = db.query(Invoice).filter(Invoice.lab_id == user.lab_id, Invoice.location_id == loc.id).all()
        gross = sum(float(i.total or 0) for i in invs)
        collected = sum(float(i.paid or 0) for i in invs)
        paid_out = paid_by_loc.get(loc.id, 0.0)
        bills.append({
            "location_id": loc.id,
            "code": loc.code,
            "name": loc.name,
            "invoice_count": len(invs),
            "gross_billed": gross,
            "collected": collected,
            "cc_paid": paid_out,
            "balance_due": max(0.0, collected - paid_out),
        })
    return {
        "bills": bills,
        "payments": [
            {
                "id": p.id,
                "location_id": p.location_id,
                "description": p.description,
                "amount": float(p.amount),
                "paid_at": p.expense_date.isoformat() if p.expense_date else "",
            }
            for p in cc_payments
        ],
    }


@router.post("/cc-bills/{location_id}/pay")
def pay_cc_bill(location_id: int, payload: CorporatePayIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import Location
    loc = db.query(Location).filter(Location.id == location_id, Location.lab_id == user.lab_id).first()
    if not loc:
        raise HTTPException(status_code=404, detail="Collection center not found")
    amt = Decimal(str(payload.amount))
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    exp = Expense(
        lab_id=user.lab_id,
        location_id=loc.id,
        category="CC Payment",
        description=f"CC Settlement Payment: {loc.name} ({loc.code})",
        amount=amt,
        recorded_by=user.id,
    )
    db.add(exp)
    write_audit(db, user, "PAY_CC_BILL", "location", loc.code, new_value=f"Paid Rs {amt}")
    db.commit()
    return {"paid": True, "amount": float(amt)}


@router.get("/doctor-payments")
def list_doctor_payments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(Expense).filter(Expense.lab_id == user.lab_id, Expense.category == "Doctor Payment").order_by(Expense.expense_date.desc()).all()
    return [
        {"id": r.id, "description": r.description, "amount": float(r.amount), "paid_at": r.expense_date.isoformat() if r.expense_date else ""}
        for r in rows
    ]


@router.get("/doctor-profit/{doctor_id}/bill")
def get_doctor_bill(
    doctor_id: int,
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.db.models import Location, Laboratory
    doc = db.query(Doctor).filter(Doctor.id == doctor_id, Doctor.lab_id == user.lab_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    scope_loc = resolve_location_scope(user, location_id)
    loc = db.query(Location).filter(Location.lab_id == user.lab_id, Location.id == scope_loc).first() if scope_loc else db.query(Location).filter(Location.lab_id == user.lab_id, Location.is_main == True).first()
    lab = db.query(Laboratory).filter(Laboratory.id == user.lab_id).first()

    q = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.doctor_id == doctor_id)
    if scope_loc:
        q = q.filter(Registration.location_id == scope_loc)
    if date_from:
        q = q.filter(Registration.registered_at >= datetime.strptime(date_from, "%Y-%m-%d"))
    if date_to:
        q = q.filter(Registration.registered_at < datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1))

    regs = q.order_by(Registration.registered_at.asc()).all()
    share_pct = float(doc.share_pct or 0)
    rows = []
    tot_gross = 0.0
    tot_disc = 0.0
    tot_net = 0.0
    tot_share = 0.0
    for r in regs:
        inv = db.query(Invoice).filter(Invoice.registration_id == r.id).first()
        gross = float(inv.subtotal) if inv else sum(float(getattr(rt, "rate", None) or (rt.test.base_rate if rt.test else 0)) for rt in r.tests)
        disc = float(inv.discount_amount) if inv else 0.0
        net = max(0.0, gross - disc)
        sh_amt = round(net * share_pct / 100.0, 2)
        tot_gross += gross
        tot_disc += disc
        tot_net += net
        tot_share += sh_amt
        rows.append({
            "lab_number": r.lab_number,
            "mr_number": r.patient.mr_number if r.patient else "",
            "patient_name": r.patient.name if r.patient else "",
            "registered_at": r.registered_at.isoformat(),
            "tests": ", ".join(rt.test.code for rt in r.tests if rt.test),
            "gross": gross,
            "discount": disc,
            "net": net,
            "doctor_share": sh_amt,
        })
    return {
        "doctor": {"id": doc.id, "name": doc.name, "specialization": doc.specialization, "share_pct": share_pct},
        "header": {
            "lab_name": lab.name if lab else "Laboratory",
            "cc_name": loc.name if loc else "Main Lab",
            "cc_code": loc.code if loc else "",
            "address": (loc.address if loc and loc.address else (lab.address if lab else "")),
            "phone": (loc.phone if loc and loc.phone else (lab.phone if lab else "")),
        },
        "rows": rows,
        "totals": {"gross": tot_gross, "discount": tot_disc, "net": tot_net, "doctor_share": tot_share},
    }


@router.get("/cc-bills/{location_id}/bill")
def get_cc_bill_detail(
    location_id: int,
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.db.models import Location, Laboratory
    scope_loc = resolve_location_scope(user, location_id)
    target_loc_id = scope_loc or location_id
    loc = db.query(Location).filter(Location.id == target_loc_id, Location.lab_id == user.lab_id).first()
    if not loc:
        raise HTTPException(status_code=404, detail="Collection center not found")
    lab = db.query(Laboratory).filter(Laboratory.id == user.lab_id).first()

    q = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.location_id == loc.id)
    if date_from:
        q = q.filter(Registration.registered_at >= datetime.strptime(date_from, "%Y-%m-%d"))
    if date_to:
        q = q.filter(Registration.registered_at < datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1))
    regs = q.order_by(Registration.registered_at.asc()).all()

    rows = []
    tot_gross = 0.0
    tot_disc = 0.0
    tot_net = 0.0
    tot_paid = 0.0
    for r in regs:
        inv = db.query(Invoice).filter(Invoice.registration_id == r.id).first()
        gross = float(inv.subtotal) if inv else 0.0
        disc = float(inv.discount_amount) if inv else 0.0
        net = float(inv.total) if inv else 0.0
        paid = float(inv.paid) if inv else 0.0
        tot_gross += gross
        tot_disc += disc
        tot_net += net
        tot_paid += paid
        rows.append({
            "lab_number": r.lab_number,
            "mr_number": r.patient.mr_number if r.patient else "",
            "patient_name": r.patient.name if r.patient else "",
            "patient_mobile": r.patient.mobile if r.patient else "",
            "patient_age_gender": f"{r.patient.age_years}y / {r.patient.gender}" if r.patient else "",
            "doctor_name": r.doctor.name if r.doctor else "Self / Walk-in",
            "patient_type": r.patient_type,
            "registered_at": r.registered_at.isoformat(),
            "tests": ", ".join(rt.test.code for rt in r.tests if rt.test),
            "gross": gross,
            "discount": disc,
            "net": net,
            "paid": paid,
            "balance": max(0.0, net - paid),
        })
    return {
        "header": {
            "lab_name": lab.name if lab else "Laboratory",
            "cc_name": loc.name,
            "cc_code": loc.code,
            "address": loc.address or (lab.address if lab else ""),
            "phone": loc.phone or (lab.phone if lab else ""),
        },
        "rows": rows,
        "totals": {"gross": tot_gross, "discount": tot_disc, "net": tot_net, "paid": tot_paid, "balance": max(0.0, tot_net - tot_paid)},
    }


class GeneratedBillCreateIn(BaseModel):
    bill_type: str  # cc | doctor
    target_id: int
    target_name: str
    date_from: str
    date_to: str
    due_date: Optional[str] = None
    extra_discount: float = 0.0
    send_now: bool = False
    rows: List[dict] = []
    totals: dict = {}


@router.get("/generated-bills")
def list_generated_bills(
    bill_type: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    import json
    from app.db.models import GeneratedBill
    q = db.query(GeneratedBill).filter(GeneratedBill.lab_id == user.lab_id)
    if bill_type:
        q = q.filter(GeneratedBill.bill_type == bill_type)
    if user.location_id is not None and bill_type == "cc":
        q = q.filter(GeneratedBill.target_id == user.location_id)
    bills = q.order_by(GeneratedBill.id.desc()).all()
    out = []
    for b in bills:
        try:
            items = json.loads(b.items_json or "[]")
        except Exception:
            items = []
        out.append({
            "id": b.id,
            "bill_number": b.bill_number,
            "bill_type": b.bill_type,
            "target_id": b.target_id,
            "target_name": b.target_name,
            "date_from": b.date_from,
            "date_to": b.date_to,
            "due_date": b.due_date,
            "patient_count": b.patient_count,
            "gross_amount": float(b.gross_amount),
            "discount_amount": float(b.discount_amount),
            "net_amount": float(b.net_amount),
            "paid_amount": float(b.paid_amount),
            "balance_due": float(b.balance_due),
            "status": b.status,
            "sent_at": b.sent_at.isoformat() if b.sent_at else None,
            "created_at": b.created_at.isoformat(),
            "items": items,
        })
    return out


@router.post("/generated-bills")
def create_generated_bill(payload: GeneratedBillCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    import json
    from app.db.models import GeneratedBill
    prefix = "CCB" if payload.bill_type == "cc" else "DRB"
    cnt = db.query(GeneratedBill).filter(GeneratedBill.lab_id == user.lab_id, GeneratedBill.bill_type == payload.bill_type).count()
    bill_num = f"{prefix}-{cnt + 1:04d}"
    gross = Decimal(str(payload.totals.get("gross", 0) or 0))
    disc = Decimal(str(payload.totals.get("discount", 0) or 0)) + Decimal(str(payload.extra_discount or 0))
    net = max(Decimal("0.00"), Decimal(str(payload.totals.get("net", 0) or 0)) - Decimal(str(payload.extra_discount or 0)))
    paid = Decimal(str(payload.totals.get("paid", 0) or 0))
    bal = max(Decimal("0.00"), net - paid)
    st = "Paid" if net > 0 and bal <= 0 else ("Sent" if payload.send_now else "Generated")
    gb = GeneratedBill(
        lab_id=user.lab_id,
        bill_number=bill_num,
        bill_type=payload.bill_type,
        target_id=payload.target_id,
        target_name=payload.target_name,
        date_from=payload.date_from,
        date_to=payload.date_to,
        due_date=payload.due_date,
        patient_count=len(payload.rows),
        gross_amount=gross,
        discount_amount=disc,
        net_amount=net,
        paid_amount=paid,
        balance_due=bal,
        status=st,
        sent_at=datetime.now(timezone.utc).replace(tzinfo=None) if payload.send_now else None,
        items_json=json.dumps(payload.rows),
    )
    db.add(gb)
    write_audit(db, user, "CREATE_GENERATED_BILL", payload.bill_type, bill_num, new_value=f"{payload.target_name} ({len(payload.rows)} patients)")
    db.commit()
    db.refresh(gb)
    return {"id": gb.id, "bill_number": gb.bill_number, "status": gb.status}


@router.post("/generated-bills/{bill_id}/send")
def send_generated_bill(bill_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import GeneratedBill
    gb = db.query(GeneratedBill).filter(GeneratedBill.id == bill_id, GeneratedBill.lab_id == user.lab_id).first()
    if not gb:
        raise HTTPException(status_code=404, detail="Generated bill not found")
    if gb.status == "Generated":
        gb.status = "Sent"
    gb.sent_at = datetime.now(timezone.utc).replace(tzinfo=None)
    write_audit(db, user, "SEND_GENERATED_BILL", gb.bill_type, gb.bill_number, new_value=gb.target_name)
    db.commit()
    return {"sent": True, "status": gb.status}


class GeneratedBillPayIn(BaseModel):
    amount: float
    method: str = "Cash"
    notes: Optional[str] = None


@router.post("/generated-bills/{bill_id}/pay")
def pay_generated_bill(bill_id: int, payload: GeneratedBillPayIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import GeneratedBill
    gb = db.query(GeneratedBill).filter(GeneratedBill.id == bill_id, GeneratedBill.lab_id == user.lab_id).first()
    if not gb:
        raise HTTPException(status_code=404, detail="Generated bill not found")
    amt = Decimal(str(payload.amount or 0))
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Payment amount must be positive")
    gb.paid_amount = Decimal(gb.paid_amount) + amt
    gb.balance_due = max(Decimal("0.00"), Decimal(gb.net_amount) - Decimal(gb.paid_amount))
    gb.status = "Paid" if gb.balance_due <= 0 else "Partial"
    if gb.bill_type == "doctor":
        doc = db.query(Doctor).filter(Doctor.id == gb.target_id, Doctor.lab_id == user.lab_id).first()
        if doc:
            doc.paid_amount = Decimal(doc.paid_amount or 0) + amt
    write_audit(db, user, "PAY_GENERATED_BILL", gb.bill_type, gb.bill_number, new_value=f"Paid Rs {amt} ({payload.method})")
    db.commit()
    return {"paid": True, "status": gb.status, "balance_due": float(gb.balance_due)}
