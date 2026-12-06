from datetime import datetime, date, timezone
from io import BytesIO
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.graphics.barcode import code128
from app.db.session import get_db
from app.db.models import (
    User, Registration, RegistrationTest, TestParameter, Parameter,
    Result, ResultVersion, Verification, CriticalResult, Report,
    WorkflowRule, QCRun, QCLot, Sample, Patient, PrintTemplate,
    Laboratory, LabSetting, Interpretation
)
import json
from reportlab.lib import colors
from app.core.security import get_current_user, resolve_location_scope
from app.core.permissions import require_action
from app.services.rules_engine import evaluate_flag, match_reference_range
from app.services.audit import write_audit

router = APIRouter(tags=["Test Results & Reports"])


@router.get("/worklist")
def get_worklist(
    status: str = Query("Pending"),  # Pending | All | Verified | Approved | Released
    search: Optional[str] = Query(None),
    doctor_id: Optional[int] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    q = db.query(Registration).filter(Registration.lab_id == user.lab_id)
    if scope_loc:
        q = q.filter(Registration.location_id == scope_loc)
    if doctor_id:
        q = q.filter(Registration.doctor_id == doctor_id)
    if date_from:
        try:
            df = datetime.combine(date.fromisoformat(date_from), datetime.min.time())
            q = q.filter(Registration.registered_at >= df)
        except ValueError:
            pass
    if date_to:
        try:
            dt = datetime.combine(date.fromisoformat(date_to), datetime.max.time())
            q = q.filter(Registration.registered_at <= dt)
        except ValueError:
            pass

    regs = q.order_by(Registration.id.desc()).limit(200).all()
    out = []
    for r in regs:
        pat = r.patient
        if search:
            sq = search.lower().strip()
            barcodes = [s.barcode.lower() for s in db.query(Sample).filter(Sample.registration_id == r.id).all()]
            match = (
                sq in r.lab_number.lower()
                or sq in pat.mr_number.lower()
                or sq in pat.name.lower()
                or (pat.cnic and sq in pat.cnic.lower())
                or (pat.mobile and sq in pat.mobile.lower())
                or any(sq in bc for bc in barcodes)
            )
            if not match:
                continue

        test_statuses = [rt.status for rt in r.tests]
        if status == "Pending":
            if all(st in ("Approved", "Released") for st in test_statuses) and test_statuses:
                continue
        elif status != "All":
            if status not in test_statuses:
                continue

        has_crit = False
        max_tat = 4
        for rt in r.tests:
            if rt.test and rt.test.tat_hours:
                max_tat = max(max_tat, rt.test.tat_hours)
            for res in rt.results:
                if res.flag in ("CH", "CL"):
                    has_crit = True

        # Urgent priority halves the SLA window
        sla_hours = max(1, max_tat // 2) if r.priority == "Urgent" else max_tat
        elapsed_hrs = round((datetime.now(timezone.utc).replace(tzinfo=None) - r.registered_at).total_seconds() / 3600.0, 1)
        all_done = all(rt.status in ("Verified", "Approved", "Completed") for rt in r.tests) if r.tests else False
        if all_done:
            sla_status = "Completed"
        elif elapsed_hrs > sla_hours:
            sla_status = "Overdue"
        elif elapsed_hrs >= sla_hours * 0.75:
            sla_status = "Due Soon"
        else:
            sla_status = "On Time"

        out.append({
            "registration_id": r.id,
            "lab_number": r.lab_number,
            "mr_number": pat.mr_number,
            "patient_name": pat.name,
            "age_years": pat.age_years,
            "gender": pat.gender,
            "doctor_name": r.doctor.name if r.doctor else "Walk-in",
            "priority": r.priority,
            "location_name": r.location.name if r.location else "",
            "registered_at": r.registered_at.isoformat(),
            "tat_hours": sla_hours,
            "elapsed_hours": elapsed_hrs,
            "sla_status": sla_status,
            "has_critical": has_crit,
            "tests": [
                {
                    "registration_test_id": rt.id,
                    "test_id": rt.test_id,
                    "test_code": rt.test.code,
                    "test_name": rt.test.name,
                    "status": rt.status,
                }
                for rt in r.tests
            ],
        })
    return out


@router.get("/results/{registration_id}")
def get_registration_results(
    registration_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, None)
    reg = db.query(Registration).filter(Registration.id == registration_id, Registration.lab_id == user.lab_id).first()
    if not reg or (scope_loc and reg.location_id != scope_loc):
        raise HTTPException(status_code=404, detail="Registration not found")

    pat = reg.patient
    rpt = db.query(Report).filter(Report.registration_id == reg.id).first()
    tests_out = []
    for rt in reg.tests:
        tps = (
            db.query(TestParameter)
            .filter(TestParameter.test_id == rt.test_id)
            .order_by(TestParameter.sort_order.asc())
            .all()
        )
        existing_map = {res.parameter_id: res for res in rt.results}
        params_out = []
        for tp in tps:
            p = tp.parameter
            res = existing_map.get(p.id)
            _, _, _, norm_text = evaluate_flag(db, p, "", pat.gender, pat.age_years)
            from app.db.models import ReferenceRange
            all_rr = db.query(ReferenceRange).filter(ReferenceRange.parameter_id == p.id).all()
            rr = match_reference_range(all_rr, pat.gender or "All", pat.age_years)
            param_interps = (
                db.query(Interpretation)
                .filter(Interpretation.lab_id == reg.lab_id, Interpretation.parameter_id == p.id)
                .order_by(Interpretation.sort_order.asc())
                .all()
            )
            param_saved_notes = [ln.strip() for ln in (p.default_note or "").splitlines() if ln.strip()]
            for pi in param_interps:
                if (pi.condition_type or "").lower() == "note" and pi.text and pi.text.strip() not in param_saved_notes:
                    param_saved_notes.append(pi.text.strip())
            param_interp_opts = [
                {"title": pi.title or "", "condition_type": pi.condition_type, "text": pi.text}
                for pi in param_interps
                if (pi.condition_type or "").lower() != "note" and pi.text
            ]
            params_out.append({
                "parameter_id": p.id,
                "code": p.code or f"P{tp.sort_order:02d}",
                "name": p.name,
                "group_header": p.group_header or "",
                "method": p.method or "",
                "unit": p.unit or "",
                "result_type": p.result_type,
                "decimals": p.decimals,
                "required_before_verify": p.required_before_verify,
                "dropdown_options": p.dropdown_options or "",
                "formula_expression": p.formula_expression or "",
                "default_note": p.default_note or "",
                "default_interpretation": p.default_interpretation or "",
                "saved_notes": param_saved_notes,
                "interp_options": param_interp_opts,
                "normal_range_text": (res.normal_range_text if res and res.normal_range_text else norm_text) or "—",
                "normal_low": float(rr.normal_low) if rr and rr.normal_low is not None else None,
                "normal_high": float(rr.normal_high) if rr and rr.normal_high is not None else None,
                "critical_low": float(rr.critical_low) if rr and rr.critical_low is not None else None,
                "critical_high": float(rr.critical_high) if rr and rr.critical_high is not None else None,
                "value_text": res.value_text if res else "",
                "symbol": res.symbol if res else "",
                "flag": res.flag if res else None,
                "interpretation": (res.interpretation if res and res.interpretation else p.default_interpretation) or "",
                "entered_at": res.entered_at.isoformat() if res else None,
                **(lambda prev_row: {
                    "prev_value": prev_row.value_text if prev_row else None,
                    "delta_pct": (
                        round(((float(res.value_text) - float(prev_row.value_text)) / abs(float(prev_row.value_text))) * 100.0, 1)
                        if (res and prev_row and prev_row.value_text and res.value_text and prev_row.value_text.replace(".", "", 1).replace("-", "", 1).isdigit() and res.value_text.replace(".", "", 1).replace("-", "", 1).isdigit() and float(prev_row.value_text) != 0)
                        else None
                    ),
                    "delta_flag": (
                        abs((float(res.value_text) - float(prev_row.value_text)) / float(prev_row.value_text)) >= 0.25
                        if (res and prev_row and prev_row.value_text and res.value_text and prev_row.value_text.replace(".", "", 1).replace("-", "", 1).isdigit() and res.value_text.replace(".", "", 1).replace("-", "", 1).isdigit() and float(prev_row.value_text) != 0)
                        else False
                    ),
                })(
                    db.query(Result)
                    .join(RegistrationTest, Result.registration_test_id == RegistrationTest.id)
                    .join(Registration, RegistrationTest.registration_id == Registration.id)
                    .filter(
                        Registration.patient_id == pat.id,
                        Registration.id != reg.id,
                        Result.parameter_id == p.id,
                        Result.value_text != "",
                    )
                    .order_by(Result.entered_at.desc())
                    .first()
                ),
                "history_series": [
                    {
                        "date": h_row.entered_at.strftime("%d %b %y") if h_row.entered_at else "",
                        "value_text": h_row.value_text,
                        "value_num": float(h_row.value_text)
                        if (h_row.value_text and h_row.value_text.replace(".", "", 1).replace("-", "", 1).isdigit())
                        else None,
                    }
                    for h_row in db.query(Result)
                    .join(RegistrationTest, Result.registration_test_id == RegistrationTest.id)
                    .join(Registration, RegistrationTest.registration_id == Registration.id)
                    .filter(
                        Registration.patient_id == pat.id,
                        Result.parameter_id == p.id,
                        Result.value_text != "",
                    )
                    .order_by(Result.entered_at.asc())
                    .all()
                ][-3:],
            })
        # If test has no parameters (e.g. Blood Group), provide a single virtual/direct entry
        if not params_out and rt.test.code == "BG":
            # Ensure a Blood Group parameter exists or return empty
            pass

        ver_hist = (
            db.query(Verification)
            .filter(Verification.registration_test_id == rt.id)
            .order_by(Verification.at.desc())
            .all()
        )
        t_interps = (
            db.query(Interpretation)
            .filter(Interpretation.lab_id == reg.lab_id, Interpretation.test_id == rt.test_id, Interpretation.parameter_id.is_(None))
            .order_by(Interpretation.sort_order.asc())
            .all()
        )
        test_note_opts = [it.text.strip() for it in t_interps if (it.condition_type or "").lower() == "note" and it.text]
        test_interp_opts = [
            {"title": it.title or "", "condition_type": it.condition_type, "text": it.text}
            for it in t_interps
            if (it.condition_type or "").lower() != "note" and it.text
        ]
        sel_notes: list = []
        if getattr(rt, "selected_notes_json", None):
            try:
                sel_notes = json.loads(rt.selected_notes_json)
            except Exception:
                sel_notes = []
        tests_out.append({
            "registration_test_id": rt.id,
            "test_id": rt.test_id,
            "test_code": rt.test.code,
            "test_name": rt.test.name,
            "report_body_style": getattr(rt.test, "report_body_style", None) or "Standard Table",
            "status": rt.status,
            "entered_at": rt.entered_at.isoformat() if rt.entered_at else None,
            "verified_at": rt.verified_at.isoformat() if rt.verified_at else None,
            "approved_at": rt.approved_at.isoformat() if rt.approved_at else None,
            "test_interpretation": getattr(rt, "test_interpretation", None) or "",
            "selected_notes": sel_notes,
            "available_notes": test_note_opts,
            "test_interp_options": test_interp_opts,
            "parameters": params_out,
            "history": [
                {"action": v.action, "comment": v.comment, "at": v.at.isoformat()} for v in ver_hist
            ],
        })

    lab_obj = db.query(Laboratory).filter(Laboratory.id == reg.lab_id).first()
    phc_row = db.query(LabSetting).filter(LabSetting.lab_id == reg.lab_id, LabSetting.setting_key == "phc_reg_number").first()
    tpl_obj = (
        db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id, PrintTemplate.location_id == reg.location_id, PrintTemplate.is_default == True).first()
        or db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id, PrintTemplate.is_default == True).first()
        or db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id).first()
    )
    tpl_cfg = {}
    if tpl_obj and tpl_obj.config_json:
        try:
            tpl_cfg = json.loads(tpl_obj.config_json)
        except Exception:
            tpl_cfg = {}

    return {
        "registration_id": reg.id,
        "lab_number": reg.lab_number,
        "mr_number": pat.mr_number,
        "patient_name": pat.name,
        "age_years": pat.age_years,
        "gender": pat.gender,
        "blood_group": pat.blood_group,
        "doctor_name": reg.doctor.name if reg.doctor else "Walk-in",
        "priority": reg.priority,
        "registered_at": reg.registered_at.isoformat(),
        "report_id": rpt.id if rpt else None,
        "report_number": rpt.report_number if rpt else None,
        "report_status": rpt.status if rpt else "Draft",
        "lab_info": {
            "name": lab_obj.name if lab_obj else "Lab Software Diagnostics",
            "phone": lab_obj.phone if lab_obj else "",
            "address": lab_obj.address if lab_obj else "",
            "phc_reg_number": phc_row.setting_value if phc_row else "",
        },
        "active_template": {
            "id": tpl_obj.id if tpl_obj else None,
            "name": tpl_obj.name if tpl_obj else "Default A4",
            "config": tpl_cfg,
        },
        "tests": tests_out,
    }


class ParamValueIn(BaseModel):
    parameter_id: int
    value_text: str
    interpretation: Optional[str] = None


class SaveTestResultsRequest(BaseModel):
    parameters: List[ParamValueIn]
    edit_reason: Optional[str] = None
    test_interpretation: Optional[str] = None
    selected_notes: Optional[List[str]] = None


@router.put("/results/{registration_test_id}")
def save_test_results(
    registration_test_id: int,
    payload: SaveTestResultsRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "edit_result")
    rt = db.query(RegistrationTest).filter(RegistrationTest.id == registration_test_id).first()
    if not rt or rt.registration.lab_id != user.lab_id:
        raise HTTPException(status_code=404, detail="Test registration not found")

    if payload.test_interpretation is not None:
        rt.test_interpretation = payload.test_interpretation
    if payload.selected_notes is not None:
        rt.selected_notes_json = json.dumps([n for n in payload.selected_notes if str(n).strip()])

    pat = rt.registration.patient
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    for pv in payload.parameters:
        param = db.query(Parameter).filter(Parameter.id == pv.parameter_id).first()
        if not param:
            continue
        flag, num_val, symbol, norm_text = evaluate_flag(db, param, pv.value_text, pat.gender, pat.age_years)
        existing = (
            db.query(Result)
            .filter(Result.registration_test_id == rt.id, Result.parameter_id == param.id)
            .first()
        )
        if existing:
            if existing.value_text != pv.value_text:
                db.add(ResultVersion(
                    result_id=existing.id,
                    old_value=existing.value_text,
                    new_value=pv.value_text,
                    reason=payload.edit_reason or "Edited in Result Entry",
                    changed_by=user.id,
                ))
            existing.value_text = pv.value_text
            existing.value_numeric = num_val
            existing.symbol = symbol
            existing.flag = flag
            existing.normal_range_text = norm_text
            existing.interpretation = pv.interpretation
            existing.entered_by = user.id
            existing.entered_at = now
            res_obj = existing
        else:
            res_obj = Result(
                lab_id=user.lab_id,
                registration_test_id=rt.id,
                parameter_id=param.id,
                value_text=pv.value_text,
                value_numeric=num_val,
                symbol=symbol,
                flag=flag,
                unit=param.unit,
                normal_range_text=norm_text,
                interpretation=pv.interpretation,
                entered_by=user.id,
                entered_at=now,
            )
            db.add(res_obj)
            db.flush()

        # Critical Result Queue
        if flag in ("CH", "CL"):
            crit = db.query(CriticalResult).filter(CriticalResult.result_id == res_obj.id).first()
            if not crit:
                db.add(CriticalResult(lab_id=user.lab_id, result_id=res_obj.id))

    rt.status = "Saved"
    rt.entered_by = user.id
    rt.entered_at = now
    # Automatically move linked sample(s) to Completed when result is entered
    from app.db.models import SampleEvent
    for smp in db.query(Sample).filter(Sample.registration_id == rt.registration_id).all():
        if smp.status != "Completed":
            smp.status = "Completed"
            db.add(SampleEvent(sample_id=smp.id, status="Completed", note=f"Result entered for {rt.test.code}", by_user=user.id))
    db.add(Verification(registration_test_id=rt.id, action="Saved", comment=payload.edit_reason, by_user=user.id))
    write_audit(db, user, "SAVE_RESULTS", "registration_test", rt.id, patient_id=pat.id, new_value=rt.test.code)
    db.commit()
    return {"status": "Saved", "entered_at": now.isoformat()}


class ActionReasonRequest(BaseModel):
    comment: Optional[str] = None


@router.post("/results/{registration_test_id}/return-for-correction")
def return_for_correction(
    registration_test_id: int,
    payload: ActionReasonRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "return_result")
    rt = db.query(RegistrationTest).filter(RegistrationTest.id == registration_test_id).first()
    if not rt or rt.registration.lab_id != user.lab_id:
        raise HTTPException(status_code=404, detail="Test registration not found")
    rt.status = "Returned"
    db.add(Verification(
        registration_test_id=rt.id,
        action="Return",
        comment=payload.comment or "Returned for correction",
        by_user=user.id,
    ))
    write_audit(db, user, "RETURN_FOR_CORRECTION", "registration_test", rt.id, patient_id=rt.registration.patient_id, new_value=payload.comment)
    db.commit()
    return {"status": "Returned"}


@router.post("/results/{registration_test_id}/verify")
def verify_test_result(
    registration_test_id: int,
    payload: ActionReasonRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "verify_result")
    rt = db.query(RegistrationTest).filter(RegistrationTest.id == registration_test_id).first()
    if not rt or rt.registration.lab_id != user.lab_id:
        raise HTTPException(status_code=404, detail="Test registration not found")
    rt.status = "Verified"
    rt.verified_by = user.id
    rt.verified_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Verification(registration_test_id=rt.id, action="Verify", comment=payload.comment, by_user=user.id))
    write_audit(db, user, "VERIFY_RESULT", "registration_test", rt.id, patient_id=rt.registration.patient_id)
    db.commit()
    return {"status": "Verified"}


@router.post("/results/{registration_test_id}/approve")
def approve_test_result(
    registration_test_id: int,
    payload: ActionReasonRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_action(db, user, "approve_report")
    rt = db.query(RegistrationTest).filter(RegistrationTest.id == registration_test_id).first()
    if not rt or rt.registration.lab_id != user.lab_id:
        raise HTTPException(status_code=404, detail="Test registration not found")

    # Workflow rule checks (Scope §8.7 & §11.1)
    rules = {
        wr.rule_key: wr.enabled
        for wr in db.query(WorkflowRule).filter(WorkflowRule.lab_id == user.lab_id).all()
    }
    if rules.get("block_release_uncommunicated_critical", True):
        for res in rt.results:
            if res.flag in ("CH", "CL"):
                crit = db.query(CriticalResult).filter(CriticalResult.result_id == res.id).first()
                if crit and not crit.notified_at:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Blocked by workflow rule: Critical value for {res.parameter.name} must be communicated first.",
                    )

    if rules.get("block_release_failed_qc", False):
        param_ids = [tp.parameter_id for tp in db.query(TestParameter).filter(TestParameter.test_id == rt.test_id).all()]
        if param_ids:
            latest_fail = (
                db.query(QCRun)
                .join(QCLot)
                .filter(QCLot.parameter_id.in_(param_ids), QCRun.status == "Fail")
                .order_by(QCRun.run_at.desc())
                .first()
            )
            if latest_fail and not latest_fail.corrective_action:
                raise HTTPException(
                    status_code=400,
                    detail="Blocked by workflow rule: Unresolved QC failure exists for this test.",
                )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rt.status = "Approved"
    rt.approved_by = user.id
    rt.approved_at = now
    db.add(Verification(registration_test_id=rt.id, action="Approve", comment=payload.comment, by_user=user.id))

    # Approval time = time of the LAST approved test on the registration
    reg = rt.registration
    approved_times = [t.approved_at for t in reg.tests if t.approved_at]
    last_approved_at = max(approved_times) if approved_times else now
    rpt = db.query(Report).filter(Report.registration_id == reg.id).first()
    if rpt:
        rpt.approved_by = user.id
        rpt.approved_at = last_approved_at
        if all(t.status in ("Approved", "Released") for t in reg.tests):
            rpt.status = "Released"
            rpt.released_at = last_approved_at
            reg.status = "Completed"

    write_audit(db, user, "APPROVE_RESULT", "registration_test", rt.id, patient_id=reg.patient_id)
    db.commit()
    return {"status": "Approved"}


@router.get("/critical-results")
def list_critical_results(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    scope_loc = resolve_location_scope(user, None)
    rows = db.query(CriticalResult).filter(CriticalResult.lab_id == user.lab_id).order_by(CriticalResult.id.desc()).all()
    out = []
    for c in rows:
        res = c.result
        if not res:
            continue
        reg = res.registration_test.registration
        if scope_loc and reg.location_id != scope_loc:
            continue
        out.append({
            "id": c.id,
            "registration_id": reg.id,
            "lab_number": reg.lab_number,
            "mr_number": reg.patient.mr_number,
            "patient_name": reg.patient.name,
            "test_name": res.registration_test.test.name,
            "parameter_name": res.parameter.name,
            "value": res.value_text,
            "unit": res.unit,
            "flag": res.flag,
            "notified_to": c.notified_to,
            "method": c.method,
            "notes": c.notes,
            "notified_at": c.notified_at.isoformat() if c.notified_at else None,
        })
    return out


class CriticalCommRequest(BaseModel):
    notified_to: str
    method: str = "Call"
    notes: Optional[str] = None


@router.post("/critical-results/{critical_id}/communication")
def record_critical_comm(
    critical_id: int,
    payload: CriticalCommRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    c = db.query(CriticalResult).filter(CriticalResult.id == critical_id, CriticalResult.lab_id == user.lab_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Critical result not found")
    c.notified_to = payload.notified_to
    c.method = payload.method
    c.notes = payload.notes
    c.notified_by = user.id
    c.notified_at = datetime.now(timezone.utc).replace(tzinfo=None)
    c.acknowledged_at = datetime.now(timezone.utc).replace(tzinfo=None)
    write_audit(db, user, "CRITICAL_COMMUNICATED", "critical_result", c.id, new_value=f"{payload.method} -> {payload.notified_to}")
    db.commit()
    return {"status": "Communicated"}


@router.get("/reports")
def list_reports(
    search: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, None)
    q = db.query(Report).filter(Report.lab_id == user.lab_id)
    reports = q.order_by(Report.id.desc()).limit(200).all()
    out = []
    for r in reports:
        reg = r.registration
        if scope_loc and reg.location_id != scope_loc:
            continue
        pat = reg.patient
        if search:
            sq = search.lower().strip()
            if sq not in r.report_number.lower() and sq not in reg.lab_number.lower() and sq not in pat.mr_number.lower() and sq not in pat.name.lower():
                continue
        out.append({
            "id": r.id,
            "report_number": r.report_number,
            "registration_id": reg.id,
            "lab_number": reg.lab_number,
            "mr_number": pat.mr_number,
            "patient_name": pat.name,
            "tests": ", ".join(rt.test.code for rt in reg.tests),
            "status": r.status,
            "version_no": r.version_no,
            "released_at": r.released_at.isoformat() if r.released_at else None,
        })
    return out


def _render_report_pdf_bytes(db: Session, rpt: Report, body_style: Optional[str] = None, template_id: Optional[int] = None) -> BytesIO:
    reg = rpt.registration
    pat = reg.patient
    lab_obj = db.query(Laboratory).filter(Laboratory.id == reg.lab_id).first()
    phc_row = db.query(LabSetting).filter(LabSetting.lab_id == reg.lab_id, LabSetting.setting_key == "phc_reg_number").first()

    tpl_obj = None
    if template_id:
        tpl_obj = db.query(PrintTemplate).filter(PrintTemplate.id == template_id, PrintTemplate.lab_id == reg.lab_id).first()
    if not tpl_obj:
        tpl_obj = (
            db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id, PrintTemplate.location_id == reg.location_id, PrintTemplate.is_default == True).first()
            or db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id, PrintTemplate.is_default == True).first()
            or db.query(PrintTemplate).filter(PrintTemplate.lab_id == reg.lab_id).first()
        )
    tpl_cfg = {}
    if tpl_obj and tpl_obj.config_json:
        try:
            tpl_cfg = json.loads(tpl_obj.config_json)
        except Exception:
            tpl_cfg = {}

    lab_name = tpl_cfg.get("labName") or (lab_obj.name if lab_obj else "Lab Software Diagnostics")
    lab_sub = tpl_cfg.get("subtitle") or (f"{lab_obj.address or ''} · Tel: {lab_obj.phone or ''}".strip(" ·") if lab_obj else "")
    if phc_row and phc_row.setting_value:
        lab_sub = f"{lab_sub} · PHC Reg: {phc_row.setting_value}".strip(" ·")
    footer_doctors = (
        tpl_cfg.get("footer_doctors")
        or tpl_cfg.get("footerDoctors")
        or [{"name": tpl_cfg.get("pathologist") or "Dr. Sana Tariq", "designation": "Consultant Pathologist", "qualification": "MBBS, FCPS"}]
    )

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4

    def draw_header_and_footer():
        # Top Header Block
        c.setFillColor(colors.HexColor("#0F766E"))
        c.rect(0, h - 8, w, 8, fill=1, stroke=0)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont("Helvetica-Bold", 15)
        c.drawString(40, h - 36, lab_name[:52])
        c.setFont("Helvetica", 8.5)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawString(40, h - 50, lab_sub[:88])

        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont("Helvetica-Bold", 10)
        c.drawRightString(w - 40, h - 36, f"{pat.name} · {pat.age_years or '—'} / {pat.gender}")
        c.setFont("Helvetica", 8.5)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawRightString(w - 40, h - 50, f"Lab No: {reg.lab_number}  |  MR: {pat.mr_number}  |  Rpt: {rpt.report_number}")

        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.line(40, h - 60, w - 40, h - 60)

        # Patient Metadata Box
        c.setFillColor(colors.HexColor("#F8FAFC"))
        c.roundRect(40, h - 102, w - 80, 36, 4, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#1E293B"))
        c.setFont("Helvetica", 8.5)
        c.drawString(48, h - 78, f"Referring Doctor: {reg.doctor.name if reg.doctor else 'Walk-in'}     Priority: {reg.priority}")
        c.drawString(48, h - 92, f"Registered: {reg.registered_at.strftime('%d %b %Y %I:%M %p')}     Status: {rpt.status} (v{rpt.version_no})")

        # Pinned Bottom Footer (up to 6 Doctors on 1 horizontal line + Complete Barcode)
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.line(40, 122, w - 40, 122)
        doc_cols = footer_doctors[:6]
        if doc_cols:
            col_count = max(1, len(doc_cols))
            col_w = (w - 80) / col_count
            compact = col_count >= 5
            name_sz = 7.2 if compact else 8.2
            sub_sz = 6.3 if compact else 7.2
            max_chars = 18 if compact else 24
            for idx, doc in enumerate(doc_cols):
                dx = 40 + idx * col_w
                cx = dx + col_w / 2.0
                # Slim horizontal signature separator per column + subtle vertical divider
                c.setStrokeColor(colors.HexColor("#94A3B8"))
                c.setLineWidth(0.6)
                c.line(dx + 4, 114, dx + col_w - 4, 114)
                if idx < col_count - 1:
                    c.setStrokeColor(colors.HexColor("#E2E8F0"))
                    c.line(dx + col_w, 82, dx + col_w, 114)
                c.setFillColor(colors.HexColor("#0F172A"))
                c.setFont("Helvetica-Bold", name_sz)
                c.drawCentredString(cx, 104, str(doc.get("name", ""))[:max_chars])
                c.setFont("Helvetica", sub_sz)
                c.setFillColor(colors.HexColor("#475569"))
                c.drawCentredString(cx, 95, str(doc.get("designation", ""))[:max_chars + 4])
                if doc.get("qualification"):
                    c.drawCentredString(cx, 86, str(doc.get("qualification", ""))[:max_chars + 4])
            c.setLineWidth(1.0)

        # Bottom Code-128 Barcode pinned at bottom-left + Verification/Entry info at bottom-right
        bc = code128.Code128(reg.lab_number, barHeight=22, barWidth=1.0)
        bc.drawOn(c, 36, 46)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(colors.HexColor("#334155"))
        c.drawString(40, 36, f"{reg.lab_number}  |  {rpt.report_number}")
        c.drawRightString(
            w - 40,
            56,
            f"Approved: {rpt.approved_at.strftime('%d %b %Y %I:%M %p') if rpt.approved_at else 'Pending Verification'}   |   Printed: {datetime.now(timezone.utc).replace(tzinfo=None).strftime('%d %b %Y %I:%M %p')}",
        )
        c.drawRightString(
            w - 40,
            44,
            tpl_cfg.get("footer_note") or "Electronically verified laboratory investigation report · Correlate with clinical findings.",
        )

    draw_header_and_footer()
    y = h - 120
    entry_times = []

    for rt in reg.tests:
        if rt.entered_at:
            entry_times.append(f"{rt.test.code}: {rt.entered_at.strftime('%d %b %I:%M %p')}")
        if y < 165:
            c.showPage()
            draw_header_and_footer()
            y = h - 120

        style = body_style or getattr(rt.test, "report_body_style", None) or "Standard Table"

        c.setFillColor(colors.HexColor("#EFF6FF"))
        c.rect(40, y - 4, w - 80, 18, fill=1, stroke=0)
        c.setFillColor(colors.HexColor("#1E3A8A"))
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(46, y + 1, f"{rt.test.name} ({rt.test.code})")
        c.setFont("Helvetica", 8)
        c.drawRightString(w - 46, y + 1, f"Layout: {style}")
        y -= 22

        if style in ("Range Bars", "Trend Cards", "Trend Slope", "Lipid Risk"):
            for res in rt.results:
                if y < 165:
                    c.showPage()
                    draw_header_and_footer()
                    y = h - 120
                p = res.parameter
                rr = db.query(ReferenceRange).filter(ReferenceRange.parameter_id == p.id).first()
                n_low = float(rr.normal_low) if rr and rr.normal_low is not None else 0.0
                n_high = float(rr.normal_high) if rr and rr.normal_high is not None else 100.0
                val_num = None
                if res.value_text and res.value_text.replace(".", "", 1).replace("-", "", 1).isdigit():
                    val_num = float(res.value_text)

                c.setFillColor(colors.HexColor("#0F172A"))
                c.setFont("Helvetica-Bold", 9.5)
                c.drawString(44, y, f"{p.name} ({res.normal_range_text or f'{n_low}-{n_high}'})")
                flag_txt = f" [{res.flag}]" if res.flag else " [Normal]"
                c.setFillColor(colors.HexColor("#B91C1C" if res.flag in ("H", "CH", "L", "CL") else "#047857"))
                c.drawRightString(w - 44, y, f"{res.value_text or '—'} {res.unit or ''}{flag_txt}")
                y -= 12

                # Graphical 3-zone bar matching reference screenshot #2
                bar_x = 44
                bar_w = w - 88
                seg1 = bar_w * 0.45
                seg2 = bar_w * 0.25
                seg3 = bar_w * 0.30
                c.setFillColor(colors.HexColor("#BBF7D0"))
                c.rect(bar_x, y, seg1, 6, fill=1, stroke=0)
                c.setFillColor(colors.HexColor("#FDE68A"))
                c.rect(bar_x + seg1, y, seg2, 6, fill=1, stroke=0)
                c.setFillColor(colors.HexColor("#FECACA"))
                c.rect(bar_x + seg1 + seg2, y, seg3, 6, fill=1, stroke=0)
                if val_num is not None and n_high > n_low:
                    ratio = max(0.02, min(0.98, (val_num - n_low * 0.5) / ((n_high * 1.4) - n_low * 0.5)))
                    mx = bar_x + ratio * bar_w
                    c.setFillColor(colors.HexColor("#0F172A"))
                    c.rect(mx - 1.5, y - 3, 3, 12, fill=1, stroke=0)
                y -= 10
                if res.interpretation:
                    c.setFillColor(colors.HexColor("#475569"))
                    c.setFont("Helvetica", 8)
                    c.drawString(44, y, res.interpretation[:95])
                    y -= 12
                y -= 6
        else:
            c.setFillColor(colors.HexColor("#475569"))
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(44, y, "INVESTIGATION")
            c.drawString(215, y, "RESULT")
            c.drawString(275, y, "PREV (MAX 2)")
            c.drawString(355, y, "UNIT")
            c.drawString(405, y, "REFERENCE")
            c.drawString(505, y, "FLAG")
            y -= 13
            c.setFont("Helvetica", 9)
            for res in rt.results:
                if y < 145:
                    c.showPage()
                    draw_header_and_footer()
                    y = h - 120
                prev_hist = (
                    db.query(Result)
                    .join(RegistrationTest, Result.registration_test_id == RegistrationTest.id)
                    .join(Registration, RegistrationTest.registration_id == Registration.id)
                    .filter(
                        Registration.patient_id == pat.id,
                        Registration.id != reg.id,
                        Result.parameter_id == res.parameter_id,
                        Result.value_text != "",
                    )
                    .order_by(Result.entered_at.desc())
                    .limit(2)
                    .all()
                )
                prev_str = ", ".join(h_r.value_text for h_r in reversed(prev_hist)) if prev_hist else "—"
                c.setFillColor(colors.HexColor("#0F172A"))
                c.drawString(44, y, res.parameter.name[:30])
                c.setFont("Helvetica-Bold" if res.flag else "Helvetica", 9)
                c.drawString(215, y, str(res.value_text or "—")[:10])
                c.setFont("Helvetica", 8)
                c.setFillColor(colors.HexColor("#64748B"))
                c.drawString(275, y, prev_str[:14])
                c.setFont("Helvetica", 9)
                c.drawString(355, y, str(res.unit or "")[:9])
                c.drawString(405, y, str(res.normal_range_text or "—")[:18])
                c.setFillColor(colors.HexColor("#DC2626" if res.flag else "#059669"))
                c.drawString(505, y, str(res.flag or "Normal"))
                y -= 13
                if res.interpretation:
                    c.setFont("Helvetica-Oblique", 7.5)
                    c.setFillColor(colors.HexColor("#475569"))
                    c.drawString(52, y, f"Note: {res.interpretation[:100]}")
                    y -= 11
        # Test-level Interpretation & Selected Notes always printed AT LAST below parameters
        sel_notes_pdf = []
        if getattr(rt, "selected_notes_json", None):
            try:
                sel_notes_pdf = json.loads(rt.selected_notes_json)
            except Exception:
                sel_notes_pdf = []
        test_interp_pdf = (getattr(rt, "test_interpretation", None) or "").strip()
        if sel_notes_pdf or test_interp_pdf:
            if y < 140:
                c.showPage()
                draw_header_and_footer()
                y = h - 120
            y -= 2
            c.setStrokeColor(colors.HexColor("#CBD5E1"))
            c.line(44, y + 6, w - 44, y + 6)
            if sel_notes_pdf:
                c.setFont("Helvetica", 8)
                c.setFillColor(colors.HexColor("#334155"))
                c.drawString(44, y - 4, ("Notes: " + " | ".join(sel_notes_pdf))[:110])
                y -= 12
            if test_interp_pdf:
                c.setFont("Helvetica-Bold", 8)
                c.setFillColor(colors.HexColor("#1E3A8A"))
                c.drawString(44, y - 4, f"Interpretation: {test_interp_pdf[:105]}")
                y -= 12
        y -= 8

    # Stamp result entry times just above the bottom footer
    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#64748B"))
    c.drawString(40, 124, f"Result Entry Time: {', '.join(entry_times) if entry_times else 'Pending'}")

    c.showPage()
    c.save()
    buf.seek(0)
    return buf


@router.get("/reports/{report_id}/preview")
def preview_report_detail(
    report_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rpt = db.query(Report).filter(Report.id == report_id, Report.lab_id == user.lab_id).first()
    if not rpt:
        raise HTTPException(status_code=404, detail="Report not found")
    return get_registration_results(rpt.registration_id, user, db)


@router.get("/reports/{report_id}/pdf")
def download_report_pdf(
    report_id: int,
    body_style: Optional[str] = Query(None),
    template_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rpt = db.query(Report).filter(Report.id == report_id, Report.lab_id == user.lab_id).first()
    if not rpt:
        raise HTTPException(status_code=404, detail="Report not found")
    buf = _render_report_pdf_bytes(db, rpt, body_style=body_style, template_id=template_id)
    write_audit(db, user, "DOWNLOAD_REPORT_PDF", "report", rpt.id, patient_id=rpt.registration.patient_id)
    db.commit()
    fname = f"{rpt.report_number}.pdf"
    return StreamingResponse(buf, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={fname}"})


@router.get("/public/report-status")
def public_report_status(q: str = Query(..., min_length=2), db: Session = Depends(get_db)):
    from datetime import timedelta
    from app.db.models import Invoice, Sample
    query = q.strip()
    reg = db.query(Registration).filter(Registration.lab_number.ilike(query)).first()
    if not reg:
        rpt_match = db.query(Report).filter(Report.report_number.ilike(query)).first()
        if rpt_match:
            reg = rpt_match.registration
    if not reg:
        pat_match = db.query(Patient).filter(Patient.mr_number.ilike(query), Patient.deleted_at.is_(None)).first()
        if pat_match:
            reg = db.query(Registration).filter(Registration.patient_id == pat_match.id).order_by(Registration.registered_at.desc()).first()
    if not reg:
        pat_mob = db.query(Patient).filter(Patient.mobile.ilike(f"%{query}%"), Patient.deleted_at.is_(None)).first()
        if pat_mob:
            reg = db.query(Registration).filter(Registration.patient_id == pat_mob.id).order_by(Registration.registered_at.desc()).first()
    if not reg:
        raise HTTPException(status_code=404, detail="No patient report found for this Lab No / Report No / MR No / Mobile")

    pat = reg.patient
    rpt = db.query(Report).filter(Report.registration_id == reg.id).first()
    inv = db.query(Invoice).filter(Invoice.registration_id == reg.id).first()
    smps = db.query(Sample).filter(Sample.registration_id == reg.id).all()

    max_tat = max([rt.test.tat_hours for rt in reg.tests if rt.test and rt.test.tat_hours] or [4])
    if reg.priority == "Urgent":
        max_tat = max(1, max_tat // 2)
    est_ready = reg.registered_at + timedelta(hours=max_tat)

    all_approved = all(rt.status in ("Approved", "Released") for rt in reg.tests) if reg.tests else False
    any_verified = any(rt.status == "Verified" for rt in reg.tests)
    any_saved = any(rt.status == "Saved" for rt in reg.tests)
    smp_status = smps[0].status if smps else "Pending"

    if (rpt and rpt.status in ("Approved", "Released")) or all_approved:
        overall_status = "Ready"
    elif any_verified:
        overall_status = "Awaiting Pathologist Approval"
    elif any_saved:
        overall_status = "Result Entry / Technical Verification"
    elif smp_status in ("Collected", "Received", "Processing"):
        overall_status = f"Sample {smp_status}"
    else:
        overall_status = "Sample Pending"

    balance = float(inv.balance) if inv else 0.0
    total_amt = float(inv.total) if inv else 0.0
    paid_amt = float(inv.paid) if inv else 0.0
    payment_pending = balance > 0
    can_download = (overall_status == "Ready") and (not payment_pending) and (rpt is not None)

    report_results = []
    if can_download:
        from app.db.models import ResultValue
        for rt in reg.tests:
            if not rt.test:
                continue
            vals = db.query(ResultValue).filter(ResultValue.registration_test_id == rt.id).all()
            report_results.append({
                "test_name": rt.test.name,
                "test_code": rt.test.code,
                "items": [
                    {
                        "parameter": rv.parameter.name if rv.parameter else "Result",
                        "value": rv.value_text,
                        "unit": rv.parameter.unit if rv.parameter else "",
                        "ref_range": f"{rv.parameter.normal_low or ''} - {rv.parameter.normal_high or ''}".strip(" -") if rv.parameter else "",
                        "flag": rv.flag,
                    }
                    for rv in vals
                ],
            })

    return {
        "patient_name": pat.name if pat else "",
        "mr_number": pat.mr_number if pat else "",
        "lab_number": reg.lab_number,
        "report_number": rpt.report_number if rpt else None,
        "report_id": rpt.id if rpt else None,
        "registered_at": reg.registered_at.isoformat(),
        "estimated_ready_at": est_ready.isoformat(),
        "tat_hours": max_tat,
        "overall_status": overall_status,
        "total_amount": total_amt,
        "paid_amount": paid_amt,
        "balance": balance,
        "payment_pending": payment_pending,
        "can_download": can_download,
        "report_results": report_results,
        "tests": [
            {"test_code": rt.test.code if rt.test else "", "test_name": rt.test.name if rt.test else "", "status": rt.status}
            for rt in reg.tests
        ],
    }


@router.get("/public/reports/{report_id}/pdf")
def public_download_report_pdf(report_id: int, code: str = Query(...), body_style: Optional[str] = Query(None), db: Session = Depends(get_db)):
    from app.db.models import Invoice
    rpt = db.query(Report).filter(Report.id == report_id).first()
    if not rpt:
        raise HTTPException(status_code=404, detail="Report not found")
    reg = rpt.registration
    if not reg or reg.lab_number.lower() != code.strip().lower():
        raise HTTPException(status_code=403, detail="Invalid Lab Number verification code")
    inv = db.query(Invoice).filter(Invoice.registration_id == reg.id).first()
    if inv and float(inv.balance) > 0:
        raise HTTPException(status_code=402, detail=f"Payment pending (Balance: Rs {float(inv.balance):.2f}). Please clear dues to download.")
    if rpt.status not in ("Approved", "Released"):
        raise HTTPException(status_code=400, detail="Report is not finalized yet")

    buf = _render_report_pdf_bytes(db, rpt, body_style=body_style)
    return StreamingResponse(buf, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={rpt.report_number}.pdf"})
