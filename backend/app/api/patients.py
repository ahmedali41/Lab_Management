from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from fastapi.responses import StreamingResponse
import openpyxl
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import or_
from app.db.session import get_db
from app.db.models import (
    User, Patient, Doctor, Panel, Registration, RegistrationTest,
    Test, Invoice, Payment, Sample, SampleEvent, NumberingSetting,
    RateList, Report, RegistrationFieldSetting, DoctorProfitLedger
)
from app.core.security import get_current_user, resolve_location_scope
from app.services.rules_engine import resolve_test_rate
from app.services.audit import write_audit

router = APIRouter(tags=["Patients & Registrations"])


def _next_number(db: Session, lab_id: int, kind: str, location_id: Optional[int] = None) -> str:
    from app.db.models import CCNumberingSetting
    if location_id:
        cc_ns = db.query(CCNumberingSetting).filter(
            CCNumberingSetting.lab_id == lab_id,
            CCNumberingSetting.location_id == location_id,
            CCNumberingSetting.kind == kind,
        ).first()
        if cc_ns:
            val = cc_ns.next_value
            cc_ns.next_value += 1
            return f"{cc_ns.prefix}{val}"
    ns = db.query(NumberingSetting).filter(NumberingSetting.lab_id == lab_id, NumberingSetting.kind == kind).first()
    if not ns:
        ns = NumberingSetting(lab_id=lab_id, kind=kind, prefix=f"{kind}-", frequency="Daily", next_value=1001)
        db.add(ns)
        db.flush()
    val = ns.next_value
    ns.next_value += 1
    return f"{ns.prefix}{val}"


@router.get("/patients")
def list_patients(
    search: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    q = db.query(Patient).filter(Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None))
    if scope_loc:
        q = q.filter(Patient.location_id == scope_loc)
    if date_from:
        dt_f = datetime.strptime(date_from, "%Y-%m-%d")
        q = q.filter(Patient.created_at >= dt_f)
    if date_to:
        dt_t = datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
        q = q.filter(Patient.created_at < dt_t)
    if search:
        s_raw = search.strip()
        s = f"%{s_raw}%"
        s_nodash = f"%{s_raw.replace('-', '')}%"
        from sqlalchemy import func
        q = q.filter(
            or_(
                Patient.mr_number.ilike(s),
                Patient.name.ilike(s),
                Patient.cnic.ilike(s),
                func.replace(Patient.cnic, "-", "").ilike(s_nodash),
                Patient.mobile.ilike(s),
                func.replace(Patient.mobile, "-", "").ilike(s_nodash),
            )
        )
    patients = q.order_by(Patient.id.desc()).limit(200).all()
    out = []
    for p in patients:
        latest_reg = (
            db.query(Registration)
            .filter(Registration.patient_id == p.id)
            .order_by(Registration.id.desc())
            .first()
        )
        # Compute 5-step delivery-style tracking stage (1..5)
        stage = 1
        sample_st = "Pending"
        result_st = "Pending"
        report_st = "Draft"
        if latest_reg:
            smps = db.query(Sample).filter(Sample.registration_id == latest_reg.id).all()
            if smps:
                if any(s.status in ("Collected", "Received", "Processing", "Completed") for s in smps):
                    stage = 2
                    sample_st = "Collected"
                if any(s.status in ("Received", "Processing", "Completed") for s in smps):
                    stage = 3
                    sample_st = "Received"
            rts = latest_reg.tests
            if rts and all(rt.status in ("Saved", "Verified", "Approved", "Released") for rt in rts):
                stage = 4
                result_st = "Saved"
            rpt = db.query(Report).filter(Report.registration_id == latest_reg.id).first()
            if rpt and rpt.status == "Released":
                stage = 5
                report_st = "Released"
        out.append({
            "id": p.id,
            "mr_number": p.mr_number,
            "lab_number": latest_reg.lab_number if latest_reg else None,
            "registration_id": latest_reg.id if latest_reg else None,
            "name": p.name,
            "father_name": p.father_name,
            "age_years": p.age_years,
            "gender": p.gender,
            "cnic": p.cnic,
            "mobile": p.mobile,
            "blood_group": p.blood_group,
            "city": p.city,
            "doctor_id": p.referring_doctor_id,
            "doctor_name": p.doctor.name if p.doctor else "Walk-in",
            "panel_id": p.panel_id,
            "panel_name": p.panel.name if p.panel else None,
            "location_id": p.location_id,
            "location_name": p.location.name if p.location else "",
            "last_visit": latest_reg.registered_at.isoformat() if latest_reg else p.created_at.isoformat(),
            "status": latest_reg.status if latest_reg else "Registered",
            "stage": stage,
            "sample_status": sample_st,
            "result_status": result_st,
            "report_status": report_st,
        })
    return out


@router.get("/patients/import-template")
def download_patients_template(user: User = Depends(get_current_user)):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PatientsTemplate"
    ws.append(["mr_number", "name", "father_name", "cnic", "mobile", "age_years", "gender", "blood_group", "address", "city"])
    ws.append(["", "Sara Ali", "Ali Raza", "35202-1112223-4", "0300-4455667", 28, "Female", "B Positive", "Model Town", "Lahore"])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=patients-import-template.xlsx"},
    )


@router.post("/patients/import")
async def import_patients_excel(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Excel (.xlsx) files only — CSV is not supported")
    content = await file.read()
    wb = openpyxl.load_workbook(BytesIO(content), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        raise HTTPException(status_code=400, detail="Excel file has no data rows")

    from app.db.models import Location
    loc_id = resolve_location_scope(user, None)
    if not loc_id:
        main_loc = db.query(Location).filter(Location.lab_id == user.lab_id, Location.is_main == True).first()
        loc_id = main_loc.id

    # Check CC Security Deposit limit (blank/NULL = unlimited)
    from app.db.models import Location
    loc_obj = db.query(Location).filter(Location.id == loc_id).first()
    if loc_obj:
        if not loc_obj.is_active:
            raise HTTPException(status_code=403, detail=f"Collection Center '{loc_obj.name}' is disabled (security limit exceeded or deactivated).")
        if loc_obj.security_amount is not None:
            outstanding = sum(
                Decimal(inv.balance)
                for inv in db.query(Invoice).filter(Invoice.lab_id == user.lab_id, Invoice.location_id == loc_id).all()
            )
            if outstanding > Decimal(loc_obj.security_amount):
                loc_obj.is_active = False
                db.commit()
                raise HTTPException(
                    status_code=403,
                    detail=f"Collection Center '{loc_obj.name}' disabled: payable ({outstanding}) exceeded security ({loc_obj.security_amount}).",
                ) if main_loc else 1

    imported = 0
    failed = []
    for idx, row in enumerate(rows[1:], start=2):
        mr_raw = str(row[0] or "").strip() if len(row) > 0 else ""
        name = str(row[1] or "").strip() if len(row) > 1 else ""
        father = str(row[2] or "").strip() if len(row) > 2 else None
        cnic = str(row[3] or "").strip() if len(row) > 3 else None
        mobile = str(row[4] or "").strip() if len(row) > 4 else ""
        age_raw = row[5] if len(row) > 5 else 30
        gender = str(row[6] or "Male").strip() if len(row) > 6 else "Male"
        bg = str(row[7] or "").strip() if len(row) > 7 else None
        addr = str(row[8] or "").strip() if len(row) > 8 else None
        city = str(row[9] or "").strip() if len(row) > 9 else None

        if not name or not mobile:
            failed.append({"row": idx, "reason": "Missing name or mobile"})
            continue
        mr = mr_raw or _next_number(db, user.lab_id, "MR")
        if db.query(Patient).filter(Patient.lab_id == user.lab_id, Patient.mr_number == mr).first():
            failed.append({"row": idx, "reason": f"Duplicate MR Number '{mr}'"})
            continue
        try:
            age_val = int(age_raw or 30)
        except Exception:
            age_val = 30
        db.add(Patient(
            lab_id=user.lab_id,
            location_id=loc_id,
            mr_number=mr,
            name=name,
            father_name=father or None,
            cnic=cnic or None,
            mobile=mobile,
            age_years=age_val,
            gender=gender,
            blood_group=bg or None,
            address=addr or None,
            city=city or None,
            created_by=user.id,
        ))
        imported += 1

    write_audit(db, user, "IMPORT_PATIENTS_XLSX", "patient", file.filename, new_value=f"imported={imported}, failed={len(failed)}")
    db.commit()
    return {"imported_count": imported, "failed_rows": failed}


@router.get("/patients/find")
def find_patient(
    q: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, None)
    s = f"%{q.strip()}%"
    query = db.query(Patient).filter(Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None))
    if scope_loc:
        query = query.filter(Patient.location_id == scope_loc)

    # Also match by lab_number or sample barcode
    reg_match = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.lab_number.ilike(s)).all()
    reg_pids = [r.patient_id for r in reg_match]
    sample_match = db.query(Sample).filter(Sample.lab_id == user.lab_id, Sample.barcode.ilike(s)).all()
    sample_pids = [sm.registration.patient_id for sm in sample_match if sm.registration]

    all_pids = list(set(reg_pids + sample_pids))
    from sqlalchemy import func
    s_nodash = f"%{q.strip().replace('-', '')}%"
    conds = [
        Patient.mr_number.ilike(s),
        Patient.name.ilike(s),
        Patient.cnic.ilike(s),
        func.replace(Patient.cnic, "-", "").ilike(s_nodash),
        Patient.mobile.ilike(s),
        func.replace(Patient.mobile, "-", "").ilike(s_nodash),
    ]
    if all_pids:
        conds.append(Patient.id.in_(all_pids))

    patients = query.filter(or_(*conds)).limit(20).all()
    return [
        {
            "id": p.id,
            "mr_number": p.mr_number,
            "name": p.name,
            "age_years": p.age_years,
            "gender": p.gender,
            "mobile": p.mobile,
            "cnic": p.cnic,
            "blood_group": p.blood_group,
        }
        for p in patients
    ]


@router.get("/patients/{patient_id}")
def get_patient_detail(patient_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    scope_loc = resolve_location_scope(user, None)
    p = db.query(Patient).filter(Patient.id == patient_id, Patient.lab_id == user.lab_id).first()
    if not p or (scope_loc and p.location_id != scope_loc):
        raise HTTPException(status_code=404, detail="Patient not found")
    regs = db.query(Registration).filter(Registration.patient_id == p.id).order_by(Registration.id.desc()).all()
    return {
        "id": p.id,
        "mr_number": p.mr_number,
        "name": p.name,
        "father_name": p.father_name,
        "age_years": p.age_years,
        "gender": p.gender,
        "cnic": p.cnic,
        "mobile": p.mobile,
        "whatsapp": p.whatsapp,
        "email": p.email,
        "blood_group": p.blood_group,
        "address": p.address,
        "city": p.city,
        "doctor_name": p.doctor.name if p.doctor else "Walk-in",
        "panel_name": p.panel.name if p.panel else None,
        "photo_url": p.photo_url,
        "passport_image_url": p.passport_image_url,
        "ticket_image_url": p.ticket_image_url,
        "ghcc_number": p.ghcc_number,
        "registrations": [
            {
                "id": r.id,
                "lab_number": r.lab_number,
                "doctor_id": r.doctor_id,
                "panel_id": r.panel_id,
                "patient_type": r.patient_type,
                "priority": r.priority,
                "collection_type": r.collection_type,
                "status": r.status,
                "registered_at": r.registered_at.isoformat(),
                "tests": [rt.test.name for rt in r.tests],
                "test_ids": [rt.test_id for rt in r.tests],
                "test_items": [{"test_id": rt.test_id, "name": rt.test.name, "rate": float(rt.rate)} for rt in r.tests],
                "invoice": (
                    {
                        "id": inv.id,
                        "invoice_number": inv.invoice_number,
                        "total": float(inv.total),
                        "paid": float(inv.paid),
                        "balance": float(inv.balance),
                        "discount_amount": float(inv.discount_amount),
                    }
                    if (inv := db.query(Invoice).filter(Invoice.registration_id == r.id).first())
                    else None
                ),
                "samples": [
                    {
                        "id": s.id,
                        "barcode": s.barcode,
                        "sample_type": s.sample_type,
                        "container": s.container,
                        "status": s.status,
                    }
                    for s in db.query(Sample).filter(Sample.registration_id == r.id).all()
                ],
            }
            for r in regs
        ],
    }


class RegistrationCreateRequest(BaseModel):
    existing_patient_id: Optional[int] = None
    name: str
    father_name: Optional[str] = None
    age_years: Optional[int] = 30
    gender: str = "Male"
    mobile: str
    cnic: Optional[str] = None
    blood_group: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    emergency_contact: Optional[str] = None
    photo_url: Optional[str] = None
    passport_image_url: Optional[str] = None
    ticket_image_url: Optional[str] = None
    ghcc_number: Optional[str] = None
    doctor_id: Optional[int] = None
    panel_id: Optional[int] = None
    panel_rate_list_id: Optional[int] = None
    patient_type: str = "Self"
    priority: str = "Routine"
    collection_type: str = "In Lab"
    sample_collected_now: bool = False
    collected_at: Optional[str] = None
    location_id: Optional[int] = None
    test_ids: List[int]
    discount_type: str = "percent"  # percent | amount
    discount_value: float = 0.0
    paid_amount: float = 0.0
    payment_method: str = "Cash"


@router.post("/patients/upload-doc")
async def upload_patient_doc(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
):
    import os, uuid
    os.makedirs("uploads/patients", exist_ok=True)
    ext = os.path.splitext(file.filename or "img.png")[1].lower() or ".png"
    fname = f"pat_{uuid.uuid4().hex[:10]}{ext}"
    fpath = os.path.join("uploads", "patients", fname)
    with open(fpath, "wb") as f:
        f.write(await file.read())
    return {"url": f"/uploads/patients/{fname}"}


@router.post("/registrations")
def create_registration(
    payload: RegistrationCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not payload.test_ids:
        raise HTTPException(status_code=400, detail="At least one test is required")
    if payload.paid_amount < 0 or payload.discount_value < 0:
        raise HTTPException(status_code=400, detail="Amounts cannot be negative")
    if payload.age_years < 0 or payload.age_years > 150:
        raise HTTPException(status_code=400, detail="Invalid patient age")

    # Enforce Platform Master Admin monthly patient & sample quotas
    from app.db.models import LabSetting, Sample
    month_start = datetime.now(timezone.utc).replace(tzinfo=None).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    max_pat_row = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "max_patients_monthly").first()
    if max_pat_row and max_pat_row.setting_value and max_pat_row.setting_value.isdigit() and int(max_pat_row.setting_value) > 0:
        cur_pats = db.query(Patient).filter(Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None), Patient.created_at >= month_start).count()
        if cur_pats >= int(max_pat_row.setting_value):
            raise HTTPException(status_code=403, detail=f"Monthly patient quota reached ({max_pat_row.setting_value}). Contact Platform Owner.")
    max_smp_row = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "max_samples_monthly").first()
    if max_smp_row and max_smp_row.setting_value and max_smp_row.setting_value.isdigit() and int(max_smp_row.setting_value) > 0:
        cur_smps = db.query(Sample).filter(Sample.lab_id == user.lab_id, Sample.collected_at >= month_start).count()
        if cur_smps >= int(max_smp_row.setting_value):
            raise HTTPException(status_code=403, detail=f"Monthly sample quota reached ({max_smp_row.setting_value}). Contact Platform Owner.")

    from app.core.permissions import get_user_actions
    can_change_cc = get_user_actions(db, user).get("change_cc", False)
    if can_change_cc and payload.location_id:
        loc_id = payload.location_id
    else:
        loc_id = resolve_location_scope(user, None)
    if not loc_id:
        # Default to user's lab main location
        from app.db.models import Location
        main_loc = db.query(Location).filter(Location.lab_id == user.lab_id, Location.is_main == True).first()
        if not main_loc:
            main_loc = db.query(Location).filter(Location.lab_id == user.lab_id).first()
        if not main_loc:
            raise HTTPException(status_code=400, detail="No location configured")
        loc_id = main_loc.id

    # Check CC Security Deposit limit (blank/NULL = unlimited)
    from app.db.models import Location
    loc_obj = db.query(Location).filter(Location.id == loc_id).first()
    if loc_obj:
        if not loc_obj.is_active:
            raise HTTPException(status_code=403, detail=f"Collection Center '{loc_obj.name}' is disabled (security limit exceeded or deactivated).")
        if loc_obj.security_amount is not None:
            outstanding = sum(
                Decimal(inv.balance)
                for inv in db.query(Invoice).filter(Invoice.lab_id == user.lab_id, Invoice.location_id == loc_id).all()
            )
            if outstanding > Decimal(loc_obj.security_amount):
                loc_obj.is_active = False
                db.commit()
                raise HTTPException(
                    status_code=403,
                    detail=f"Collection Center '{loc_obj.name}' disabled: payable ({outstanding}) exceeded security ({loc_obj.security_amount}).",
                )

    # Enforce compulsory fields from RegistrationFieldSetting (Scope §6.4)
    compulsory_fields = (
        db.query(RegistrationFieldSetting)
        .filter(RegistrationFieldSetting.lab_id == user.lab_id, RegistrationFieldSetting.visibility == "Compulsory")
        .all()
    )
    field_map = payload.model_dump()
    for cf in compulsory_fields:
        if cf.field_key in field_map and not field_map.get(cf.field_key):
            raise HTTPException(status_code=400, detail=f"Field '{cf.label}' is compulsory")

    # Patient
    if payload.existing_patient_id:
        patient = db.query(Patient).filter(Patient.id == payload.existing_patient_id, Patient.lab_id == user.lab_id).first()
        if not patient:
            raise HTTPException(status_code=404, detail="Existing patient not found")
    else:
        mr_number = _next_number(db, user.lab_id, "MR", loc_id)
        patient = Patient(
            lab_id=user.lab_id,
            location_id=loc_id,
            mr_number=mr_number,
            name=payload.name.strip(),
            father_name=payload.father_name,
            age_years=payload.age_years,
            gender=payload.gender,
            mobile=payload.mobile.strip(),
            cnic=payload.cnic,
            blood_group=payload.blood_group,
            address=payload.address,
            city=payload.city,
            emergency_contact=payload.emergency_contact,
            photo_url=payload.photo_url,
            passport_image_url=payload.passport_image_url,
            ticket_image_url=payload.ticket_image_url,
            ghcc_number=payload.ghcc_number,
            referring_doctor_id=payload.doctor_id,
            panel_id=payload.panel_id,
            created_by=user.id,
        )
        db.add(patient)
        db.flush()

    lab_number = _next_number(db, user.lab_id, "LAB", loc_id)
    reg_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    if payload.collected_at:
        try:
            reg_dt = datetime.fromisoformat(payload.collected_at)
        except Exception:
            pass
    reg = Registration(
        lab_id=user.lab_id,
        location_id=loc_id,
        lab_number=lab_number,
        patient_id=patient.id,
        doctor_id=payload.doctor_id,
        panel_id=payload.panel_id,
        patient_type=payload.patient_type,
        priority=payload.priority,
        collection_type=payload.collection_type,
        status="Confirmed",
        registered_by=user.id,
        registered_at=reg_dt,
    )
    db.add(reg)
    db.flush()

    from app.db.models import Rate
    subtotal = Decimal("0.00")
    tests = db.query(Test).filter(Test.lab_id == user.lab_id, Test.id.in_(payload.test_ids)).all()
    rl_rates = {}
    if payload.panel_rate_list_id:
        for rr in db.query(Rate).filter(Rate.rate_list_id == payload.panel_rate_list_id).all():
            rl_rates[rr.test_id] = Decimal(rr.rate)
    for idx, t in enumerate(tests, start=1):
        if t.id in rl_rates:
            rate_val, rate_src = rl_rates[t.id], "Panel Rate List"
        else:
            rate_val, rate_src = resolve_test_rate(db, user.lab_id, t, loc_id, payload.doctor_id, payload.panel_id)
        subtotal += rate_val
        rt = RegistrationTest(
            registration_id=reg.id,
            test_id=t.id,
            rate=rate_val,
            rate_source=rate_src,
            sample_type=t.sample_type,
            status="Pending",
        )
        db.add(rt)
        db.flush()

        # Auto-create sample with Code-128 compatible barcode
        bc = f"{lab_number}-{t.code}"
        smp_status = "Collected" if payload.sample_collected_now else "Pending"
        smp = Sample(
            lab_id=user.lab_id,
            location_id=loc_id,
            registration_id=reg.id,
            registration_test_id=rt.id,
            barcode=bc,
            sample_type=t.sample_type,
            container=t.container,
            status=smp_status,
            collected_by=user.id if payload.sample_collected_now else None,
            collected_at=reg_dt if payload.sample_collected_now else None,
        )
        db.add(smp)
        db.flush()
        db.add(SampleEvent(
            sample_id=smp.id,
            status=smp_status,
            note="Sample collected at registration" if payload.sample_collected_now else "Sample created at registration",
            by_user=user.id,
        ))

    # Discount + Bearer Split from Center's RateList (Scope §9.2)
    rl = db.query(RateList).filter(RateList.lab_id == user.lab_id, RateList.location_id == loc_id, RateList.kind == "center").first()
    lab_pct = Decimal(rl.discount_beared_by_lab_pct) if rl else Decimal("100.00")
    ctr_pct = Decimal(rl.discount_beared_by_center_pct) if rl else Decimal("0.00")

    disc_val = Decimal(str(payload.discount_value or 0))
    if payload.discount_type == "percent":
        disc_amount = (subtotal * disc_val / Decimal("100.00")).quantize(Decimal("0.01"))
    else:
        disc_amount = min(disc_val, subtotal).quantize(Decimal("0.01"))

    disc_lab_amt = (disc_amount * lab_pct / Decimal("100.00")).quantize(Decimal("0.01"))
    disc_ctr_amt = (disc_amount - disc_lab_amt).quantize(Decimal("0.01"))
    total = max(Decimal("0.00"), subtotal - disc_amount)
    paid = Decimal(str(payload.paid_amount or 0)).quantize(Decimal("0.01"))
    if paid > total:
        paid = total
    balance = (total - paid).quantize(Decimal("0.01"))

    inv_number = _next_number(db, user.lab_id, "INV", loc_id)
    inv = Invoice(
        lab_id=user.lab_id,
        location_id=loc_id,
        invoice_number=inv_number,
        registration_id=reg.id,
        subtotal=subtotal,
        discount_type=payload.discount_type,
        discount_value=disc_val,
        discount_amount=disc_amount,
        discount_beared_by_lab_pct=lab_pct,
        discount_beared_by_center_pct=ctr_pct,
        discount_lab_amount=disc_lab_amt,
        discount_center_amount=disc_ctr_amt,
        total=total,
        paid=paid,
        balance=balance,
    )
    db.add(inv)
    db.flush()

    if paid > 0:
        db.add(Payment(
            lab_id=user.lab_id,
            location_id=loc_id,
            invoice_id=inv.id,
            amount=paid,
            method=payload.payment_method,
            received_by=user.id,
            approval_status="Received",
        ))
        reg.status = "Paid" if balance == 0 else "Partially Paid"

    # Doctor Profit Ledger
    if payload.doctor_id:
        doc = db.query(Doctor).filter(Doctor.id == payload.doctor_id).first()
        if doc and doc.share_pct:
            profit = (total * Decimal(doc.share_pct) / Decimal("100.00")).quantize(Decimal("0.01"))
            db.add(DoctorProfitLedger(
                lab_id=user.lab_id,
                doctor_id=doc.id,
                registration_id=reg.id,
                profit_amount=profit,
                paid_amount=Decimal("0.00"),
                status="Unpaid",
            ))

    # Create Draft Report
    rpt_number = _next_number(db, user.lab_id, "RPT", loc_id)
    db.add(Report(lab_id=user.lab_id, registration_id=reg.id, report_number=rpt_number, status="Draft", version_no=1))

    write_audit(db, user, "CREATE_REGISTRATION", "registration", reg.id, patient_id=patient.id, new_value=lab_number)
    db.commit()

    return {
        "registration_id": reg.id,
        "patient_id": patient.id,
        "mr_number": patient.mr_number,
        "lab_number": reg.lab_number,
        "invoice_id": inv.id,
        "invoice_number": inv.invoice_number,
        "total": float(inv.total),
        "paid": float(inv.paid),
        "balance": float(inv.balance),
    }


@router.get("/doctors")
def list_doctors(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    docs = db.query(Doctor).filter(Doctor.lab_id == user.lab_id, Doctor.is_active == True).all()
    out = []
    for d in docs:
        patient_cnt = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.doctor_id == d.id).count()
        out.append({
            "id": d.id,
            "name": d.name,
            "specialization": d.specialization,
            "clinic": d.clinic,
            "contact": d.contact,
            "share_pct": float(d.share_pct),
            "patient_count": patient_cnt,
        })
    return out


class DoctorCreate(BaseModel):
    name: str
    specialization: Optional[str] = None
    clinic: Optional[str] = None
    contact: Optional[str] = None
    share_pct: float = 10.0


@router.post("/doctors")
def create_doctor(payload: DoctorCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = Doctor(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        specialization=payload.specialization,
        clinic=payload.clinic,
        contact=payload.contact,
        share_pct=Decimal(str(payload.share_pct)),
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return {"id": doc.id, "name": doc.name}


class PatientUpdateIn(BaseModel):
    name: Optional[str] = None
    father_name: Optional[str] = None
    age_years: Optional[int] = None
    gender: Optional[str] = None
    mobile: Optional[str] = None
    cnic: Optional[str] = None
    blood_group: Optional[str] = None
    address: Optional[str] = None
    ghcc_number: Optional[str] = None


@router.put("/patients/{patient_id}")
def update_patient(patient_id: int, payload: PatientUpdateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pat = db.query(Patient).filter(Patient.id == patient_id, Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None)).first()
    if not pat:
        raise HTTPException(status_code=404, detail="Patient not found")
    scoped_loc = resolve_location_scope(user, None)
    if scoped_loc is not None:
        has_reg = db.query(Registration).filter(Registration.patient_id == pat.id, Registration.location_id == scoped_loc).first()
        if not has_reg:
            raise HTTPException(status_code=403, detail="Not authorized to modify patients from another center")
    if payload.age_years is not None and (payload.age_years < 0 or payload.age_years > 150):
        raise HTTPException(status_code=400, detail="Invalid patient age")
    for field in ("name", "father_name", "age_years", "gender", "mobile", "cnic", "blood_group", "address", "ghcc_number"):
        val = getattr(payload, field)
        if val is not None:
            setattr(pat, field, val.strip() if isinstance(val, str) else val)
    write_audit(db, user, "UPDATE_PATIENT", "patient", pat.mr_number, patient_id=pat.id)
    db.commit()
    return {"updated": True, "id": pat.id}


@router.put("/registrations/{reg_id}")
def update_registration(reg_id: int, payload: RegistrationCreateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    reg = db.query(Registration).filter(Registration.id == reg_id, Registration.lab_id == user.lab_id).first()
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    scoped_loc = resolve_location_scope(user, None)
    if scoped_loc is not None and reg.location_id != scoped_loc:
        raise HTTPException(status_code=403, detail="Not authorized to modify registrations from another center")
    if payload.paid_amount < 0 or payload.discount_value < 0:
        raise HTTPException(status_code=400, detail="Amounts cannot be negative")
    if payload.age_years is not None and (payload.age_years < 0 or payload.age_years > 150):
        raise HTTPException(status_code=400, detail="Invalid patient age")

    pat = reg.patient
    pat.name = payload.name.strip()
    pat.father_name = payload.father_name
    pat.age_years = payload.age_years or pat.age_years
    pat.gender = payload.gender
    pat.mobile = payload.mobile.strip()
    pat.cnic = payload.cnic
    pat.blood_group = payload.blood_group
    pat.address = payload.address
    pat.ghcc_number = payload.ghcc_number
    pat.referring_doctor_id = payload.doctor_id
    pat.panel_id = payload.panel_id

    reg.doctor_id = payload.doctor_id
    reg.panel_id = payload.panel_id
    reg.patient_type = payload.patient_type
    reg.priority = payload.priority
    reg.collection_type = payload.collection_type

    from app.core.permissions import get_user_actions
    if get_user_actions(db, user).get("change_cc", False) and payload.location_id:
        reg.location_id = payload.location_id
        for smp in db.query(Sample).filter(Sample.registration_id == reg.id).all():
            smp.location_id = payload.location_id
        inv_loc = db.query(Invoice).filter(Invoice.registration_id == reg.id).first()
        if inv_loc:
            inv_loc.location_id = payload.location_id

    # Sync newly added tests cleanly
    existing_rt_map = {rt.test_id: rt for rt in reg.tests}
    new_tid_set = set(payload.test_ids)
    for rt in list(reg.tests):
        if rt.test_id not in new_tid_set and rt.status == "Pending":
            db.delete(rt)
    subtotal = Decimal("0.00")
    for tid in payload.test_ids:
        t = db.query(Test).filter(Test.id == tid, Test.lab_id == user.lab_id).first()
        if not t:
            continue
        if tid in existing_rt_map:
            subtotal += Decimal(existing_rt_map[tid].rate)
        else:
            rate_val, rate_src = resolve_test_rate(db, user.lab_id, t, reg.location_id, payload.doctor_id, payload.panel_id)
            db.add(RegistrationTest(
                registration_id=reg.id,
                test_id=tid,
                rate=rate_val,
                rate_source=rate_src,
                sample_type=t.sample_type,
                status="Pending",
            ))
            subtotal += rate_val

    inv = db.query(Invoice).filter(Invoice.registration_id == reg.id).first()
    if inv:
        disc_val = Decimal(str(payload.discount_value or 0))
        disc_amt = (subtotal * disc_val / Decimal("100")).quantize(Decimal("0.01")) if payload.discount_type == "percent" else disc_val.quantize(Decimal("0.01"))
        disc_amt = min(disc_amt, subtotal)
        total = max(Decimal("0.00"), subtotal - disc_amt)
        inv.subtotal = subtotal
        inv.discount_amount = disc_amt
        inv.total = total
        inv.balance = max(Decimal("0.00"), total - Decimal(inv.paid))

    write_audit(db, user, "UPDATE_REGISTRATION", "registration", reg.lab_number, patient_id=pat.id)
    db.commit()
    return {"updated": True, "registration_id": reg.id, "patient_id": pat.id, "lab_number": reg.lab_number}


@router.delete("/patients/{patient_id}")
def delete_patient(patient_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pat = db.query(Patient).filter(Patient.id == patient_id, Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None)).first()
    if not pat:
        raise HTTPException(status_code=404, detail="Patient not found")
    scoped_loc = resolve_location_scope(user, None)
    if scoped_loc is not None:
        has_reg = db.query(Registration).filter(Registration.patient_id == pat.id, Registration.location_id == scoped_loc).first()
        if not has_reg:
            raise HTTPException(status_code=403, detail="Not authorized to delete patients from another center")
    # Block deletion until any paid invoice amount is refunded
    regs = db.query(Registration).filter(Registration.patient_id == pat.id).all()
    for r in regs:
        invs = db.query(Invoice).filter(Invoice.registration_id == r.id).all()
        for inv in invs:
            if float(inv.paid or 0) > 0 and getattr(inv, "status", None) != "Refunded":
                raise HTTPException(
                    status_code=400,
                    detail="Patient cannot be deleted until paid invoice amount is refunded",
                )
    pat.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
    write_audit(db, user, "DELETE_PATIENT", "patient", pat.mr_number, patient_id=pat.id)
    db.commit()
    return {"deleted": True}


@router.get("/doctors/{doctor_id}/patients")
def doctor_patients(doctor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    regs = db.query(Registration).filter(Registration.lab_id == user.lab_id, Registration.doctor_id == doctor_id).order_by(Registration.id.desc()).all()
    return [
        {
            "registration_id": r.id,
            "lab_number": r.lab_number,
            "mr_number": r.patient.mr_number,
            "patient_name": r.patient.name,
            "registered_at": r.registered_at.isoformat(),
            "status": r.status,
            "tests": [rt.test.name for rt in r.tests],
        }
        for r in regs
    ]


@router.put("/doctors/{doctor_id}")
def update_doctor(doctor_id: int, payload: DoctorCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Doctor).filter(Doctor.id == doctor_id, Doctor.lab_id == user.lab_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    doc.name = payload.name.strip()
    doc.specialization = payload.specialization
    doc.clinic = payload.clinic
    doc.contact = payload.contact
    doc.share_pct = Decimal(str(payload.share_pct))
    write_audit(db, user, "UPDATE_DOCTOR", "doctor", doc.name)
    db.commit()
    return {"updated": True, "id": doc.id}


@router.delete("/doctors/{doctor_id}")
def delete_doctor(doctor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Doctor).filter(Doctor.id == doctor_id, Doctor.lab_id == user.lab_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Doctor not found")
    db.delete(doc)
    write_audit(db, user, "DELETE_DOCTOR", "doctor", doc.name)
    db.commit()
    return {"deleted": True}


@router.get("/doctor/portal")
def get_doctor_portal(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import LabSetting, DoctorProfitLedger, Sample
    # Check lab-level doctor visibility settings (controlled by Lab Admin / Master Admin)
    settings_map = {
        s.setting_key: s.setting_value
        for s in db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id).all()
    }
    show_profit = settings_map.get("doctor_show_profit", "true").lower() == "true"
    show_payments = settings_map.get("doctor_show_payments", "true").lower() == "true"
    show_samples = settings_map.get("doctor_show_samples", "true").lower() == "true"

    # Match Doctor record by full_name or username, or show all lab doctors if super/tadmin previewing
    doc = (
        db.query(Doctor)
        .filter(Doctor.lab_id == user.lab_id)
        .filter((Doctor.name.ilike(f"%{user.full_name}%")) | (Doctor.name.ilike(f"%{user.username}%")))
        .first()
    )
    if not doc and user.role and user.role.code in ("super", "tadmin"):
        doc = db.query(Doctor).filter(Doctor.lab_id == user.lab_id).first()

    reg_q = db.query(Registration).filter(Registration.lab_id == user.lab_id)
    if doc:
        reg_q = reg_q.filter(Registration.doctor_id == doc.id)
    elif user.role and user.role.code == "doctor":
        reg_q = reg_q.filter(Registration.id == -1)

    regs = reg_q.order_by(Registration.registered_at.desc()).limit(100).all()
    samples_list = []
    if show_samples:
        for r in regs:
            pat = r.patient
            smps = db.query(Sample).filter(Sample.registration_id == r.id).all()
            inv = db.query(Invoice).filter(Invoice.registration_id == r.id).first()
            samples_list.append({
                "registration_id": r.id,
                "lab_number": r.lab_number,
                "patient_name": pat.name if pat else "",
                "mr_number": pat.mr_number if pat else "",
                "registered_at": r.registered_at.isoformat(),
                "tests": ", ".join(rt.test.code for rt in r.tests if rt.test),
                "sample_status": smps[0].status if smps else "Pending",
                "result_status": r.status,
                "total_amount": float(inv.net_amount) if (inv and show_payments) else None,
                "paid_amount": float(inv.paid_amount) if (inv and show_payments) else None,
                "balance": float(inv.balance) if (inv and show_payments) else None,
            })

    profit_rows = []
    total_earned = 0.0
    total_paid = 0.0
    if show_profit and doc:
        ledgers = db.query(DoctorProfitLedger).filter(DoctorProfitLedger.lab_id == user.lab_id, DoctorProfitLedger.doctor_id == doc.id).order_by(DoctorProfitLedger.created_at.desc()).all()
        for lg in ledgers:
            amt = float(lg.profit_amount)
            total_earned += amt
            if lg.status == "Paid":
                total_paid += amt
            profit_rows.append({
                "id": lg.id,
                "registration_id": lg.registration_id,
                "gross_amount": float(lg.gross_amount),
                "share_pct": float(lg.share_pct),
                "profit_amount": amt,
                "status": lg.status,
                "created_at": lg.created_at.isoformat(),
            })

    return {
        "doctor": {"id": doc.id, "name": doc.name, "specialization": doc.specialization, "share_pct": float(doc.share_pct)} if doc else None,
        "visibility": {"show_profit": show_profit, "show_payments": show_payments, "show_samples": show_samples},
        "summary": {
            "total_referrals": len(regs),
            "total_earned": total_earned if show_profit else None,
            "total_paid": total_paid if (show_profit and show_payments) else None,
            "remaining_balance": max(0.0, total_earned - total_paid) if (show_profit and show_payments) else None,
        },
        "samples": samples_list,
        "profit_ledger": profit_rows,
    }
