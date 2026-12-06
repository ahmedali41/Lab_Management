from datetime import datetime, date, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.db.session import get_db
from app.db.models import (
    User, Patient, Registration, RegistrationTest, Sample, Invoice,
    Payment, CriticalResult, Result, StockBatch, Location, QCRun, TestCategory, Test
)
from app.core.security import get_current_user, resolve_location_scope

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


def _build_notifications(db: Session, user: User, scope_loc: Optional[int]) -> dict:
    items = []
    crit_q = (
        db.query(CriticalResult)
        .join(Result)
        .join(RegistrationTest)
        .join(Registration)
        .filter(CriticalResult.lab_id == user.lab_id)
    )
    if scope_loc:
        crit_q = crit_q.filter(Registration.location_id == scope_loc)
    crit_rows = crit_q.order_by(CriticalResult.id.desc()).limit(25).all()
    for c in crit_rows:
        res = c.result
        rt = res.registration_test if res else None
        reg = rt.registration if rt else None
        pat = reg.patient if reg else None
        items.append({
            "id": f"crit-{c.id}",
            "ref_id": c.id,
            "registration_id": reg.id if reg else None,
            "category": "critical",
            "severity": "crit" if not c.notified_at else "green",
            "status_label": "Pending Call" if not c.notified_at else "Notified",
            "unread": not bool(c.notified_at),
            "title": f"{pat.name if pat else 'Patient'} — {res.parameter.name if res and res.parameter else ''}: {res.value_text if res else ''}",
            "subtitle": f"{rt.test.name if rt and rt.test else ''} · {reg.lab_number if reg else ''}",
            "time": (c.notified_at or c.created_at).isoformat() if (c.notified_at or getattr(c, "created_at", None)) else None,
            "target_menu": "results",
            "target_sub": "critical",
        })

    # Pending Approvals / Returned tests
    app_q = db.query(RegistrationTest).join(Registration).filter(
        Registration.lab_id == user.lab_id,
        RegistrationTest.status.in_(["Saved", "Verified", "Returned"]),
    )
    if scope_loc:
        app_q = app_q.filter(Registration.location_id == scope_loc)
    for rt in app_q.order_by(RegistrationTest.id.desc()).limit(20).all():
        items.append({
            "id": f"app-{rt.id}",
            "ref_id": rt.id,
            "registration_id": rt.registration_id,
            "category": "approval",
            "severity": "crit" if rt.status == "Returned" else "teal",
            "status_label": "Returned" if rt.status == "Returned" else "For Approval",
            "unread": True,
            "title": f"{rt.registration.patient.name} — {rt.test.name}",
            "subtitle": f"{rt.registration.lab_number} · Priority: {rt.registration.priority}",
            "time": rt.entered_at.isoformat() if rt.entered_at else rt.registration.registered_at.isoformat(),
            "target_menu": "results",
            "target_sub": "entry",
        })

    # Stock Expiry & Low Stock
    sb_q = db.query(StockBatch).filter(
        StockBatch.lab_id == user.lab_id,
        (StockBatch.qty_available <= 10) | (StockBatch.expiry_date <= date.today() + timedelta(days=45)),
    )
    if scope_loc:
        sb_q = sb_q.filter(StockBatch.location_id == scope_loc)
    for b in sb_q.order_by(StockBatch.expiry_date.asc()).limit(20).all():
        days_left = (b.expiry_date - date.today()).days if b.expiry_date else 999
        is_crit = days_left <= 7 or float(b.qty_available or 0) <= 3
        items.append({
            "id": f"stock-{b.id}",
            "ref_id": b.id,
            "category": "stock",
            "severity": "crit" if is_crit else "amber",
            "status_label": "Expired/Critical" if days_left <= 0 else (f"Expiring ({days_left}d)" if days_left <= 45 else "Low Stock"),
            "unread": True,
            "title": f"{b.item.name if b.item else 'Stock Item'} (Lot {b.lot_no})",
            "subtitle": f"Avail: {b.qty_available} · Exp: {b.expiry_date.isoformat() if b.expiry_date else '—'}",
            "time": b.expiry_date.isoformat() if b.expiry_date else None,
            "target_menu": "stock",
            "target_sub": "expiry",
        })

    # QC Warnings & Failures
    qc_q = db.query(QCRun).filter(
        QCRun.lab_id == user.lab_id,
        QCRun.status.in_(["Fail", "Warning"]),
    ).order_by(QCRun.id.desc()).limit(15)
    for qr in qc_q.all():
        items.append({
            "id": f"qc-{qr.id}",
            "ref_id": qr.id,
            "category": "qc",
            "severity": "crit" if qr.status == "Fail" else "amber",
            "status_label": qr.status,
            "unread": True,
            "title": f"QC {qr.status}: {qr.lot.parameter.name if qr.lot and qr.lot.parameter else 'Parameter'} ({qr.obtained_value})",
            "subtitle": f"Lot {qr.lot.lot_no if qr.lot else '—'} · Machine: {qr.machine.name if qr.machine else 'Analyzer'}",
            "time": qr.run_at.isoformat() if getattr(qr, "run_at", None) else None,
            "target_menu": "qc",
            "target_sub": "runs",
        })

    # Overdue TAT Alerts
    tat_q = db.query(RegistrationTest).join(Registration).filter(
        Registration.lab_id == user.lab_id,
        RegistrationTest.status.in_(["Pending", "In Progress"]),
    )
    if scope_loc:
        tat_q = tat_q.filter(Registration.location_id == scope_loc)
    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    for rt in tat_q.order_by(Registration.registered_at.asc()).limit(40).all():
        max_tat = rt.test.tat_hours if rt.test and rt.test.tat_hours else 6
        sla = max(1, max_tat // 2) if rt.registration.priority == "Urgent" else max_tat
        elapsed = (now_dt - rt.registration.registered_at).total_seconds() / 3600.0
        if elapsed > sla:
            items.append({
                "id": f"tat-{rt.id}",
                "ref_id": rt.id,
                "registration_id": rt.registration_id,
                "category": "tat",
                "severity": "amber",
                "status_label": f"Overdue ({round(elapsed - sla, 1)}h)",
                "unread": True,
                "title": f"{rt.registration.patient.name} — {rt.test.name}",
                "subtitle": f"{rt.registration.lab_number} · Elapsed {round(elapsed, 1)}h (SLA {sla}h)",
                "time": rt.registration.registered_at.isoformat(),
                "target_menu": "results",
                "target_sub": "entry",
            })

    counts = {
        "total": len(items),
        "unread": sum(1 for x in items if x["unread"]),
        "critical": sum(1 for x in items if x["category"] == "critical"),
        "approval": sum(1 for x in items if x["category"] == "approval"),
        "stock": sum(1 for x in items if x["category"] == "stock"),
        "qc": sum(1 for x in items if x["category"] == "qc"),
        "tat": sum(1 for x in items if x["category"] == "tat"),
    }
    return {"counts": counts, "items": items}


@router.get("/notifications")
def get_notifications(
    location_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    return _build_notifications(db, user, scope_loc)


@router.get("/overview")
def dashboard_overview(
    location_id: Optional[int] = Query(None),
    period: str = Query("week"),  # today | week | month | custom | all
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    scope_loc = resolve_location_scope(user, location_id)
    today_start = datetime.combine(date.today(), datetime.min.time())
    period_end = datetime.combine(date.today(), datetime.max.time())
    if date_from or date_to:
        period_start = datetime.strptime(date_from, "%Y-%m-%d") if date_from else datetime(2000, 1, 1)
        period_end = datetime.combine(datetime.strptime(date_to, "%Y-%m-%d").date(), datetime.max.time()) if date_to else period_end
        trend_days = max(1, min(31, (period_end.date() - period_start.date()).days + 1))
    elif period == "today":
        period_start = today_start
        trend_days = 7
    elif period == "month":
        period_start = datetime.combine(date.today() - timedelta(days=29), datetime.min.time())
        trend_days = 12
    elif period in ("all", "custom"):
        period_start = datetime(2000, 1, 1)
        trend_days = 14
    else:
        period_start = datetime.combine(date.today() - timedelta(days=6), datetime.min.time())
        trend_days = 7

    p_q = db.query(Patient).filter(Patient.lab_id == user.lab_id, Patient.deleted_at.is_(None))
    r_q = db.query(Registration).filter(Registration.lab_id == user.lab_id)
    s_q = db.query(Sample).filter(Sample.lab_id == user.lab_id)
    i_q = db.query(Invoice).filter(Invoice.lab_id == user.lab_id)
    pay_q = db.query(Payment).filter(Payment.lab_id == user.lab_id, Payment.deleted_at.is_(None))
    sb_q = db.query(StockBatch).filter(StockBatch.lab_id == user.lab_id)

    if scope_loc:
        p_q = p_q.filter(Patient.location_id == scope_loc)
        r_q = r_q.filter(Registration.location_id == scope_loc)
        s_q = s_q.filter(Sample.location_id == scope_loc)
        i_q = i_q.filter(Invoice.location_id == scope_loc)
        pay_q = pay_q.filter(Payment.location_id == scope_loc)
        sb_q = sb_q.filter(StockBatch.location_id == scope_loc)

    total_patients = p_q.filter(Patient.created_at >= period_start, Patient.created_at <= period_end).count() if hasattr(Patient, "created_at") else p_q.count()
    todays_regs = r_q.filter(Registration.registered_at >= period_start, Registration.registered_at <= period_end).count()
    pending_samples = s_q.filter(Sample.status.in_(["Pending", "Collected"])).count()

    rt_q = db.query(RegistrationTest).join(Registration).filter(Registration.lab_id == user.lab_id)
    if scope_loc:
        rt_q = rt_q.filter(Registration.location_id == scope_loc)
    pending_results = rt_q.filter(RegistrationTest.status.in_(["Pending", "In Progress", "Returned"])).count()
    pending_approvals = rt_q.filter(RegistrationTest.status.in_(["Saved", "Verified"])).all()

    crit_q = (
        db.query(CriticalResult)
        .join(Result)
        .join(RegistrationTest)
        .join(Registration)
        .filter(CriticalResult.lab_id == user.lab_id)
    )
    if scope_loc:
        crit_q = crit_q.filter(Registration.location_id == scope_loc)
    crit_list = crit_q.order_by(CriticalResult.id.desc()).limit(5).all()

    period_pays = pay_q.filter(Payment.paid_at >= period_start, Payment.paid_at <= period_end).all()
    revenue_total = float(sum(float(p.amount) for p in period_pays))
    outstanding_total = float(sum(float(inv.balance) for inv in i_q.filter(Invoice.issued_at >= period_start, Invoice.issued_at <= period_end).all()))
    stock_alerts = sb_q.filter(
        (StockBatch.qty_available <= 10) | (StockBatch.expiry_date <= date.today() + timedelta(days=45))
    ).count()

    # Trend series
    trend = []
    if period == "today":
        for h_idx in range(6):
            h_start = datetime.combine(date.today(), datetime.min.time()) + timedelta(hours=h_idx * 4)
            h_end = h_start + timedelta(hours=4)
            slot_rev = sum(
                float(p.amount) for p in pay_q.filter(Payment.paid_at >= h_start, Payment.paid_at < h_end).all()
            )
            slot_cnt = r_q.filter(Registration.registered_at >= h_start, Registration.registered_at < h_end).count()
            trend.append({"label": h_start.strftime("%I %p").lstrip("0"), "revenue": slot_rev, "registrations": slot_cnt})
    else:
        anchor_day = period_end.date() if (date_from or date_to) else date.today()
        for i in range(trend_days - 1, -1, -1):
            d = anchor_day - timedelta(days=i)
            d_start = datetime.combine(d, datetime.min.time())
            d_end = datetime.combine(d, datetime.max.time())
            day_rev = sum(
                float(p.amount) for p in pay_q.filter(Payment.paid_at >= d_start, Payment.paid_at <= d_end).all()
            )
            day_cnt = r_q.filter(Registration.registered_at >= d_start, Registration.registered_at <= d_end).count()
            trend.append({"label": d.strftime("%d %b"), "revenue": day_rev, "registrations": day_cnt})

    # Center payment bars (Received / Approved / Remaining) scoped to period
    locs = db.query(Location).filter(Location.lab_id == user.lab_id, Location.is_active == True)
    if scope_loc:
        locs = locs.filter(Location.id == scope_loc)
    center_payments = []
    for loc in locs.all():
        loc_invs = db.query(Invoice).filter(
            Invoice.lab_id == user.lab_id, Invoice.location_id == loc.id, Invoice.issued_at >= period_start, Invoice.issued_at <= period_end
        ).all()
        loc_pays = db.query(Payment).filter(
            Payment.lab_id == user.lab_id,
            Payment.location_id == loc.id,
            Payment.deleted_at.is_(None),
            Payment.paid_at >= period_start,
            Payment.paid_at <= period_end,
        ).all()
        received = sum(float(p.amount) for p in loc_pays if p.approval_status == "Received")
        approved = sum(float(p.amount) for p in loc_pays if p.approval_status == "Approved")
        remaining = sum(float(inv.balance) for inv in loc_invs)
        center_payments.append({
            "location_id": loc.id,
            "center": loc.name,
            "code": loc.code,
            "received": received,
            "approved": approved,
            "remaining": remaining,
            "count": len(loc_pays),
        })

    # Recent registrations
    recent_regs = r_q.order_by(Registration.registered_at.desc()).limit(6).all()

    # Category / Department Breakdown for period
    cat_rows = (
        db.query(TestCategory.name, func.count(RegistrationTest.id), func.coalesce(func.sum(RegistrationTest.rate), 0))
        .join(Test, Test.category_id == TestCategory.id)
        .join(RegistrationTest, RegistrationTest.test_id == Test.id)
        .join(Registration, Registration.id == RegistrationTest.registration_id)
        .filter(
            Registration.lab_id == user.lab_id,
            Registration.registered_at >= period_start,
            Registration.registered_at <= period_end,
        )
    )
    if scope_loc:
        cat_rows = cat_rows.filter(Registration.location_id == scope_loc)
    cat_breakdown = [
        {"category": name, "count": int(cnt), "revenue": float(rev)}
        for name, cnt, rev in cat_rows.group_by(TestCategory.name).order_by(func.count(RegistrationTest.id).desc()).limit(6).all()
    ]

    # Workflow & TAT Pipeline Counts
    pipe_base = db.query(RegistrationTest).join(Registration).filter(
        Registration.lab_id == user.lab_id,
        Registration.registered_at >= period_start,
        Registration.registered_at <= period_end,
    )
    if scope_loc:
        pipe_base = pipe_base.filter(Registration.location_id == scope_loc)
    workflow_pipeline = [
        {"stage": "Pending", "count": pipe_base.filter(RegistrationTest.status == "Pending").count()},
        {"stage": "In Progress", "count": pipe_base.filter(RegistrationTest.status.in_(["In Progress", "Returned"])).count()},
        {"stage": "For Approval", "count": pipe_base.filter(RegistrationTest.status.in_(["Saved", "Verified"])).count()},
        {"stage": "Approved / Ready", "count": pipe_base.filter(RegistrationTest.status.in_(["Approved", "Released", "Completed"])).count()},
    ]

    notif_bundle = _build_notifications(db, user, scope_loc)

    return {
        "kpis": {
            "total_patients": total_patients,
            "todays_registrations": todays_regs,
            "pending_samples": pending_samples,
            "pending_results": pending_results,
            "critical_results": len(crit_list),
            "revenue_today": revenue_total,
            "outstanding_payments": outstanding_total,
            "stock_alerts": stock_alerts,
        },
        "trend": trend,
        "center_payments": center_payments,
        "category_breakdown": cat_breakdown,
        "workflow_pipeline": workflow_pipeline,
        "notifications_summary": notif_bundle["counts"],
        "notifications": notif_bundle["items"][:20],
        "critical_alerts": [
            {
                "id": c.id,
                "patient_name": c.result.registration_test.registration.patient.name if c.result else "",
                "lab_number": c.result.registration_test.registration.lab_number if c.result else "",
                "test_name": c.result.registration_test.test.name if c.result else "",
                "parameter": c.result.parameter.name if c.result else "",
                "value": c.result.value_text if c.result else "",
                "flag": c.result.flag if c.result else "",
                "notified": bool(c.notified_at),
            }
            for c in crit_list
        ],
        "pending_approvals": [
            {
                "registration_id": rt.registration_id,
                "registration_test_id": rt.id,
                "lab_number": rt.registration.lab_number,
                "patient_name": rt.registration.patient.name,
                "test_name": rt.test.name,
                "status": rt.status,
                "priority": rt.registration.priority,
            }
            for rt in pending_approvals[:6]
        ],
        "recent_registrations": [
            {
                "id": r.id,
                "lab_number": r.lab_number,
                "mr_number": r.patient.mr_number,
                "patient_name": r.patient.name,
                "center": r.location.name if r.location else "",
                "priority": r.priority,
                "status": r.status,
                "registered_at": r.registered_at.isoformat(),
            }
            for r in recent_regs
        ],
    }
