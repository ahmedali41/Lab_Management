import json
import os
import uuid
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.db.session import get_db
from datetime import datetime, date, timedelta, timezone
from app.db.models import (
    User, Role, RolePermission, Location, WorkflowRule, NumberingSetting,
    PrintTemplate, RegistrationFieldSetting, AuditLog, Laboratory, WhatsAppTemplate,
    LabSetting, Patient, Registration, Sample, Payment, HardwareAgent,
    CriticalResult, Test, Parameter, TestParameter, ReferenceRange, TestCategory,
    ClientLabPayment, CCNumberingSetting, PHCComplianceItem
)
from app.core.security import get_current_user, hash_password, create_access_token
from app.core.permissions import MENU_CATALOG
from app.services.audit import write_audit

router = APIRouter(prefix="/admin", tags=["Admin & Settings"])


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.role or user.role.code not in ("super", "tadmin"):
        raise HTTPException(status_code=403, detail="Administrator privileges required")
    return user


def require_tadmin(user: User = Depends(get_current_user)) -> User:
    if not user.role or user.role.code != "tadmin":
        raise HTTPException(status_code=403, detail="Administrator (Platform Owner) access only")
    return user


@router.get("/locations")
def list_locations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import Invoice
    locs = db.query(Location).filter(Location.lab_id == user.lab_id).all()
    cc_settings = {
        s.setting_key: s.setting_value
        for s in db.query(LabSetting)
        .filter(
            LabSetting.lab_id == user.lab_id,
            (LabSetting.setting_key.like("cc_allow_change_%")) | (LabSetting.setting_key.like("cc_controls_%")),
        )
        .all()
    }
    default_cc_controls = {
        "can_receive_payments": True,
        "can_give_discount": True,
        "can_refund": False,
        "can_edit_patient": True,
        "can_view_reports": True,
        "can_print_reports": True,
        "max_discount_pct": 100,
    }
    out = []
    for l in locs:
        outstanding = sum(
            float(inv.balance)
            for inv in db.query(Invoice).filter(Invoice.lab_id == user.lab_id, Invoice.location_id == l.id).all()
        )
        ctrls = dict(default_cc_controls)
        if cc_settings.get(f"cc_controls_{l.id}"):
            try:
                ctrls.update(json.loads(cc_settings[f"cc_controls_{l.id}"]))
            except Exception:
                pass
        out.append({
            "id": l.id,
            "name": l.name,
            "code": l.code,
            "type": l.type,
            "payment_type": l.payment_type,
            "is_main": l.is_main,
            "is_active": l.is_active,
            "security_amount": float(l.security_amount) if l.security_amount is not None else None,
            "outstanding": outstanding,
            "allow_cc_change": cc_settings.get(f"cc_allow_change_{l.id}") == "1",
            "controls": ctrls,
        })
    return out


class LocationSecurityUpdate(BaseModel):
    security_amount: Optional[float] = None
    is_active: Optional[bool] = None
    payment_type: Optional[str] = None
    allow_cc_change: Optional[bool] = None
    controls: Optional[dict] = None


@router.patch("/locations/{location_id}")
def update_location_security(
    location_id: int,
    payload: LocationSecurityUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from decimal import Decimal
    loc = db.query(Location).filter(Location.id == location_id, Location.lab_id == user.lab_id).first()
    if not loc:
        raise HTTPException(status_code=404, detail="Location not found")
    if "security_amount" in payload.model_fields_set:
        loc.security_amount = Decimal(str(payload.security_amount)) if payload.security_amount is not None else None
    if payload.is_active is not None:
        loc.is_active = payload.is_active
    if payload.payment_type is not None:
        loc.payment_type = payload.payment_type
    if payload.allow_cc_change is not None:
        skey = f"cc_allow_change_{loc.id}"
        row = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == skey).first()
        sval = "1" if payload.allow_cc_change else "0"
        if not row:
            db.add(LabSetting(lab_id=user.lab_id, setting_key=skey, setting_value=sval))
        else:
            row.setting_value = sval
    if payload.controls is not None:
        ckey = f"cc_controls_{loc.id}"
        crow = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == ckey).first()
        cval = json.dumps(payload.controls)
        if not crow:
            db.add(LabSetting(lab_id=user.lab_id, setting_key=ckey, setting_value=cval))
        else:
            crow.setting_value = cval
    write_audit(db, user, "UPDATE_LOCATION_SECURITY", "location", loc.code, new_value=f"payment_type={loc.payment_type}, security={loc.security_amount}, active={loc.is_active}, allow_cc_change={payload.allow_cc_change}")
    db.commit()
    return {"id": loc.id, "security_amount": float(loc.security_amount) if loc.security_amount is not None else None, "is_active": loc.is_active, "allow_cc_change": payload.allow_cc_change, "controls": payload.controls}


class LocationCreate(BaseModel):
    name: str
    code: str
    type: str = "Lab-Owned Collection Center"
    payment_type: str = "Cash at Center"


@router.post("/locations")
def create_location(payload: LocationCreate, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    max_cc_setting = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "max_collection_centers").first()
    if max_cc_setting and max_cc_setting.setting_value and max_cc_setting.setting_value.isdigit():
        cur_ccs = db.query(Location).filter(Location.lab_id == user.lab_id).count()
        if cur_ccs >= int(max_cc_setting.setting_value):
            raise HTTPException(status_code=403, detail=f"Collection Center limit ({max_cc_setting.setting_value}) reached. Contact platform administrator.")
    loc = Location(
        lab_id=user.lab_id,
        name=payload.name.strip(),
        code=payload.code.strip().upper(),
        type=payload.type,
        payment_type=payload.payment_type,
    )
    db.add(loc)
    write_audit(db, user, "CREATE_LOCATION", "location", loc.code)
    db.commit()
    db.refresh(loc)
    return {"id": loc.id, "code": loc.code}


@router.get("/users")
def list_users(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.lab_id == user.lab_id).all()
    out = []
    for u in users:
        cp = {"allow": {}, "deny": {}}
        if getattr(u, "custom_permissions_json", None):
            try:
                cp = json.loads(u.custom_permissions_json)
            except Exception:
                pass
        is_online = bool(u.last_login_at and (datetime.now(timezone.utc).replace(tzinfo=None) - u.last_login_at).total_seconds() < 900)
        out.append({
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role_id": u.role_id,
            "role_name": u.role.name if u.role else "",
            "role_code": u.role.code if u.role else "",
            "location_id": u.location_id,
            "location_name": u.location.name if u.location else "All Centers",
            "is_active": u.is_active,
            "custom_permissions": cp,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "is_online": is_online,
            "is_current_user": u.id == user.id,
        })
    return out


class UserCreate(BaseModel):
    username: str
    password: str
    full_name: str
    role_id: int
    location_id: Optional[int] = None


@router.post("/users")
def create_user(payload: UserCreate, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    max_emp_setting = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "max_employees").first()
    if max_emp_setting and max_emp_setting.setting_value and max_emp_setting.setting_value.isdigit():
        cur_users = db.query(User).filter(User.lab_id == user.lab_id).count()
        if cur_users >= int(max_emp_setting.setting_value):
            raise HTTPException(status_code=403, detail=f"Employee login limit ({max_emp_setting.setting_value}) reached. Contact platform administrator.")
    if db.query(User).filter(User.username == payload.username.strip()).first():
        raise HTTPException(status_code=400, detail="Username already exists")
    new_u = User(
        lab_id=user.lab_id,
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        role_id=payload.role_id,
        location_id=payload.location_id,
        is_active=True,
    )
    db.add(new_u)
    write_audit(db, user, "CREATE_USER", "user", new_u.username)
    db.commit()
    db.refresh(new_u)
    return {"id": new_u.id, "username": new_u.username}


@router.post("/users/{target_user_id}/toggle-active")
def toggle_user_active(target_user_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    if u.id == user.id:
        raise HTTPException(status_code=400, detail="Cannot deactivate your own active session")
    u.is_active = not u.is_active
    write_audit(db, user, "TOGGLE_USER_ACTIVE", "user", u.username, new_value=str(u.is_active))
    db.commit()
    return {"id": u.id, "is_active": u.is_active}


class ResetPasswordIn(BaseModel):
    new_password: str


@router.post("/users/{target_user_id}/reset-password")
def reset_user_password(
    target_user_id: int,
    payload: ResetPasswordIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    u.password_hash = hash_password(payload.new_password)
    write_audit(db, user, "RESET_USER_PASSWORD", "user", u.username)
    db.commit()
    return {"reset": True}


PRESET_LAB_ROLES = [
    (
        "cc_admin",
        "CC Admin",
        {
            "dashboard": ["overview"],
            "patient": ["list", "new", "doctors"],
            "samples": ["tracking", "home", "labels"],
            "results": ["entry", "critical", "patient-reports"],
            "accounting": ["invoices", "payments"],
            "reports": ["templates", "online"],
        },
        {"add_payment": True, "edit_result": True, "approve_report": True, "export_excel": True, "print_report": True},
    ),
    (
        "cc_reception",
        "CC Receptionist",
        {
            "dashboard": ["overview"],
            "patient": ["list", "new", "doctors"],
            "samples": ["tracking", "home", "labels"],
            "results": ["patient-reports"],
            "accounting": ["invoices", "payments"],
            "reports": ["online"],
        },
        {"add_payment": True, "export_excel": True, "print_report": True},
    ),
    (
        "report_viewer",
        "Only Report View",
        {
            "dashboard": ["overview"],
            "results": ["patient-reports"],
            "reports": ["online"],
        },
        {},
    ),
    (
        "report_printer",
        "Only Report Printing",
        {
            "dashboard": ["overview"],
            "results": ["patient-reports"],
            "reports": ["templates", "online"],
        },
        {"export_excel": True, "print_report": True},
    ),
    (
        "report_approver",
        "Only Report Approval",
        {
            "dashboard": ["overview"],
            "results": ["entry", "critical", "patient-reports"],
        },
        {"approve_report": True, "return_result": True, "print_report": True},
    ),
]


def _ensure_preset_roles(db: Session, lab_id: int):
    added = False
    existing_codes = {r.code for r in db.query(Role).filter(Role.lab_id == lab_id).all()}
    for rcode, rname, perms_dict, acts_dict in PRESET_LAB_ROLES:
        if rcode in existing_codes:
            continue
        r = Role(lab_id=lab_id, code=rcode, name=rname, is_system=True)
        db.add(r)
        db.flush()
        for mkey, subs in perms_dict.items():
            for sk in subs:
                db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))
        for akey, aval in acts_dict.items():
            if aval:
                db.add(RolePermission(role_id=r.id, menu_key="_actions", submenu_key="_actions", action=akey, allowed=True))
        added = True
    if added:
        db.commit()


class UserUpdateIn(BaseModel):
    full_name: Optional[str] = None
    role_id: Optional[int] = None
    location_id: Optional[int] = None  # 0 or None clears CC assignment
    is_active: Optional[bool] = None


@router.put("/users/{target_user_id}")
def update_lab_user(
    target_user_id: int,
    payload: UserUpdateIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    if payload.full_name is not None and payload.full_name.strip():
        u.full_name = payload.full_name.strip()
    if payload.role_id is not None:
        role = db.query(Role).filter(Role.id == payload.role_id, Role.lab_id == user.lab_id).first()
        if not role:
            raise HTTPException(status_code=404, detail="Role not found")
        u.role_id = role.id
    if payload.location_id is not None:
        if payload.location_id == 0:
            u.location_id = None
        else:
            loc = db.query(Location).filter(Location.id == payload.location_id, Location.lab_id == user.lab_id).first()
            if not loc:
                raise HTTPException(status_code=404, detail="Collection center not found")
            u.location_id = loc.id
    if payload.is_active is not None:
        u.is_active = payload.is_active
    write_audit(db, user, "UPDATE_USER", "user", u.username, new_value=f"role={u.role_id},loc={u.location_id}")
    db.commit()
    return {"updated": True, "id": u.id, "role_id": u.role_id, "location_id": u.location_id}


class UserPermsOverrideIn(BaseModel):
    allow: dict = {}
    deny: dict = {}


@router.put("/users/{target_user_id}/permissions")
def update_lab_user_permissions(
    target_user_id: int,
    payload: UserPermsOverrideIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    u.custom_permissions_json = json.dumps({"allow": payload.allow or {}, "deny": payload.deny or {}})
    write_audit(db, user, "UPDATE_USER_PERMS", "user", u.username)
    db.commit()
    return {"updated": True, "id": u.id}


@router.get("/roles")
def list_roles(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _ensure_preset_roles(db, user.lab_id)
    roles = db.query(Role).filter(Role.lab_id == user.lab_id).all()
    out = []
    for r in roles:
        perms = db.query(RolePermission).filter(RolePermission.role_id == r.id, RolePermission.allowed == True).all()
        sub_map = {}
        actions = {}
        for p in perms:
            if p.menu_key == "_actions":
                actions[p.action] = True
            else:
                sub_map.setdefault(p.menu_key, []).append(p.submenu_key)
        if r.code == "super":
            actions.setdefault("change_cc", True)
        out.append({
            "id": r.id,
            "name": r.name,
            "code": r.code,
            "permissions": sub_map,
            "actions": actions,
        })
    return {"roles": out, "catalog": MENU_CATALOG}


class RolePermissionsUpdate(BaseModel):
    permissions: dict  # {menu_key: [submenu_key, ...]}
    actions: dict = {}  # {action_name: bool}


@router.put("/roles/{role_id}/permissions")
def update_role_permissions(
    role_id: int,
    payload: RolePermissionsUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    role = db.query(Role).filter(Role.id == role_id, Role.lab_id == user.lab_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    db.query(RolePermission).filter(RolePermission.role_id == role.id).delete()
    for menu_key, subs in payload.permissions.items():
        for sub_key in subs:
            db.add(RolePermission(role_id=role.id, menu_key=menu_key, submenu_key=sub_key, action="view", allowed=True))
    for act_key, allowed in payload.actions.items():
        if allowed:
            db.add(RolePermission(role_id=role.id, menu_key="_actions", submenu_key="_actions", action=act_key, allowed=True))
    write_audit(db, user, "UPDATE_ROLE_PERMISSIONS", "role", role.name)
    db.commit()
    return {"updated": True}


class RoleCreateIn(BaseModel):
    name: str
    code: Optional[str] = None


@router.post("/roles")
def create_role(payload: RoleCreateIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Role name is required")
    code = (payload.code or name).strip().lower().replace(" ", "_")
    if db.query(Role).filter(Role.lab_id == user.lab_id, Role.code == code).first():
        raise HTTPException(status_code=400, detail=f"Role code '{code}' already exists")
    r = Role(lab_id=user.lab_id, name=name, code=code, is_system=False)
    db.add(r)
    db.flush()
    # Give basic dashboard overview permission by default
    db.add(RolePermission(role_id=r.id, menu_key="dashboard", submenu_key="overview", action="view", allowed=True))
    write_audit(db, user, "CREATE_ROLE", "role", name, new_value=code)
    db.commit()
    db.refresh(r)
    return {"id": r.id, "name": r.name, "code": r.code, "is_system": r.is_system, "permissions": {"dashboard": ["overview"]}, "actions": {}}


@router.put("/roles/{role_id}")
def rename_role(role_id: int, payload: RoleCreateIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    r = db.query(Role).filter(Role.id == role_id, Role.lab_id == user.lab_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Role not found")
    r.name = payload.name.strip()
    if payload.code and not r.is_system:
        r.code = payload.code.strip().lower().replace(" ", "_")
    write_audit(db, user, "UPDATE_ROLE", "role", r.name)
    db.commit()
    return {"updated": True, "id": r.id, "name": r.name, "code": r.code}


@router.delete("/roles/{role_id}")
def delete_role(role_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    r = db.query(Role).filter(Role.id == role_id, Role.lab_id == user.lab_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Role not found")
    if r.is_system:
        raise HTTPException(status_code=400, detail="System roles cannot be deleted")
    if db.query(User).filter(User.role_id == r.id).count() > 0:
        raise HTTPException(status_code=400, detail="Reassign users before deleting this role")
    db.query(RolePermission).filter(RolePermission.role_id == r.id).delete()
    db.delete(r)
    write_audit(db, user, "DELETE_ROLE", "role", r.name)
    db.commit()
    return {"deleted": True}


class UserPermsOverrideIn(BaseModel):
    allow: dict = {}
    deny: dict = {}


@router.get("/users/{target_user_id}/permissions")
def get_user_custom_perms(target_user_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    from app.core.permissions import get_user_permissions
    custom = {"allow": {}, "deny": {}}
    if u.custom_permissions_json:
        try:
            custom = json.loads(u.custom_permissions_json)
        except Exception:
            pass
    return {"user_id": u.id, "custom": custom, "effective": get_user_permissions(db, u), "catalog": MENU_CATALOG}


@router.put("/users/{target_user_id}/permissions")
def update_user_custom_perms(target_user_id: int, payload: UserPermsOverrideIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id, User.lab_id == user.lab_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    u.custom_permissions_json = json.dumps({"allow": payload.allow, "deny": payload.deny})
    write_audit(db, user, "UPDATE_USER_MENUS", "user", u.username, new_value=u.custom_permissions_json)
    db.commit()
    return {"updated": True}


@router.get("/workflow-rules")
def get_workflow_rules(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {
            "id": r.id,
            "rule_key": r.rule_key,
            "label": r.label,
            "enabled": r.enabled,
            "is_locked_by_master": bool(r.is_locked_by_master),
            "scope_type": r.scope_type or "lab",
            "role_id": r.role_id,
            "location_id": r.location_id,
        }
        for r in db.query(WorkflowRule).filter(WorkflowRule.lab_id == user.lab_id).all()
    ]


@router.put("/workflow-rules/{rule_id}")
def toggle_workflow_rule(rule_id: int, enabled: bool = Query(...), user: User = Depends(require_admin), db: Session = Depends(get_db)):
    r = db.query(WorkflowRule).filter(WorkflowRule.id == rule_id, WorkflowRule.lab_id == user.lab_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Rule not found")
    if r.is_locked_by_master and user.role.code != "tadmin":
        raise HTTPException(status_code=403, detail="This workflow rule is locked by Master Administrator")
    r.enabled = enabled
    write_audit(db, user, "TOGGLE_WORKFLOW_RULE", "workflow_rule", r.rule_key, new_value=str(enabled))
    db.commit()
    return {"id": r.id, "enabled": r.enabled}


class WorkflowRuleCreate(BaseModel):
    rule_key: str
    label: str
    enabled: bool = True
    scope_type: str = "lab"
    role_id: Optional[int] = None
    location_id: Optional[int] = None


@router.post("/workflow-rules")
def create_workflow_rule(payload: WorkflowRuleCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role.code not in ("super", "tadmin"):
        raise HTTPException(status_code=403, detail="Super Admin only")
    key = payload.rule_key.strip().lower().replace(" ", "_")
    if db.query(WorkflowRule).filter(WorkflowRule.lab_id == user.lab_id, WorkflowRule.rule_key == key).first():
        raise HTTPException(status_code=400, detail="Rule key already exists")
    r = WorkflowRule(
        lab_id=user.lab_id,
        rule_key=key,
        label=payload.label.strip(),
        enabled=payload.enabled,
        scope_type=payload.scope_type or "lab",
        role_id=payload.role_id,
        location_id=payload.location_id,
    )
    db.add(r)
    write_audit(db, user, "CREATE_WORKFLOW_RULE", "workflow_rule", key, new_value=f"{payload.scope_type}: {payload.label}")
    db.commit()
    db.refresh(r)
    return {"id": r.id, "rule_key": r.rule_key, "label": r.label, "enabled": r.enabled, "scope_type": r.scope_type, "role_id": r.role_id, "location_id": r.location_id}


DEFAULT_WA_TEMPLATES = [
    ("invoice", "Invoice / Registration Receipt", "Dear {patient_name}, your lab registration {lab_number} is confirmed. Total: Rs {total}, Paid: Rs {paid}, Balance: Rs {balance}."),
    ("sample_received", "Sample Received at Lab", "Dear {patient_name}, your sample for {lab_number} ({tests}) has been received at the laboratory."),
    ("report_complete", "Report Complete / Ready", "Dear {patient_name}, your report {report_number} for {lab_number} is ready. You may collect or view it online."),
    ("critical_alert", "Critical Result Alert", "URGENT: Critical value detected for {patient_name} ({lab_number}) in {parameter}: {value}. Please contact the lab immediately."),
]


@router.get("/whatsapp-templates")
def get_whatsapp_templates(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    existing = {t.event_key: t for t in db.query(WhatsAppTemplate).filter(WhatsAppTemplate.lab_id == user.lab_id).all()}
    if not existing:
        for ek, title, msg in DEFAULT_WA_TEMPLATES:
            t = WhatsAppTemplate(lab_id=user.lab_id, event_key=ek, title=title, message_text=msg, is_active=True)
            db.add(t)
            existing[ek] = t
        db.commit()
    return [
        {"event_key": t.event_key, "title": t.title, "message_text": t.message_text, "is_active": t.is_active}
        for t in existing.values()
    ]


class WATemplateUpdate(BaseModel):
    message_text: str
    is_active: bool = True


@router.put("/whatsapp-templates/{event_key}")
def update_whatsapp_template(event_key: str, payload: WATemplateUpdate, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    t = db.query(WhatsAppTemplate).filter(WhatsAppTemplate.lab_id == user.lab_id, WhatsAppTemplate.event_key == event_key).first()
    if not t:
        t = WhatsAppTemplate(lab_id=user.lab_id, event_key=event_key, title=event_key.replace("_", " ").title(), message_text=payload.message_text, is_active=payload.is_active)
        db.add(t)
    else:
        t.message_text = payload.message_text
        t.is_active = payload.is_active
    write_audit(db, user, "UPDATE_WHATSAPP_TEMPLATE", "whatsapp_template", event_key)
    db.commit()
    return {"updated": True}


@router.get("/numbering")
def get_numbering(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {"id": n.id, "kind": n.kind, "prefix": n.prefix, "frequency": n.frequency, "next_value": n.next_value, "is_locked_by_master": bool(n.is_locked_by_master)}
        for n in db.query(NumberingSetting).filter(NumberingSetting.lab_id == user.lab_id).all()
    ]


class NumberingUpdate(BaseModel):
    prefix: str
    frequency: str = "Daily"
    next_value: int


@router.put("/numbering/{setting_id}")
def update_numbering(
    setting_id: int,
    payload: NumberingUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    n = db.query(NumberingSetting).filter(NumberingSetting.id == setting_id, NumberingSetting.lab_id == user.lab_id).first()
    if not n:
        raise HTTPException(status_code=404, detail="Numbering setting not found")
    if n.is_locked_by_master and user.role.code != "tadmin":
        raise HTTPException(status_code=403, detail="This numbering setting is locked by Master Administrator")
    n.prefix = payload.prefix.strip()
    n.frequency = payload.frequency
    n.next_value = payload.next_value
    write_audit(db, user, "UPDATE_NUMBERING", "numbering", n.kind, new_value=f"{n.prefix}{n.next_value} ({n.frequency})")
    db.commit()
    return {"id": n.id, "prefix": n.prefix, "frequency": n.frequency, "next_value": n.next_value}


@router.get("/registration-fields")
def get_reg_fields(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {"id": f.id, "field_key": f.field_key, "label": f.label, "visibility": f.visibility, "sort_order": f.sort_order, "is_locked_by_master": bool(f.is_locked_by_master)}
        for f in db.query(RegistrationFieldSetting)
        .filter(RegistrationFieldSetting.lab_id == user.lab_id)
        .order_by(RegistrationFieldSetting.sort_order.asc(), RegistrationFieldSetting.id.asc())
        .all()
    ]


class ReorderFieldsIn(BaseModel):
    ordered_ids: List[int]


@router.put("/registration-fields/reorder")
def reorder_reg_fields(payload: ReorderFieldsIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    for idx, fid in enumerate(payload.ordered_ids, start=1):
        f = db.query(RegistrationFieldSetting).filter(RegistrationFieldSetting.id == fid, RegistrationFieldSetting.lab_id == user.lab_id).first()
        if f:
            f.sort_order = idx
    write_audit(db, user, "REORDER_REG_FIELDS", "registration_field_settings", "order")
    db.commit()
    return {"reordered": True}


@router.put("/registration-fields/{field_id}")
def update_reg_field(field_id: int, visibility: str = Query(...), user: User = Depends(require_admin), db: Session = Depends(get_db)):
    f = db.query(RegistrationFieldSetting).filter(RegistrationFieldSetting.id == field_id, RegistrationFieldSetting.lab_id == user.lab_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="Field not found")
    if f.is_locked_by_master and user.role.code != "tadmin":
        raise HTTPException(status_code=403, detail="This registration field is locked by Master Administrator")
    f.visibility = visibility
    db.commit()
    return {"id": f.id, "visibility": f.visibility}


@router.get("/print-templates")
def list_print_templates(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [
        {
            "id": t.id,
            "name": t.name,
            "location_id": t.location_id,
            "format": t.format,
            "header_layout": t.header_layout,
            "config_json": t.config_json,
            "is_default": t.is_default,
        }
        for t in db.query(PrintTemplate).filter(PrintTemplate.lab_id == user.lab_id).all()
    ]


class TemplateCreate(BaseModel):
    name: str
    location_id: Optional[int] = None
    format: str = "A4"
    header_layout: str = "50-50"
    config_json: str = "{}"


@router.post("/print-templates")
def create_print_template(payload: TemplateCreate, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    tpl = PrintTemplate(
        lab_id=user.lab_id,
        location_id=payload.location_id,
        name=payload.name.strip(),
        format=payload.format,
        header_layout=payload.header_layout,
        config_json=payload.config_json or "{}",
        is_default=False,
    )
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    return {"id": tpl.id, "name": tpl.name}


class TemplateUpdate(BaseModel):
    name: Optional[str] = None
    location_id: Optional[int] = None
    format: Optional[str] = None
    header_layout: Optional[str] = None
    config_json: Optional[str] = None


@router.put("/print-templates/{template_id}")
def update_print_template(
    template_id: int,
    payload: TemplateUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    tpl = db.query(PrintTemplate).filter(PrintTemplate.id == template_id, PrintTemplate.lab_id == user.lab_id).first()
    if not tpl:
        raise HTTPException(status_code=404, detail="Template not found")
    if payload.name:
        tpl.name = payload.name.strip()
    if payload.location_id is not None:
        tpl.location_id = payload.location_id if payload.location_id > 0 else None
    if payload.format:
        tpl.format = payload.format
    if payload.header_layout:
        tpl.header_layout = payload.header_layout
    if payload.config_json:
        tpl.config_json = payload.config_json
    write_audit(db, user, "UPDATE_PRINT_TEMPLATE", "print_template", tpl.id)
    db.commit()
    return {"updated": True}


@router.delete("/print-templates/{template_id}")
def delete_print_template(template_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    tpl = db.query(PrintTemplate).filter(PrintTemplate.id == template_id, PrintTemplate.lab_id == user.lab_id).first()
    if not tpl:
        raise HTTPException(status_code=404, detail="Template not found")
    db.delete(tpl)
    write_audit(db, user, "DELETE_PRINT_TEMPLATE", "print_template", template_id)
    db.commit()
    return {"deleted": True}


@router.post("/print-templates/{template_id}/images")
async def upload_template_logo(
    template_id: int,
    slot: str = Query("lab_logo"),
    file: UploadFile = File(...),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    tpl = db.query(PrintTemplate).filter(PrintTemplate.id == template_id, PrintTemplate.lab_id == user.lab_id).first()
    if not tpl:
        raise HTTPException(status_code=404, detail="Template not found")
    ext = os.path.splitext(file.filename or "logo.png")[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
        raise HTTPException(status_code=400, detail="Unsupported image format (use PNG, JPG, WEBP, SVG)")
    os.makedirs("uploads/logos", exist_ok=True)
    fname = f"tpl_{tpl.id}_{slot}_{uuid.uuid4().hex[:8]}{ext}"
    fpath = os.path.join("uploads", "logos", fname)
    with open(fpath, "wb") as f:
        f.write(await file.read())
    url = f"/uploads/logos/{fname}"
    cfg = json.loads(tpl.config_json or "{}")
    logos = cfg.get("logos", {})
    logos[slot] = url
    cfg["logos"] = logos
    tpl.config_json = json.dumps(cfg)
    write_audit(db, user, "UPLOAD_TEMPLATE_LOGO", "print_template", tpl.id, new_value=f"{slot}={url}")
    db.commit()
    return {"url": url, "slot": slot, "config_json": tpl.config_json}


@router.get("/audit-logs")
def list_audit_logs(
    role_name: Optional[str] = Query(None),
    user_id: Optional[int] = Query(None),
    location_id: Optional[int] = Query(None),
    action: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(AuditLog).filter(AuditLog.lab_id == user.lab_id)
    if role_name:
        q = q.filter(AuditLog.role_name.ilike(f"%{role_name}%"))
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    if location_id:
        q = q.filter(AuditLog.location_id == location_id)
    if action:
        q = q.filter(AuditLog.action.ilike(f"%{action}%"))
    if from_date:
        q = q.filter(AuditLog.at >= datetime.combine(date.fromisoformat(from_date), datetime.min.time()))
    if to_date:
        q = q.filter(AuditLog.at <= datetime.combine(date.fromisoformat(to_date), datetime.max.time()))
    rows = q.order_by(AuditLog.at.desc()).limit(250).all()
    locs = {l.id: l.name for l in db.query(Location).filter(Location.lab_id == user.lab_id).all()}
    return [
        {
            "id": a.id,
            "user_id": a.user_id,
            "username": a.user.username if a.user else "System",
            "role_name": a.role_name,
            "location_id": a.location_id,
            "location_name": locs.get(a.location_id, "Main / All"),
            "action": a.action,
            "entity": a.entity,
            "entity_id": a.entity_id,
            "old_value": a.old_value,
            "new_value": a.new_value,
            "at": a.at.isoformat(),
        }
        for a in rows
    ]


@router.get("/platform/laboratories")
def list_platform_labs(user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    labs = db.query(Laboratory).order_by(Laboratory.id.asc()).all()
    today_start = datetime.combine(date.today(), datetime.min.time())
    out = []
    for l in labs:
        samples_total = db.query(Sample).filter(Sample.lab_id == l.id).count()
        samples_today = db.query(Sample).filter(Sample.lab_id == l.id, Sample.collected_at >= today_start).count()
        patients_total = db.query(Patient).filter(Patient.lab_id == l.id, Patient.deleted_at.is_(None)).count()
        regs_total = db.query(Registration).filter(Registration.lab_id == l.id).count()
        ccs_total = db.query(Location).filter(Location.lab_id == l.id).count()
        ccs_active = db.query(Location).filter(Location.lab_id == l.id, Location.is_active == True).count()
        users_total = db.query(User).filter(User.lab_id == l.id).count()
        users_active = db.query(User).filter(User.lab_id == l.id, User.is_active == True).count()
        rev = sum(float(p.amount) for p in db.query(Payment).filter(Payment.lab_id == l.id, Payment.deleted_at.is_(None)).all())
        out.append({
            "id": l.id,
            "name": l.name,
            "code": l.code,
            "status": l.status,
            "subscription_plan": l.subscription_plan,
            "subscription_expiry": l.subscription_expiry.isoformat() if l.subscription_expiry else None,
            "phone": l.phone or "",
            "email": l.email or "",
            "address": l.address or "",
            "samples_total": samples_total,
            "samples_today": samples_today,
            "patients_total": patients_total,
            "registrations_total": regs_total,
            "ccs_total": ccs_total,
            "ccs_active": ccs_active,
            "users_total": users_total,
            "users_active": users_active,
            "revenue_total": rev,
        })
    return out


class PlatformLabCreateIn(BaseModel):
    name: str
    code: str
    subscription_plan: str = "enterprise"
    subscription_expiry: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    admin_username: str
    admin_full_name: str
    admin_password: str
    max_collection_centers: str = "10"
    max_employees: str = "25"
    max_patients_monthly: str = "0"
    max_samples_monthly: str = "0"


@router.post("/platform/laboratories")
def create_platform_lab(payload: PlatformLabCreateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    code_up = payload.code.strip().upper()
    if db.query(Laboratory).filter(Laboratory.code == code_up).first():
        raise HTTPException(status_code=400, detail=f"Laboratory code '{code_up}' already exists")
    if db.query(User).filter(User.username == payload.admin_username.strip()).first():
        raise HTTPException(status_code=400, detail=f"Username '{payload.admin_username.strip()}' already exists")

    exp_date = date.fromisoformat(payload.subscription_expiry) if payload.subscription_expiry else None
    lab = Laboratory(
        name=payload.name.strip(),
        code=code_up,
        status="active",
        subscription_plan=payload.subscription_plan,
        subscription_expiry=exp_date,
        phone=payload.phone,
        email=payload.email,
        address=payload.address,
    )
    db.add(lab)
    db.flush()

    main_loc = Location(
        lab_id=lab.id,
        name=f"{lab.name} - Main Lab",
        code="MAIN",
        type="Main Lab",
        payment_type="Cash at Center",
        is_main=True,
        is_active=True,
    )
    db.add(main_loc)
    db.flush()

    # Standard Roles & Permissions for the new client lab
    role_defs = [
        ("super", "Lab Super Admin", True),
        ("reception", "Receptionist", True),
        ("cashier", "Cashier", True),
        ("tech", "Lab Technician", True),
        ("patho", "Pathologist", True),
        ("accountant", "Accountant", True),
        ("stock", "Stock Manager", True),
    ]
    super_role = None
    for rc, rn, is_sys in role_defs:
        r = Role(lab_id=lab.id, code=rc, name=rn, is_system=is_sys)
        db.add(r)
        db.flush()
        if rc == "super":
            super_role = r
            for m in MENU_CATALOG:
                for sm in m["submenus"]:
                    if sm["key"] == "tadmin":
                        continue
                    db.add(RolePermission(role_id=r.id, menu_key=m["menu"], submenu_key=sm["key"], action="view", allowed=True))
            for act in ("add_payment", "edit_payment", "delete_payment", "edit_result", "verify_result", "approve_report", "return_result"):
                db.add(RolePermission(role_id=r.id, menu_key="_actions", submenu_key="_actions", action=act, allowed=True))
        elif rc == "reception":
            for mkey, subs in [("dashboard", ["overview"]), ("patient", ["new", "list", "doctors"]), ("samples", ["tracking", "home", "camps", "labels"]), ("results", ["patient-reports"]), ("accounting", ["invoices"]), ("reports", ["online"])]:
                for sk in subs:
                    db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))
        elif rc == "cashier":
            for mkey, subs in [("dashboard", ["overview"]), ("patient", ["list"]), ("accounting", ["invoices", "payments"]), ("reports", ["online"])]:
                for sk in subs:
                    db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))
            db.add(RolePermission(role_id=r.id, menu_key="_actions", submenu_key="_actions", action="add_payment", allowed=True))
        elif rc == "tech":
            for mkey, subs in [("dashboard", ["overview"]), ("samples", ["tracking", "labels"]), ("results", ["entry", "pending"]), ("stock", ["list", "issue", "expiry"]), ("qc", ["runs", "summary"]), ("msds", ["tests", "parameters"])]:
                for sk in subs:
                    db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))
            for act in ("edit_result", "verify_result"):
                db.add(RolePermission(role_id=r.id, menu_key="_actions", submenu_key="_actions", action=act, allowed=True))
        elif rc == "patho":
            for mkey, subs in [("dashboard", ["overview"]), ("results", ["entry", "verification", "critical", "pending", "patient-reports"]), ("qc", ["runs", "summary"]), ("reports", ["templates", "analytics"]), ("msds", ["tests", "parameters", "interpretations"])]:
                for sk in subs:
                    db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))
            for act in ("edit_result", "verify_result", "approve_report", "return_result"):
                db.add(RolePermission(role_id=r.id, menu_key="_actions", submenu_key="_actions", action=act, allowed=True))

    # Default Workflow Rules & Quotas
    for rk, rlbl, en in [
        ("block_release_if_balance", "Block report release if invoice balance > 0", False),
        ("require_refund_before_delete", "Require paid invoice refund before patient deletion", True),
        ("auto_complete_sample_on_result", "Auto-complete sample status when results are saved", True),
        ("require_verification_before_approve", "Require technical verification before Pathologist approval", True),
    ]:
        db.add(WorkflowRule(lab_id=lab.id, rule_key=rk, label=rlbl, enabled=en))

    for kind, pref in [("MR", f"{code_up}-MR-"), ("LAB", f"{code_up}-LAB-"), ("INV", f"{code_up}-INV-"), ("RPT", f"{code_up}-RPT-")]:
        db.add(NumberingSetting(lab_id=lab.id, kind=kind, prefix=pref, frequency="Daily", next_value=1001))

    for sk, sv in [
        ("max_collection_centers", payload.max_collection_centers),
        ("max_employees", payload.max_employees),
        ("max_patients_monthly", payload.max_patients_monthly),
        ("max_samples_monthly", payload.max_samples_monthly),
        ("max_discount_pct", "50"),
        ("allow_bulk_import", "true"),
        ("doctor_show_profit", "true"),
        ("doctor_show_payments", "true"),
        ("doctor_show_samples", "true"),
        ("payment_due_notify_enabled", "true"),
        ("payment_due_notify_days", "7"),
        ("payment_due_amount", ""),
        ("payment_due_message", ""),
        ("phc_reg_number", ""),
    ]:
        db.add(LabSetting(lab_id=lab.id, setting_key=sk, setting_value=sv, is_locked=True))

    admin_user = User(
        lab_id=lab.id,
        username=payload.admin_username.strip(),
        password_hash=hash_password(payload.admin_password),
        full_name=payload.admin_full_name.strip(),
        role_id=super_role.id,
        location_id=None,
        is_active=True,
    )
    db.add(admin_user)
    write_audit(db, user, "CREATE_LABORATORY", "laboratory", code_up, new_value=f"admin={admin_user.username}")
    db.commit()
    db.refresh(lab)
    return {"id": lab.id, "code": lab.code, "admin_username": admin_user.username}


class PlatformLabUpdateIn(BaseModel):
    name: Optional[str] = None
    status: Optional[str] = None
    subscription_plan: Optional[str] = None
    subscription_expiry: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None


@router.patch("/platform/laboratories/{lab_id}")
def update_platform_lab(lab_id: int, payload: PlatformLabUpdateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    lab = db.query(Laboratory).filter(Laboratory.id == lab_id).first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    if payload.name is not None:
        lab.name = payload.name.strip()
    if payload.status is not None:
        lab.status = payload.status
    if payload.subscription_plan is not None:
        lab.subscription_plan = payload.subscription_plan
    if payload.subscription_expiry is not None:
        lab.subscription_expiry = date.fromisoformat(payload.subscription_expiry) if payload.subscription_expiry else None
    if payload.phone is not None:
        lab.phone = payload.phone
    if payload.email is not None:
        lab.email = payload.email
    if payload.address is not None:
        lab.address = payload.address
    write_audit(db, user, "UPDATE_LABORATORY", "laboratory", lab.code, new_value=f"status={lab.status}, plan={lab.subscription_plan}")
    db.commit()
    return {"updated": True, "id": lab.id, "status": lab.status}


@router.get("/platform/laboratories/{lab_id}/controls")
def get_platform_lab_controls(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    rules = db.query(WorkflowRule).filter(WorkflowRule.lab_id == lab_id).all()
    settings_rows = db.query(LabSetting).filter(LabSetting.lab_id == lab_id).all()
    existing_keys = {s.setting_key for s in settings_rows}
    defaults = [
        ("max_collection_centers", "10"),
        ("max_employees", "25"),
        ("max_patients_monthly", "0"),
        ("max_samples_monthly", "0"),
        ("payment_due_notify_enabled", "true"),
        ("payment_due_notify_days", "7"),
        ("payment_due_amount", ""),
        ("payment_due_message", ""),
        ("doctor_show_profit", "true"),
        ("doctor_show_payments", "true"),
        ("doctor_show_samples", "true"),
        ("phc_reg_number", ""),
    ]
    added = False
    for dk, dv in defaults:
        if dk not in existing_keys:
            ns = LabSetting(lab_id=lab_id, setting_key=dk, setting_value=dv, is_locked=True)
            db.add(ns)
            settings_rows.append(ns)
            added = True
    if added:
        db.commit()
    numbering = db.query(NumberingSetting).filter(NumberingSetting.lab_id == lab_id).all()
    reg_fields = db.query(RegistrationFieldSetting).filter(RegistrationFieldSetting.lab_id == lab_id).order_by(RegistrationFieldSetting.sort_order.asc()).all()
    return {
        "rules": [
            {
                "id": r.id,
                "rule_key": r.rule_key,
                "label": r.label,
                "enabled": r.enabled,
                "is_locked_by_master": bool(r.is_locked_by_master),
                "scope_type": r.scope_type or "lab",
                "role_id": r.role_id,
                "location_id": r.location_id,
            }
            for r in rules
        ],
        "settings": [{"id": s.id, "setting_key": s.setting_key, "setting_value": s.setting_value, "is_locked": s.is_locked} for s in settings_rows],
        "numbering": [{"id": n.id, "kind": n.kind, "prefix": n.prefix, "frequency": n.frequency, "next_value": n.next_value, "is_locked_by_master": bool(n.is_locked_by_master)} for n in numbering],
        "reg_fields": [{"id": f.id, "field_key": f.field_key, "label": f.label, "visibility": f.visibility, "is_locked_by_master": bool(f.is_locked_by_master)} for f in reg_fields],
    }


class PlatformControlsUpdateIn(BaseModel):
    rules: Optional[List[dict]] = None
    settings: Optional[List[dict]] = None
    numbering: Optional[List[dict]] = None
    reg_fields: Optional[List[dict]] = None


@router.put("/platform/laboratories/{lab_id}/controls")
def update_platform_lab_controls(lab_id: int, payload: PlatformControlsUpdateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    if payload.rules:
        for item in payload.rules:
            r = db.query(WorkflowRule).filter(WorkflowRule.id == item.get("id"), WorkflowRule.lab_id == lab_id).first()
            if r:
                r.enabled = bool(item.get("enabled"))
                if "is_locked_by_master" in item:
                    r.is_locked_by_master = bool(item.get("is_locked_by_master"))
    if payload.settings:
        for item in payload.settings:
            sk = item.get("setting_key")
            if not sk:
                continue
            s = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == sk).first()
            if not s:
                s = LabSetting(lab_id=lab_id, setting_key=sk, setting_value=str(item.get("setting_value", "")), is_locked=bool(item.get("is_locked", True)))
                db.add(s)
            else:
                s.setting_value = str(item.get("setting_value", ""))
                s.is_locked = bool(item.get("is_locked", True))
    if payload.numbering:
        for item in payload.numbering:
            n = db.query(NumberingSetting).filter(NumberingSetting.id == item.get("id"), NumberingSetting.lab_id == lab_id).first()
            if n:
                if "prefix" in item:
                    n.prefix = str(item["prefix"]).strip()
                if "frequency" in item:
                    n.frequency = str(item["frequency"])
                if "next_value" in item:
                    n.next_value = int(item["next_value"])
                if "is_locked_by_master" in item:
                    n.is_locked_by_master = bool(item["is_locked_by_master"])
    if payload.reg_fields:
        for item in payload.reg_fields:
            f = db.query(RegistrationFieldSetting).filter(RegistrationFieldSetting.id == item.get("id"), RegistrationFieldSetting.lab_id == lab_id).first()
            if f:
                if "visibility" in item:
                    f.visibility = str(item["visibility"])
                if "is_locked_by_master" in item:
                    f.is_locked_by_master = bool(item["is_locked_by_master"])
    write_audit(db, user, "UPDATE_LAB_CONTROLS", "laboratory", lab_id)
    db.commit()
    return {"updated": True}


@router.get("/platform/laboratories/{lab_id}/users")
def list_platform_lab_users(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.lab_id == lab_id).all()
    locs = db.query(Location).filter(Location.lab_id == lab_id).all()
    return {
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "full_name": u.full_name,
                "role_id": u.role_id,
                "role_name": u.role.name if u.role else "",
                "role_code": u.role.code if u.role else "",
                "location_id": u.location_id,
                "location_name": u.location.name if u.location else "All Collection Centers",
                "is_active": u.is_active,
                "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            }
            for u in users
        ],
        "locations": [{"id": l.id, "name": l.name, "code": l.code} for l in locs],
    }


@router.post("/platform/laboratories/{lab_id}/users")
def create_platform_lab_user(lab_id: int, payload: UserCreate, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    if db.query(User).filter(User.username == payload.username.strip()).first():
        raise HTTPException(status_code=400, detail="Username already exists")
    new_u = User(
        lab_id=lab_id,
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        role_id=payload.role_id,
        location_id=payload.location_id,
        is_active=True,
    )
    db.add(new_u)
    write_audit(db, user, "PLATFORM_CREATE_USER", "user", new_u.username)
    db.commit()
    db.refresh(new_u)
    return {"id": new_u.id, "username": new_u.username}


@router.post("/platform/users/{target_user_id}/toggle-active")
def platform_toggle_user(target_user_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    if u.id == user.id:
        raise HTTPException(status_code=400, detail="Cannot deactivate your own active session")
    u.is_active = not u.is_active
    write_audit(db, user, "PLATFORM_TOGGLE_USER", "user", u.username, new_value=str(u.is_active))
    db.commit()
    return {"id": u.id, "is_active": u.is_active}


class PlatformUserUpdateIn(BaseModel):
    full_name: Optional[str] = None
    role_id: Optional[int] = None
    location_id: Optional[int] = None
    is_active: Optional[bool] = None


@router.patch("/platform/users/{target_user_id}")
def platform_update_user(target_user_id: int, payload: PlatformUserUpdateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    if payload.full_name is not None:
        u.full_name = payload.full_name.strip()
    if payload.role_id is not None:
        u.role_id = payload.role_id
    if payload.location_id is not None:
        u.location_id = payload.location_id if payload.location_id > 0 else None
    if payload.is_active is not None:
        if u.id == user.id and not payload.is_active:
            raise HTTPException(status_code=400, detail="Cannot deactivate your own active session")
        u.is_active = payload.is_active
    write_audit(db, user, "PLATFORM_UPDATE_USER", "user", u.username, new_value=f"role={u.role_id}, loc={u.location_id}, active={u.is_active}")
    db.commit()
    return {"updated": True, "id": u.id}


@router.post("/platform/users/{target_user_id}/reset-password")
def platform_reset_password(target_user_id: int, payload: ResetPasswordIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    u.password_hash = hash_password(payload.new_password)
    write_audit(db, user, "PLATFORM_RESET_PASSWORD", "user", u.username)
    db.commit()
    return {"reset": True}


@router.get("/platform/laboratories/{lab_id}/roles")
def list_platform_lab_roles(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    roles = db.query(Role).filter(Role.lab_id == lab_id).all()
    super_cust = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == "super_role_customized").first()
    super_acts_row = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == "super_actions_json").first()
    out = []
    for r in roles:
        perms = db.query(RolePermission).filter(RolePermission.role_id == r.id, RolePermission.allowed == True).all()
        menu_map: dict = {}
        actions: dict = {}
        for p in perms:
            if p.menu_key == "_actions":
                actions[p.action] = True
            else:
                menu_map.setdefault(p.menu_key, []).append(p.submenu_key)
        if r.code == "super" and not (super_cust and super_cust.setting_value == "true"):
            for m in MENU_CATALOG:
                menu_map[m["menu"]] = [s["key"] for s in m["submenus"] if not (m["menu"] == "admin" and s["key"] == "tadmin")]
            actions = {k: True for k in ("add_payment", "edit_payment", "delete_payment", "edit_result", "verify_result", "approve_report", "return_result", "export_excel", "print_report", "change_cc")}
        elif r.code == "super" and super_acts_row and super_acts_row.setting_value:
            try:
                actions.update(json.loads(super_acts_row.setting_value))
            except Exception:
                pass
        out.append({"id": r.id, "name": r.name, "code": r.code, "permissions": menu_map, "actions": actions})
    return {"roles": out, "catalog": MENU_CATALOG}


@router.put("/platform/laboratories/{lab_id}/roles/{role_id}/permissions")
def update_platform_lab_role_perms(lab_id: int, role_id: int, payload: RolePermissionsUpdate, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    role = db.query(Role).filter(Role.id == role_id, Role.lab_id == lab_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    db.query(RolePermission).filter(RolePermission.role_id == role.id).delete()
    for menu_key, subs in payload.permissions.items():
        for sub_key in subs:
            db.add(RolePermission(role_id=role.id, menu_key=menu_key, submenu_key=sub_key, action="view", allowed=True))
    for act_key, allowed in payload.actions.items():
        if allowed:
            db.add(RolePermission(role_id=role.id, menu_key="_actions", submenu_key="_actions", action=act_key, allowed=True))
    if role.code == "super":
        for sk, sv in [("super_role_customized", "true"), ("super_actions_json", json.dumps(payload.actions or {}))]:
            srow = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == sk).first()
            if not srow:
                db.add(LabSetting(lab_id=lab_id, setting_key=sk, setting_value=sv, is_locked=True))
            else:
                srow.setting_value = sv
                srow.is_locked = True
    write_audit(db, user, "PLATFORM_UPDATE_ROLE_PERMS", "role", f"lab={lab_id}:{role.name}")
    db.commit()
    return {"updated": True}


@router.get("/platform/audit-logs")
def list_platform_audit_logs(
    lab_id: Optional[int] = Query(None),
    user_id: Optional[int] = Query(None),
    user: User = Depends(require_tadmin),
    db: Session = Depends(get_db),
):
    q = db.query(AuditLog)
    if lab_id:
        q = q.filter(AuditLog.lab_id == lab_id)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    rows = q.order_by(AuditLog.at.desc()).limit(250).all()
    return [
        {
            "id": a.id,
            "lab_id": a.lab_id,
            "username": a.user.username if a.user else "System",
            "role_name": a.role_name,
            "action": a.action,
            "entity": a.entity,
            "entity_id": a.entity_id,
            "new_value": a.new_value or a.old_value or "",
            "at": a.at.isoformat(),
        }
        for a in rows
    ]


@router.get("/platform/overview")
def platform_overview(user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    today_start = datetime.combine(date.today(), datetime.min.time())
    soon_cutoff = date.today() + timedelta(days=30)
    labs = db.query(Laboratory).all()
    total_patients_today = db.query(Patient).filter(Patient.deleted_at.is_(None), Patient.created_at >= today_start).count()
    total_samples_today = db.query(Sample).filter(Sample.collected_at >= today_start).count()
    pending_critical = db.query(CriticalResult).filter(CriticalResult.notified_at.is_(None)).count()
    offline_agents = db.query(HardwareAgent).filter(HardwareAgent.status != "Online").count()
    online_agents = db.query(HardwareAgent).filter(HardwareAgent.status == "Online").count()
    expiring_labs = [
        {"id": l.id, "code": l.code, "name": l.name, "expiry": l.subscription_expiry.isoformat()}
        for l in labs
        if l.subscription_expiry and l.subscription_expiry <= soon_cutoff
    ]
    total_rev = sum(float(p.amount) for p in db.query(Payment).filter(Payment.deleted_at.is_(None)).all())
    return {
        "total_labs": len(labs),
        "active_labs": sum(1 for l in labs if l.status == "active"),
        "total_patients_today": total_patients_today,
        "total_samples_today": total_samples_today,
        "combined_revenue": total_rev,
        "pending_critical_alerts": pending_critical,
        "offline_agents": offline_agents,
        "online_agents": online_agents,
        "expiring_labs": expiring_labs,
    }


@router.get("/platform/laboratories/{lab_id}/modules")
def get_platform_lab_modules(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    row = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == "disabled_modules").first()
    disabled: List[str] = []
    if row and row.setting_value:
        try:
            disabled = json.loads(row.setting_value)
        except Exception:
            disabled = [x.strip() for x in row.setting_value.split(",") if x.strip()]
    return {
        "disabled_modules": disabled,
        "modules": [{"menu": m["menu"], "label": m["label"], "enabled": m["menu"] not in disabled} for m in MENU_CATALOG],
    }


class PlatformModulesUpdateIn(BaseModel):
    disabled_modules: List[str]


@router.put("/platform/laboratories/{lab_id}/modules")
def update_platform_lab_modules(lab_id: int, payload: PlatformModulesUpdateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    row = db.query(LabSetting).filter(LabSetting.lab_id == lab_id, LabSetting.setting_key == "disabled_modules").first()
    val = json.dumps(payload.disabled_modules)
    if not row:
        row = LabSetting(lab_id=lab_id, setting_key="disabled_modules", setting_value=val, is_locked=True)
        db.add(row)
    else:
        row.setting_value = val
        row.is_locked = True
    write_audit(db, user, "UPDATE_LAB_MODULES", "laboratory", str(lab_id), new_value=val)
    db.commit()
    return {"updated": True, "disabled_modules": payload.disabled_modules}


@router.get("/platform/msds-master")
def get_platform_msds_master(user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    # Use Lab 1 (main starter catalog) as the Global MSDS Master
    tests = db.query(Test).filter(Test.lab_id == 1).order_by(Test.id.asc()).all()
    cats = {c.id: c.name for c in db.query(TestCategory).filter(TestCategory.lab_id == 1).all()}
    return [
        {
            "id": t.id,
            "code": t.code,
            "name": t.name,
            "category": cats.get(t.category_id, "General"),
            "price": float(t.base_rate),
            "tat_hours": t.tat_hours,
            "is_active": t.is_active,
        }
        for t in tests
    ]


@router.post("/platform/laboratories/{lab_id}/clone-msds")
def clone_msds_to_lab(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    if lab_id == 1:
        return {"cloned_tests": 0, "message": "Lab 1 is already the Master MSDS source"}
    src_cats = {c.id: c for c in db.query(TestCategory).filter(TestCategory.lab_id == 1).all()}
    dst_cats = {c.name: c for c in db.query(TestCategory).filter(TestCategory.lab_id == lab_id).all()}
    cat_map = {}
    for cid, sc in src_cats.items():
        if sc.name not in dst_cats:
            nc = TestCategory(lab_id=lab_id, name=sc.name, department=sc.department or sc.name)
            db.add(nc)
            db.flush()
            dst_cats[sc.name] = nc
        cat_map[cid] = dst_cats[sc.name].id

    existing_codes = {t.code for t in db.query(Test).filter(Test.lab_id == lab_id).all()}
    src_tests = db.query(Test).filter(Test.lab_id == 1).all()
    cloned = 0
    for st in src_tests:
        if st.code in existing_codes:
            continue
        nt = Test(
            lab_id=lab_id,
            category_id=cat_map.get(st.category_id),
            code=st.code,
            name=st.name,
            base_rate=st.base_rate,
            sample_type=st.sample_type,
            container=st.container,
            method=st.method,
            tat_hours=st.tat_hours,
            is_active=st.is_active,
        )
        db.add(nt)
        db.flush()
        cloned += 1
        for tp in db.query(TestParameter).filter(TestParameter.test_id == st.id).all():
            sp = db.query(Parameter).filter(Parameter.id == tp.parameter_id).first()
            if not sp:
                continue
            np = Parameter(
                lab_id=lab_id,
                name=sp.name,
                code=sp.code,
                unit=sp.unit,
                result_type=sp.result_type,
                method=sp.method,
                group_header=sp.group_header,
                default_note=sp.default_note,
                default_interpretation=sp.default_interpretation,
            )
            db.add(np)
            db.flush()
            db.add(TestParameter(test_id=nt.id, parameter_id=np.id, sort_order=tp.sort_order))
            for rr in db.query(ReferenceRange).filter(ReferenceRange.parameter_id == sp.id).all():
                db.add(ReferenceRange(
                    lab_id=lab_id,
                    parameter_id=np.id,
                    sex=rr.sex,
                    age_from=rr.age_from,
                    age_to=rr.age_to,
                    pregnancy=rr.pregnancy,
                    normal_low=rr.normal_low,
                    normal_high=rr.normal_high,
                    critical_low=rr.critical_low,
                    critical_high=rr.critical_high,
                    range_text=rr.range_text,
                ))
    write_audit(db, user, "CLONE_MSDS_MASTER", "laboratory", str(lab_id), new_value=f"cloned={cloned}")
    db.commit()
    return {"cloned_tests": cloned}


@router.post("/platform/sync-master-catalog")
def sync_master_catalog_endpoint(lab_id: int = Query(1), user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    from app.db.master_catalog import sync_master_test_ranges
    stats = sync_master_test_ranges(db, lab_id)
    write_audit(db, user, "SYNC_MASTER_TEST_CATALOG", "laboratory", str(lab_id), new_value=json.dumps(stats))
    db.commit()
    return stats


@router.get("/platform/agents")
def list_platform_agents(lab_id: Optional[int] = Query(None), user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    q = db.query(HardwareAgent)
    if lab_id:
        q = q.filter(HardwareAgent.lab_id == lab_id)
    labs = {l.id: l for l in db.query(Laboratory).all()}
    return [
        {
            "id": a.id,
            "lab_id": a.lab_id,
            "lab_code": labs[a.lab_id].code if a.lab_id in labs else "",
            "lab_name": labs[a.lab_id].name if a.lab_id in labs else "",
            "name": a.name,
            "os_type": a.os_type,
            "hostname": a.hostname or "—",
            "pairing_token": a.pairing_token,
            "printer_status": a.printer_status,
            "hl7_port_status": a.hl7_port_status,
            "status": a.status,
            "last_heartbeat_at": a.last_heartbeat_at.isoformat() if a.last_heartbeat_at else None,
        }
        for a in q.order_by(HardwareAgent.id.desc()).all()
    ]


class AgentCreateIn(BaseModel):
    lab_id: int
    name: str
    os_type: str = "Windows"


@router.post("/platform/agents")
def create_platform_agent(payload: AgentCreateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    token = f"AGT-{uuid.uuid4().hex[:16].upper()}"
    a = HardwareAgent(
        lab_id=payload.lab_id,
        name=payload.name.strip(),
        os_type=payload.os_type,
        pairing_token=token,
        status="Offline",
    )
    db.add(a)
    write_audit(db, user, "CREATE_HARDWARE_AGENT", "hardware_agent", a.name, new_value=f"lab={payload.lab_id}, os={payload.os_type}")
    db.commit()
    db.refresh(a)
    return {"id": a.id, "pairing_token": a.pairing_token}


class AgentHeartbeatIn(BaseModel):
    pairing_token: str
    os_type: Optional[str] = None
    hostname: Optional[str] = None
    printer_status: Optional[str] = None
    hl7_port_status: Optional[str] = None


@router.post("/platform/agents/heartbeat")
def agent_heartbeat(payload: AgentHeartbeatIn, db: Session = Depends(get_db)):
    a = db.query(HardwareAgent).filter(HardwareAgent.pairing_token == payload.pairing_token).first()
    if not a:
        raise HTTPException(status_code=404, detail="Invalid agent pairing token")
    if payload.os_type:
        a.os_type = payload.os_type
    if payload.hostname:
        a.hostname = payload.hostname
    if payload.printer_status:
        a.printer_status = payload.printer_status
    if payload.hl7_port_status:
        a.hl7_port_status = payload.hl7_port_status
    a.status = "Online"
    a.last_heartbeat_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return {"ok": True, "lab_id": a.lab_id, "agent_id": a.id}


@router.delete("/platform/agents/{agent_id}")
def delete_platform_agent(agent_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    a = db.query(HardwareAgent).filter(HardwareAgent.id == agent_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Agent not found")
    db.delete(a)
    db.commit()
    return {"deleted": True}


@router.post("/platform/laboratories/{lab_id}/impersonate")
def impersonate_lab(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    lab = db.query(Laboratory).filter(Laboratory.id == lab_id).first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    super_role = db.query(Role).filter(Role.lab_id == lab_id, Role.code == "super").first()
    target_user = None
    if super_role:
        target_user = db.query(User).filter(User.lab_id == lab_id, User.role_id == super_role.id, User.is_active == True).first()
    if not target_user:
        target_user = db.query(User).filter(User.lab_id == lab_id, User.is_active == True).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="No active user found in target laboratory")
    token = create_access_token({"sub": str(target_user.id), "impersonated_by": user.username})
    write_audit(db, user, "IMPERSONATE_LAB", "laboratory", lab.code, new_value=f"as={target_user.username}")
    db.commit()
    return {"access_token": token, "lab_code": lab.code, "lab_name": lab.name, "as_username": target_user.username}


@router.get("/platform/laboratories/{lab_id}/snapshot")
def export_lab_snapshot(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    lab = db.query(Laboratory).filter(Laboratory.id == lab_id).first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    patients = db.query(Patient).filter(Patient.lab_id == lab_id, Patient.deleted_at.is_(None)).count()
    regs = db.query(Registration).filter(Registration.lab_id == lab_id).count()
    tests = db.query(Test).filter(Test.lab_id == lab_id).count()
    users = [{"username": u.username, "full_name": u.full_name, "active": u.is_active} for u in db.query(User).filter(User.lab_id == lab_id).all()]
    write_audit(db, user, "EXPORT_LAB_SNAPSHOT", "laboratory", lab.code)
    db.commit()
    return {
        "exported_at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        "laboratory": {"id": lab.id, "code": lab.code, "name": lab.name, "status": lab.status, "plan": lab.subscription_plan},
        "counts": {"patients": patients, "registrations": regs, "tests": tests},
        "users": users,
    }


@router.post("/platform/laboratories/{lab_id}/workflow-rules")
def create_platform_lab_workflow_rule(lab_id: int, payload: WorkflowRuleCreate, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    key = payload.rule_key.strip().lower().replace(" ", "_")
    if db.query(WorkflowRule).filter(WorkflowRule.lab_id == lab_id, WorkflowRule.rule_key == key).first():
        raise HTTPException(status_code=400, detail="Rule key already exists in this lab")
    r = WorkflowRule(
        lab_id=lab_id,
        rule_key=key,
        label=payload.label.strip(),
        enabled=payload.enabled,
        is_locked_by_master=True,
        scope_type=payload.scope_type or "lab",
        role_id=payload.role_id,
        location_id=payload.location_id,
    )
    db.add(r)
    write_audit(db, user, "PLATFORM_CREATE_WORKFLOW_RULE", "workflow_rule", key, new_value=f"lab={lab_id}, scope={r.scope_type}")
    db.commit()
    db.refresh(r)
    return {"id": r.id, "rule_key": r.rule_key, "label": r.label, "enabled": r.enabled, "scope_type": r.scope_type, "role_id": r.role_id, "location_id": r.location_id}


@router.get("/platform/client-payments")
def list_client_lab_payments(lab_id: Optional[int] = Query(None), user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    q = db.query(ClientLabPayment)
    if lab_id:
        q = q.filter(ClientLabPayment.lab_id == lab_id)
    labs = {l.id: l for l in db.query(Laboratory).all()}
    return [
        {
            "id": p.id,
            "lab_id": p.lab_id,
            "lab_code": labs[p.lab_id].code if p.lab_id in labs else "",
            "lab_name": labs[p.lab_id].name if p.lab_id in labs else "",
            "amount": float(p.amount),
            "payment_method": p.payment_method,
            "reference_no": p.reference_no or "",
            "period_months": p.period_months,
            "notes": p.notes or "",
            "paid_at": p.paid_at.isoformat(),
        }
        for p in q.order_by(ClientLabPayment.paid_at.desc()).all()
    ]


class ClientPaymentCreateIn(BaseModel):
    lab_id: int
    amount: float
    payment_method: str = "Bank Transfer"
    reference_no: Optional[str] = None
    period_months: int = 1
    notes: Optional[str] = None
    extend_subscription: bool = True


@router.post("/platform/client-payments")
def create_client_lab_payment(payload: ClientPaymentCreateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    lab = db.query(Laboratory).filter(Laboratory.id == payload.lab_id).first()
    if not lab:
        raise HTTPException(status_code=404, detail="Laboratory not found")
    p = ClientLabPayment(
        lab_id=lab.id,
        amount=payload.amount,
        payment_method=payload.payment_method,
        reference_no=payload.reference_no,
        period_months=max(1, payload.period_months),
        notes=payload.notes,
        recorded_by=user.id,
    )
    db.add(p)
    if payload.extend_subscription:
        base_dt = lab.subscription_expiry if (lab.subscription_expiry and lab.subscription_expiry > date.today()) else date.today()
        lab.subscription_expiry = base_dt + timedelta(days=30 * max(1, payload.period_months))
        lab.status = "active"
    write_audit(db, user, "RECORD_CLIENT_PAYMENT", "laboratory", lab.code, new_value=f"Rs {payload.amount} ({payload.period_months}m)")
    db.commit()
    db.refresh(p)
    return {"id": p.id, "lab_id": lab.id, "new_expiry": lab.subscription_expiry.isoformat() if lab.subscription_expiry else None}


@router.delete("/platform/client-payments/{payment_id}")
def delete_client_lab_payment(payment_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    p = db.query(ClientLabPayment).filter(ClientLabPayment.id == payment_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Client payment not found")
    db.delete(p)
    write_audit(db, user, "DELETE_CLIENT_PAYMENT", "client_lab_payment", str(payment_id))
    db.commit()
    return {"deleted": True}


@router.post("/platform/laboratories/{lab_id}/roles")
def platform_create_role(lab_id: int, payload: RoleCreateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Role name is required")
    code = (payload.code or name).strip().lower().replace(" ", "_")
    if db.query(Role).filter(Role.lab_id == lab_id, Role.code == code).first():
        raise HTTPException(status_code=400, detail=f"Role code '{code}' already exists in lab")
    r = Role(lab_id=lab_id, name=name, code=code, is_system=False)
    db.add(r)
    db.flush()
    db.add(RolePermission(role_id=r.id, menu_key="dashboard", submenu_key="overview", action="view", allowed=True))
    write_audit(db, user, "PLATFORM_CREATE_ROLE", "role", f"lab={lab_id}:{name}")
    db.commit()
    db.refresh(r)
    return {"id": r.id, "name": r.name, "code": r.code, "is_system": r.is_system, "permissions": {"dashboard": ["overview"]}, "actions": {}}


@router.put("/platform/laboratories/{lab_id}/roles/{role_id}")
def platform_rename_role(lab_id: int, role_id: int, payload: RoleCreateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    r = db.query(Role).filter(Role.id == role_id, Role.lab_id == lab_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Role not found")
    r.name = payload.name.strip()
    if payload.code and not r.is_system:
        r.code = payload.code.strip().lower().replace(" ", "_")
    write_audit(db, user, "PLATFORM_UPDATE_ROLE", "role", f"lab={lab_id}:{r.name}")
    db.commit()
    return {"updated": True, "id": r.id, "name": r.name, "code": r.code}


@router.delete("/platform/laboratories/{lab_id}/roles/{role_id}")
def platform_delete_role(lab_id: int, role_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    r = db.query(Role).filter(Role.id == role_id, Role.lab_id == lab_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Role not found")
    if r.is_system:
        raise HTTPException(status_code=400, detail="System roles cannot be deleted")
    if db.query(User).filter(User.role_id == r.id).count() > 0:
        raise HTTPException(status_code=400, detail="Reassign employees before deleting this role")
    db.query(RolePermission).filter(RolePermission.role_id == r.id).delete()
    db.delete(r)
    write_audit(db, user, "PLATFORM_DELETE_ROLE", "role", f"lab={lab_id}:{r.name}")
    db.commit()
    return {"deleted": True}


@router.get("/platform/users/{target_user_id}/permissions")
def platform_get_user_custom_perms(target_user_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    from app.core.permissions import get_user_permissions
    custom = {"allow": {}, "deny": {}}
    if u.custom_permissions_json:
        try:
            custom = json.loads(u.custom_permissions_json)
        except Exception:
            pass
    return {"user_id": u.id, "username": u.username, "full_name": u.full_name, "custom": custom, "effective": get_user_permissions(db, u), "catalog": MENU_CATALOG}


@router.put("/platform/users/{target_user_id}/permissions")
def platform_update_user_custom_perms(target_user_id: int, payload: UserPermsOverrideIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == target_user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    u.custom_permissions_json = json.dumps({"allow": payload.allow, "deny": payload.deny})
    write_audit(db, user, "PLATFORM_UPDATE_USER_MENUS", "user", u.username, new_value=u.custom_permissions_json)
    db.commit()
    return {"updated": True}


class CCNumberingUpsertIn(BaseModel):
    location_id: int
    kind: str  # MR | LAB | INV | RPT
    prefix: str
    frequency: str = "Daily"
    next_value: int = 1001
    is_locked_by_master: bool = False


def _get_cc_numbering(db: Session, lab_id: int):
    locs = {l.id: l for l in db.query(Location).filter(Location.lab_id == lab_id).all()}
    rows = db.query(CCNumberingSetting).filter(CCNumberingSetting.lab_id == lab_id).all()
    return [
        {
            "id": r.id,
            "location_id": r.location_id,
            "location_name": locs[r.location_id].name if r.location_id in locs else "",
            "location_code": locs[r.location_id].code if r.location_id in locs else "",
            "kind": r.kind,
            "prefix": r.prefix,
            "frequency": r.frequency,
            "next_value": r.next_value,
            "is_locked_by_master": bool(r.is_locked_by_master),
        }
        for r in rows
    ]


@router.get("/cc-numbering")
def list_cc_numbering(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _get_cc_numbering(db, user.lab_id)


@router.post("/cc-numbering")
def upsert_cc_numbering(payload: CCNumberingUpsertIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.query(CCNumberingSetting).filter(
        CCNumberingSetting.lab_id == user.lab_id,
        CCNumberingSetting.location_id == payload.location_id,
        CCNumberingSetting.kind == payload.kind.upper(),
    ).first()
    if row and row.is_locked_by_master and user.role.code != "tadmin":
        raise HTTPException(status_code=403, detail="CC numbering locked by Master Administrator")
    if not row:
        row = CCNumberingSetting(
            lab_id=user.lab_id,
            location_id=payload.location_id,
            kind=payload.kind.upper(),
            prefix=payload.prefix.strip(),
            frequency=payload.frequency,
            next_value=payload.next_value,
        )
        db.add(row)
    else:
        row.prefix = payload.prefix.strip()
        row.frequency = payload.frequency
        row.next_value = payload.next_value
    db.commit()
    db.refresh(row)
    return {"id": row.id, "prefix": row.prefix, "next_value": row.next_value}


@router.get("/platform/laboratories/{lab_id}/cc-numbering")
def platform_list_cc_numbering(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    return _get_cc_numbering(db, lab_id)


@router.post("/platform/laboratories/{lab_id}/cc-numbering")
def platform_upsert_cc_numbering(lab_id: int, payload: CCNumberingUpsertIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    row = db.query(CCNumberingSetting).filter(
        CCNumberingSetting.lab_id == lab_id,
        CCNumberingSetting.location_id == payload.location_id,
        CCNumberingSetting.kind == payload.kind.upper(),
    ).first()
    if not row:
        row = CCNumberingSetting(
            lab_id=lab_id,
            location_id=payload.location_id,
            kind=payload.kind.upper(),
            prefix=payload.prefix.strip(),
            frequency=payload.frequency,
            next_value=payload.next_value,
            is_locked_by_master=payload.is_locked_by_master,
        )
        db.add(row)
    else:
        row.prefix = payload.prefix.strip()
        row.frequency = payload.frequency
        row.next_value = payload.next_value
        row.is_locked_by_master = payload.is_locked_by_master
    write_audit(db, user, "PLATFORM_CC_NUMBERING", "cc_numbering", f"lab={lab_id}:loc={payload.location_id}:{payload.kind}")
    db.commit()
    db.refresh(row)
    return {"id": row.id, "prefix": row.prefix, "next_value": row.next_value}


DEFAULT_PHC_STANDARDS = [
    ("PHC-01", "Licensing & Governance", "Valid Punjab Healthcare Commission (PHC) Registration / License Displayed"),
    ("PHC-02", "Quality Control", "Daily Internal Quality Control (IQC) with Westgard Multi-Rule Evaluation (1-2s, 1-3s, 2-2s, R-4s, 4-1s, 10-x)"),
    ("PHC-03", "External QA", "Participation in EQAS / Proficiency Testing (PT) with Corrective Action Logs"),
    ("PHC-04", "Equipment & Calibration", "Preventive Maintenance & Traceable Calibration Certificates for Analyzers & Centrifuges"),
    ("PHC-05", "Biohazard & Safety", "Color-Coded Biohazard Waste Segregation (Red/Yellow/Sharps) & Spill Kit Available"),
    ("PHC-06", "Reporting & Critical Values", "Critical Value Immediate Notification Log & Pathologist E-Sign / PMDC Reg Verification"),
    ("PHC-07", "Temperature Monitoring", "Twice-Daily Refrigerator (2-8°C) & Freezer (-20°C) Temperature Charts"),
    ("PHC-08", "Personnel & SOPs", "Documented Test SOPs, Sample Rejection Policy & Verified Qualified Technologist Roster"),
]


def _ensure_phc_items(db: Session, lab_id: int):
    existing = db.query(PHCComplianceItem).filter(PHCComplianceItem.lab_id == lab_id).all()
    existing_codes = {x.standard_code for x in existing}
    added = False
    for code, cat, title in DEFAULT_PHC_STANDARDS:
        if code not in existing_codes:
            db.add(PHCComplianceItem(lab_id=lab_id, standard_code=code, category=cat, title=title, status="Pending"))
            added = True
    if added:
        db.commit()
    return [
        {
            "id": x.id,
            "standard_code": x.standard_code,
            "category": x.category,
            "title": x.title,
            "status": x.status,
            "due_date": x.due_date.isoformat() if x.due_date else None,
            "evidence_note": x.evidence_note or "",
            "updated_at": x.updated_at.isoformat(),
        }
        for x in db.query(PHCComplianceItem).filter(PHCComplianceItem.lab_id == lab_id).order_by(PHCComplianceItem.standard_code.asc()).all()
    ]


class PHCUpdateIn(BaseModel):
    status: str
    due_date: Optional[str] = None
    evidence_note: Optional[str] = None


@router.get("/phc-compliance")
def get_phc_compliance(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _ensure_phc_items(db, user.lab_id)


@router.put("/phc-compliance/{item_id}")
def update_phc_compliance(item_id: int, payload: PHCUpdateIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    x = db.query(PHCComplianceItem).filter(PHCComplianceItem.id == item_id, PHCComplianceItem.lab_id == user.lab_id).first()
    if not x:
        raise HTTPException(status_code=404, detail="PHC standard not found")
    x.status = payload.status
    x.due_date = date.fromisoformat(payload.due_date) if payload.due_date else None
    x.evidence_note = payload.evidence_note
    write_audit(db, user, "UPDATE_PHC_COMPLIANCE", "phc_compliance", x.standard_code, new_value=payload.status)
    db.commit()
    return {"updated": True}


@router.get("/platform/laboratories/{lab_id}/phc-compliance")
def platform_get_phc_compliance(lab_id: int, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    return _ensure_phc_items(db, lab_id)


@router.put("/platform/laboratories/{lab_id}/phc-compliance/{item_id}")
def platform_update_phc_compliance(lab_id: int, item_id: int, payload: PHCUpdateIn, user: User = Depends(require_tadmin), db: Session = Depends(get_db)):
    x = db.query(PHCComplianceItem).filter(PHCComplianceItem.id == item_id, PHCComplianceItem.lab_id == lab_id).first()
    if not x:
        raise HTTPException(status_code=404, detail="PHC standard not found")
    x.status = payload.status
    x.due_date = date.fromisoformat(payload.due_date) if payload.due_date else None
    x.evidence_note = payload.evidence_note
    write_audit(db, user, "PLATFORM_UPDATE_PHC", "phc_compliance", f"lab={lab_id}:{x.standard_code}", new_value=payload.status)
    db.commit()
    return {"updated": True}


DEFAULT_TEST_SETTINGS = {
    "auto_calculate_formulas": True,
    "critical_alert_confirm": True,
    "auto_approve_normal": False,
    "allow_partial_approval": True,
    "decimal_precision": 2,
    "flag_high_label": "H",
    "flag_low_label": "L",
    "flag_critical_label": "C",
    "prev_history_count": 2,
    "show_ranges": True,
    "show_method_units": True,
    "show_interpretations": True,
    "default_report_template": "Standard laboratory A4",
    "default_body_style": "Standard Table",
    "default_tat_hours": 6,
    "barcode_format": "Code128",
    "auto_deduct_stock_on_approve": True,
    "warn_low_stock_reg": True,
}


@router.get("/test-settings")
def get_test_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import LabSetting
    row = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "test_settings_json").first()
    if row and row.setting_value:
        try:
            saved = json.loads(row.setting_value)
            return {**DEFAULT_TEST_SETTINGS, **saved}
        except Exception:
            pass
    return dict(DEFAULT_TEST_SETTINGS)


@router.put("/test-settings")
def update_test_settings(payload: dict, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.db.models import LabSetting
    merged = {**DEFAULT_TEST_SETTINGS, **{k: v for k, v in payload.items() if k in DEFAULT_TEST_SETTINGS}}
    row = db.query(LabSetting).filter(LabSetting.lab_id == user.lab_id, LabSetting.setting_key == "test_settings_json").first()
    if not row:
        row = LabSetting(lab_id=user.lab_id, setting_key="test_settings_json", setting_value=json.dumps(merged))
        db.add(row)
    else:
        row.setting_value = json.dumps(merged)
    write_audit(db, user, "UPDATE_TEST_SETTINGS", "lab_setting", "test_settings_json")
    db.commit()
    return merged
