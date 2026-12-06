from datetime import datetime, date, timezone
from fastapi import APIRouter, Depends, HTTPException, status, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.db.models import User, LoginHistory, Laboratory, Location
from app.core.security import (
    verify_password, hash_password, create_access_token,
    create_refresh_token, get_current_user
)
from app.core.permissions import get_user_permissions, get_user_actions, MENU_CATALOG

router = APIRouter(prefix="/auth", tags=["Auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class RefreshTokenRequest(BaseModel):
    refresh_token: str


@router.post("/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == payload.username.strip()).first()
    ip = request.client.host if request.client else "127.0.0.1"
    if not user or not verify_password(payload.password, user.password_hash):
        db.add(LoginHistory(
            lab_id=user.lab_id if user else None,
            user_id=user.id if user else None,
            username=payload.username.strip(),
            ip=ip,
            device=request.headers.get("user-agent", "Web")[:180],
            success=False,
        ))
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated")

    if not user.role or user.role.code != "tadmin":
        lab = db.query(Laboratory).filter(Laboratory.id == user.lab_id).first()
        if lab and lab.status != "active":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Laboratory subscription is suspended. Please contact platform administrator.")
        if lab and lab.subscription_expiry and lab.subscription_expiry < date.today():
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Laboratory subscription has expired. Please contact platform administrator.")

    user.last_login_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(LoginHistory(
        lab_id=user.lab_id,
        user_id=user.id,
        username=user.username,
        ip=ip,
        device=request.headers.get("user-agent", "Web")[:180],
        success=True,
    ))
    db.commit()

    token_data = {"sub": str(user.id), "lab_id": user.lab_id}
    return {
        "access_token": create_access_token(token_data),
        "refresh_token": create_refresh_token(token_data),
        "token_type": "bearer",
    }


@router.get("/me")
def get_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from datetime import date
    from app.db.models import LabSetting
    lab = db.query(Laboratory).filter(Laboratory.id == user.lab_id).first()
    loc = db.query(Location).filter(Location.id == user.location_id).first() if user.location_id else None

    billing_alert = None
    if lab and lab.subscription_expiry and (not user.role or user.role.code != "tadmin"):
        settings_map = {
            s.setting_key: s.setting_value
            for s in db.query(LabSetting).filter(LabSetting.lab_id == lab.id).all()
        }
        notify_enabled = settings_map.get("payment_due_notify_enabled", "true").lower() == "true"
        notify_days = int(settings_map.get("payment_due_notify_days", "7") or "7")
        due_amount = settings_map.get("payment_due_amount", "")
        custom_msg = settings_map.get("payment_due_message", "")
        days_rem = (lab.subscription_expiry - date.today()).days
        if notify_enabled and days_rem <= notify_days:
            amt_txt = f" (Amount Due: Rs {due_amount})" if due_amount else ""
            if days_rem < 0:
                msg = custom_msg or f"Subscription payment overdue by {abs(days_rem)} day(s){amt_txt}. Please settle payment to avoid interruption."
            elif days_rem == 0:
                msg = custom_msg or f"Subscription payment is due TODAY ({lab.subscription_expiry.isoformat()}){amt_txt}."
            else:
                msg = custom_msg or f"Payment Due Reminder: {days_rem} day(s) remaining before due date {lab.subscription_expiry.isoformat()}{amt_txt}."
            billing_alert = {
                "is_due": True,
                "days_remaining": days_rem,
                "expiry_date": lab.subscription_expiry.isoformat(),
                "due_amount": due_amount,
                "message": msg,
            }

    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "lab_id": user.lab_id,
        "lab_name": lab.name if lab else "Lab Software",
        "role_code": user.role.code if user.role else "reception",
        "role_name": user.role.name if user.role else "User",
        "location_id": user.location_id,
        "location_name": loc.name if loc else "All Centers",
        "location_code": loc.code if loc else "ALL",
        "permissions": get_user_permissions(db, user),
        "actions": get_user_actions(db, user),
        "menu_catalog": MENU_CATALOG,
        "billing_alert": billing_alert,
    }


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"message": "Password updated successfully"}


@router.post("/refresh")
def refresh_access_token(payload: RefreshTokenRequest, db: Session = Depends(get_db)):
    from jose import JWTError, jwt
    from app.core.config import settings

    try:
        decoded = jwt.decode(payload.refresh_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        if decoded.get("type") != "refresh":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")
        user_id = int(decoded.get("sub"))
    except (JWTError, TypeError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token")

    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    if not user.role or user.role.code != "tadmin":
        lab = db.query(Laboratory).filter(Laboratory.id == user.lab_id).first()
        if lab and lab.status != "active":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Laboratory subscription is suspended")

    token_data = {"sub": str(user.id), "lab_id": user.lab_id}
    return {
        "access_token": create_access_token(token_data),
        "refresh_token": create_refresh_token(token_data),
        "token_type": "bearer",
    }
