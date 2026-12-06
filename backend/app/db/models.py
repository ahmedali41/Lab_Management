from datetime import datetime, date, timezone
from decimal import Decimal
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, Date, DateTime, Numeric,
    ForeignKey, UniqueConstraint, CheckConstraint
)
from sqlalchemy.orm import relationship
from app.db.session import Base


class Laboratory(Base):
    __tablename__ = "laboratories"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    code = Column(String(40), unique=True, nullable=False)
    status = Column(String(30), nullable=False, default="active")
    subscription_plan = Column(String(50), nullable=False, default="enterprise")
    subscription_expiry = Column(Date, nullable=True)
    phone = Column(String(40), nullable=True)
    email = Column(String(120), nullable=True)
    address = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class LabSetting(Base):
    __tablename__ = "lab_settings"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    setting_key = Column(String(100), nullable=False)
    setting_value = Column(Text, nullable=True)
    is_locked = Column(Boolean, default=False, nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "setting_key", name="uq_lab_setting"),)


class Location(Base):
    __tablename__ = "locations"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(150), nullable=False)
    code = Column(String(40), nullable=False)
    type = Column(String(60), nullable=False, default="Lab-Owned Collection Center")
    payment_type = Column(String(60), nullable=False, default="Cash at Center")
    address = Column(Text, nullable=True)
    phone = Column(String(40), nullable=True)
    is_main = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    security_amount = Column(Numeric(12, 2), nullable=True)  # NULL = unlimited
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "code", name="uq_location_code"),)


class Role(Base):
    __tablename__ = "roles"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(80), nullable=False)
    code = Column(String(40), nullable=False)  # tadmin, super, reception, cashier, tech, patho, accountant, stock, doctor, patient
    is_system = Column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "code", name="uq_role_code"),)


class RolePermission(Base):
    __tablename__ = "role_permissions"
    id = Column(Integer, primary_key=True)
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), nullable=False)
    menu_key = Column(String(60), nullable=False)
    submenu_key = Column(String(60), nullable=False)
    action = Column(String(60), nullable=False, default="view")
    allowed = Column(Boolean, default=False, nullable=False)
    __table_args__ = (UniqueConstraint("role_id", "menu_key", "submenu_key", "action", name="uq_role_perm"),)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    username = Column(String(80), nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(150), nullable=False)
    role_id = Column(Integer, ForeignKey("roles.id"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)  # NULL = all centers (Super/Tech Admin)
    is_active = Column(Boolean, default=True, nullable=False)
    custom_permissions_json = Column(Text, nullable=True)  # {"allow": {...}, "deny": {...}}
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    role = relationship("Role")
    location = relationship("Location")
    __table_args__ = (UniqueConstraint("lab_id", "username", name="uq_user_username"),)


class LoginHistory(Base):
    __tablename__ = "login_history"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    username = Column(String(80), nullable=False)
    ip = Column(String(64), nullable=True)
    device = Column(String(200), nullable=True)
    success = Column(Boolean, default=True, nullable=False)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class DoctorGroup(Base):
    __tablename__ = "doctor_groups"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(100), nullable=False)
    default_commission_pct = Column(Numeric(5, 2), default=Decimal("10.00"), nullable=False)


class Doctor(Base):
    __tablename__ = "doctors"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(150), nullable=False)
    specialization = Column(String(120), nullable=True)
    clinic = Column(String(150), nullable=True)
    contact = Column(String(60), nullable=True)
    email = Column(String(120), nullable=True)
    group_id = Column(Integer, ForeignKey("doctor_groups.id"), nullable=True)
    share_pct = Column(Numeric(5, 2), default=Decimal("10.00"), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    group = relationship("DoctorGroup")


class Panel(Base):
    __tablename__ = "panels"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    code = Column(String(40), nullable=False)
    contact = Column(String(150), nullable=True)
    discount_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "code", name="uq_panel_code"),)


class Patient(Base):
    __tablename__ = "patients"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True, index=True)
    mr_number = Column(String(60), nullable=False, index=True)
    name = Column(String(150), nullable=False, index=True)
    father_name = Column(String(150), nullable=True)
    cnic = Column(String(30), nullable=True, index=True)
    mobile = Column(String(30), nullable=True, index=True)
    whatsapp = Column(String(30), nullable=True)
    email = Column(String(120), nullable=True)
    dob = Column(Date, nullable=True)
    age_years = Column(Integer, nullable=True)
    gender = Column(String(20), nullable=False, default="Male")
    blood_group = Column(String(20), nullable=True)
    address = Column(Text, nullable=True)
    city = Column(String(80), nullable=True)
    emergency_contact = Column(String(80), nullable=True)
    referring_doctor_id = Column(Integer, ForeignKey("doctors.id"), nullable=True)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=True)
    photo_url = Column(String(255), nullable=True)
    passport_image_url = Column(String(255), nullable=True)
    ticket_image_url = Column(String(255), nullable=True)
    ghcc_number = Column(String(80), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    doctor = relationship("Doctor")
    panel = relationship("Panel")
    location = relationship("Location")
    __table_args__ = (UniqueConstraint("lab_id", "mr_number", name="uq_patient_mr"),)


class TestCategory(Base):
    __tablename__ = "test_categories"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(100), nullable=False)
    department = Column(String(100), nullable=False)


class Test(Base):
    __tablename__ = "tests"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    code = Column(String(40), nullable=False, index=True)
    name = Column(String(200), nullable=False, index=True)
    category_id = Column(Integer, ForeignKey("test_categories.id"), nullable=True)
    sample_type = Column(String(80), nullable=False, default="Serum")
    container = Column(String(80), nullable=False, default="SST (Yellow)")
    method = Column(String(120), nullable=True)
    unit = Column(String(40), nullable=True)
    tat_hours = Column(Integer, nullable=False, default=6)
    base_rate = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    report_template = Column(String(80), nullable=False, default="Standard laboratory A4")
    report_body_style = Column(String(40), nullable=False, default="Standard Table")
    allow_adhoc_parameter = Column(Boolean, default=True, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    category = relationship("TestCategory")
    __table_args__ = (UniqueConstraint("lab_id", "code", name="uq_test_code"),)


class Parameter(Base):
    __tablename__ = "parameters"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    code = Column(String(40), nullable=True)
    name = Column(String(150), nullable=False)
    group_header = Column(String(120), nullable=True)
    method = Column(String(120), nullable=True)
    unit = Column(String(40), nullable=True)
    decimals = Column(Integer, nullable=False, default=2)
    result_type = Column(String(40), nullable=False, default="numeric")
    required_before_verify = Column(Boolean, default=True, nullable=False)
    dropdown_options = Column(Text, nullable=True)
    formula_expression = Column(Text, nullable=True)
    default_note = Column(Text, nullable=True)
    default_interpretation = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)


class TestParameter(Base):
    __tablename__ = "test_parameters"
    id = Column(Integer, primary_key=True)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    parameter_id = Column(Integer, ForeignKey("parameters.id", ondelete="CASCADE"), nullable=False)
    sort_order = Column(Integer, nullable=False, default=1)
    parameter = relationship("Parameter")
    __table_args__ = (UniqueConstraint("test_id", "parameter_id", name="uq_test_param"),)


class ReferenceRange(Base):
    __tablename__ = "reference_ranges"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    parameter_id = Column(Integer, ForeignKey("parameters.id", ondelete="CASCADE"), nullable=False)
    sex = Column(String(20), nullable=False, default="All")
    age_from = Column(Integer, nullable=False, default=0)
    age_to = Column(Integer, nullable=False, default=120)
    pregnancy = Column(Boolean, default=False, nullable=False)
    normal_low = Column(Numeric(12, 4), nullable=True)
    normal_high = Column(Numeric(12, 4), nullable=True)
    range_text = Column(String(150), nullable=True)
    critical_low = Column(Numeric(12, 4), nullable=True)
    critical_high = Column(Numeric(12, 4), nullable=True)
    parameter = relationship("Parameter")


class Interpretation(Base):
    __tablename__ = "interpretations"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=True)
    parameter_id = Column(Integer, ForeignKey("parameters.id", ondelete="CASCADE"), nullable=True)
    condition_type = Column(String(30), nullable=False, default="Within")
    title = Column(String(150), nullable=True)
    text = Column(Text, nullable=False)
    sort_order = Column(Integer, nullable=False, default=1)


class RateList(Base):
    __tablename__ = "rate_lists"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=True)
    kind = Column(String(30), nullable=False, default="center")
    discount_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    discount_beared_by_lab_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("100.00"))
    discount_beared_by_center_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    payment_pct_to_main_lab = Column(Numeric(5, 2), nullable=False, default=Decimal("100.00"))
    is_default = Column(Boolean, default=False, nullable=False)
    location = relationship("Location")
    __table_args__ = (
        CheckConstraint(
            "discount_beared_by_lab_pct + discount_beared_by_center_pct = 100",
            name="chk_discount_bearer_100",
        ),
    )


class Rate(Base):
    __tablename__ = "rates"
    id = Column(Integer, primary_key=True)
    rate_list_id = Column(Integer, ForeignKey("rate_lists.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    rate = Column(Numeric(12, 2), nullable=False)
    cc_share_pct = Column(Numeric(5, 2), nullable=True)
    discount_beared_by = Column(String(40), nullable=True)
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)
    test = relationship("Test")
    __table_args__ = (UniqueConstraint("rate_list_id", "test_id", name="uq_ratelist_test"),)


class DoctorCategoryRate(Base):
    __tablename__ = "doctor_category_rates"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    doctor_id = Column(Integer, ForeignKey("doctors.id", ondelete="CASCADE"), nullable=False)
    category_id = Column(Integer, ForeignKey("test_categories.id", ondelete="CASCADE"), nullable=False)
    percent = Column(Numeric(5, 2), nullable=False, default=Decimal("100.00"))
    __table_args__ = (UniqueConstraint("doctor_id", "category_id", name="uq_doc_cat_rate"),)


class DoctorTestRate(Base):
    __tablename__ = "doctor_test_rates"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    doctor_id = Column(Integer, ForeignKey("doctors.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    rate = Column(Numeric(12, 2), nullable=False)
    __table_args__ = (UniqueConstraint("doctor_id", "test_id", name="uq_doc_test_rate"),)


class PanelRate(Base):
    __tablename__ = "panel_rates"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    panel_id = Column(Integer, ForeignKey("panels.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    rate = Column(Numeric(12, 2), nullable=False)
    is_included = Column(Boolean, default=True, nullable=False)
    test = relationship("Test")
    __table_args__ = (UniqueConstraint("panel_id", "test_id", name="uq_panel_test_rate"),)


class Package(Base):
    __tablename__ = "packages"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    code = Column(String(40), nullable=False)
    price = Column(Numeric(12, 2), nullable=False)
    validity_days = Column(Integer, default=30)
    available_count = Column(Integer, default=100, nullable=False)
    given_count = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "code", name="uq_package_code"),)


class PackageTest(Base):
    __tablename__ = "package_tests"
    id = Column(Integer, primary_key=True)
    package_id = Column(Integer, ForeignKey("packages.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    test = relationship("Test")


class Registration(Base):
    __tablename__ = "registrations"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False, index=True)
    lab_number = Column(String(60), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False)
    doctor_id = Column(Integer, ForeignKey("doctors.id"), nullable=True)
    panel_id = Column(Integer, ForeignKey("panels.id"), nullable=True)
    patient_type = Column(String(30), nullable=False, default="Self")
    priority = Column(String(20), nullable=False, default="Routine")
    collection_type = Column(String(30), nullable=False, default="In Lab")
    camp_id = Column(Integer, nullable=True)
    status = Column(String(30), nullable=False, default="Confirmed")
    registered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    registered_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    patient = relationship("Patient")
    doctor = relationship("Doctor")
    panel = relationship("Panel")
    location = relationship("Location")
    tests = relationship("RegistrationTest", back_populates="registration", cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("lab_id", "lab_number", name="uq_reg_labnum"),)


class RegistrationTest(Base):
    __tablename__ = "registration_tests"
    id = Column(Integer, primary_key=True, index=True)
    registration_id = Column(Integer, ForeignKey("registrations.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id"), nullable=False)
    rate = Column(Numeric(12, 2), nullable=False)
    rate_source = Column(String(30), nullable=False, default="Center")
    sample_type = Column(String(80), nullable=True)
    status = Column(String(30), nullable=False, default="Pending")
    entered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    entered_at = Column(DateTime, nullable=True)
    verified_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    test_interpretation = Column(Text, nullable=True)
    selected_notes_json = Column(Text, nullable=True)
    registration = relationship("Registration", back_populates="tests")
    test = relationship("Test")
    results = relationship("Result", back_populates="registration_test", cascade="all, delete-orphan")


class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False, index=True)
    invoice_number = Column(String(60), nullable=False, index=True)
    registration_id = Column(Integer, ForeignKey("registrations.id"), nullable=False)
    subtotal = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_type = Column(String(20), nullable=False, default="percent")
    discount_value = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_beared_by_lab_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("100.00"))
    discount_beared_by_center_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    discount_lab_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_center_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    balance = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    issued_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    registration = relationship("Registration")
    location = relationship("Location")
    __table_args__ = (UniqueConstraint("lab_id", "invoice_number", name="uq_inv_num"),)


class Payment(Base):
    __tablename__ = "payments"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    method = Column(String(30), nullable=False, default="Cash")
    received_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approval_status = Column(String(20), nullable=False, default="Received")
    notes = Column(Text, nullable=True)
    paid_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    invoice = relationship("Invoice")
    location = relationship("Location")
    receiver = relationship("User")


class Expense(Base):
    __tablename__ = "expenses"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    category = Column(String(80), nullable=False)
    description = Column(Text, nullable=True)
    amount = Column(Numeric(12, 2), nullable=False)
    recorded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    expense_date = Column(Date, default=date.today, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class DoctorProfitLedger(Base):
    __tablename__ = "doctor_profit_ledger"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    doctor_id = Column(Integer, ForeignKey("doctors.id"), nullable=False)
    registration_id = Column(Integer, ForeignKey("registrations.id"), nullable=True)
    profit_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    status = Column(String(30), nullable=False, default="Unpaid")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    doctor = relationship("Doctor")


class CorporateClient(Base):
    __tablename__ = "corporate_clients"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    contact_person = Column(String(120), nullable=True)
    phone = Column(String(40), nullable=True)
    email = Column(String(120), nullable=True)
    credit_limit = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    billed = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    balance = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    is_active = Column(Boolean, default=True, nullable=False)


class Sample(Base):
    __tablename__ = "samples"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    registration_id = Column(Integer, ForeignKey("registrations.id", ondelete="CASCADE"), nullable=False)
    registration_test_id = Column(Integer, ForeignKey("registration_tests.id"), nullable=True)
    barcode = Column(String(80), unique=True, nullable=False, index=True)
    sample_type = Column(String(80), nullable=False)
    container = Column(String(80), nullable=False)
    status = Column(String(30), nullable=False, default="Pending")
    collected_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    collected_at = Column(DateTime, nullable=True)
    received_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    registration = relationship("Registration")
    location = relationship("Location")


class SampleEvent(Base):
    __tablename__ = "sample_events"
    id = Column(Integer, primary_key=True)
    sample_id = Column(Integer, ForeignKey("samples.id", ondelete="CASCADE"), nullable=False)
    status = Column(String(30), nullable=False)
    note = Column(Text, nullable=True)
    by_user = Column(Integer, ForeignKey("users.id"), nullable=True)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class SampleRejection(Base):
    __tablename__ = "sample_rejections"
    id = Column(Integer, primary_key=True)
    sample_id = Column(Integer, ForeignKey("samples.id", ondelete="CASCADE"), nullable=False)
    reason = Column(String(100), nullable=False)
    notes = Column(Text, nullable=True)
    rejected_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    rejected_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class HomeCollection(Base):
    __tablename__ = "home_collections"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True)
    patient_name = Column(String(150), nullable=False)
    mobile = Column(String(40), nullable=False)
    address = Column(Text, nullable=False)
    slot_at = Column(DateTime, nullable=False)
    collector_name = Column(String(120), nullable=True)
    tests_summary = Column(Text, nullable=True)
    samples_collected_json = Column(Text, nullable=True)
    amount_collected = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    status = Column(String(30), nullable=False, default="Requested")
    remarks = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class Camp(Base):
    __tablename__ = "camps"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    name = Column(String(150), nullable=False)
    camp_date = Column(Date, nullable=False)
    venue = Column(String(200), nullable=True)
    staff_assigned = Column(Text, nullable=True)
    expenses = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    status = Column(String(30), nullable=False, default="Active")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class CampRate(Base):
    __tablename__ = "camp_rates"
    id = Column(Integer, primary_key=True)
    camp_id = Column(Integer, ForeignKey("camps.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    rate = Column(Numeric(12, 2), nullable=False)
    test = relationship("Test")
    __table_args__ = (UniqueConstraint("camp_id", "test_id", name="uq_camp_test_rate"),)


class Result(Base):
    __tablename__ = "results"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    registration_test_id = Column(Integer, ForeignKey("registration_tests.id", ondelete="CASCADE"), nullable=False)
    parameter_id = Column(Integer, ForeignKey("parameters.id"), nullable=False)
    value_text = Column(String(255), nullable=True)
    value_numeric = Column(Numeric(12, 4), nullable=True)
    symbol = Column(String(10), nullable=True)
    flag = Column(String(10), nullable=True)  # H, L, CH, CL, None
    unit = Column(String(40), nullable=True)
    normal_range_text = Column(String(150), nullable=True)
    interpretation = Column(Text, nullable=True)
    entered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    entered_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    registration_test = relationship("RegistrationTest", back_populates="results")
    parameter = relationship("Parameter")
    __table_args__ = (UniqueConstraint("registration_test_id", "parameter_id", name="uq_regtest_param"),)


class ResultVersion(Base):
    __tablename__ = "result_versions"
    id = Column(Integer, primary_key=True)
    result_id = Column(Integer, ForeignKey("results.id", ondelete="CASCADE"), nullable=False)
    old_value = Column(String(255), nullable=True)
    new_value = Column(String(255), nullable=True)
    reason = Column(Text, nullable=True)
    changed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    changed_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class Verification(Base):
    __tablename__ = "verifications"
    id = Column(Integer, primary_key=True)
    registration_test_id = Column(Integer, ForeignKey("registration_tests.id", ondelete="CASCADE"), nullable=False)
    action = Column(String(30), nullable=False)
    comment = Column(Text, nullable=True)
    by_user = Column(Integer, ForeignKey("users.id"), nullable=True)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class CriticalResult(Base):
    __tablename__ = "critical_results"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    result_id = Column(Integer, ForeignKey("results.id", ondelete="CASCADE"), nullable=False)
    notified_to = Column(String(120), nullable=True)
    notified_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    method = Column(String(40), nullable=True)
    notes = Column(Text, nullable=True)
    notified_at = Column(DateTime, nullable=True)
    acknowledged_at = Column(DateTime, nullable=True)
    result = relationship("Result")


class Report(Base):
    __tablename__ = "reports"
    id = Column(Integer, primary_key=True, index=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    registration_id = Column(Integer, ForeignKey("registrations.id", ondelete="CASCADE"), nullable=False)
    report_number = Column(String(60), nullable=False)
    status = Column(String(30), nullable=False, default="Draft")
    version_no = Column(Integer, nullable=False, default=1)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    released_at = Column(DateTime, nullable=True)
    registration = relationship("Registration")
    __table_args__ = (UniqueConstraint("lab_id", "report_number", name="uq_report_num"),)


class ReportVersion(Base):
    __tablename__ = "report_versions"
    id = Column(Integer, primary_key=True)
    report_id = Column(Integer, ForeignKey("reports.id", ondelete="CASCADE"), nullable=False)
    version_no = Column(Integer, nullable=False)
    reason = Column(Text, nullable=True)
    changed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class Supplier(Base):
    __tablename__ = "suppliers"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    contact = Column(String(100), nullable=True)
    phone = Column(String(40), nullable=True)
    email = Column(String(120), nullable=True)
    balance = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    po_number = Column(String(40), nullable=False)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    status = Column(String(30), nullable=False, default="Ordered")  # Ordered | Partial | Received | Cancelled
    order_date = Column(Date, default=date.today, nullable=False)
    expected_date = Column(Date, nullable=True)
    invoice_number = Column(String(60), nullable=True)
    shipment_charges = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    other_charges = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    notes = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    supplier = relationship("Supplier")
    location = relationship("Location")
    items = relationship("PurchaseOrderItem", back_populates="purchase_order", cascade="all, delete-orphan")


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"
    id = Column(Integer, primary_key=True)
    po_id = Column(Integer, ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False)
    item_name = Column(String(150), nullable=False)
    category = Column(String(60), nullable=False, default="Reagent")
    unit = Column(String(40), nullable=False, default="kits")
    qty = Column(Numeric(12, 2), nullable=False)
    received_qty = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    unit_cost = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    lot_no = Column(String(80), nullable=True)
    expiry_date = Column(Date, nullable=True)
    purchase_order = relationship("PurchaseOrder", back_populates="items")


class StockItem(Base):
    __tablename__ = "stock_items"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(150), nullable=False)
    category = Column(String(60), nullable=False, default="Reagent")
    unit = Column(String(40), nullable=False, default="Vial")
    unit_price = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    min_level = Column(Integer, nullable=False, default=10)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=True)
    supplier = relationship("Supplier")


class StockBatch(Base):
    __tablename__ = "stock_batches"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    item_id = Column(Integer, ForeignKey("stock_items.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=False)
    lot_no = Column(String(80), nullable=False)
    entry_date = Column(Date, default=date.today, nullable=False)
    issue_date = Column(Date, nullable=True)
    expiry_date = Column(Date, nullable=False)
    qty_received = Column(Numeric(12, 2), nullable=False)
    qty_available = Column(Numeric(12, 2), nullable=False)
    unit_cost = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    item = relationship("StockItem")
    location = relationship("Location")
    __table_args__ = (CheckConstraint("qty_available >= 0", name="chk_stock_nonneg"),)


class StockTransaction(Base):
    __tablename__ = "stock_transactions"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    batch_id = Column(Integer, ForeignKey("stock_batches.id"), nullable=False)
    tx_type = Column(String(30), nullable=False)
    qty = Column(Numeric(12, 2), nullable=False)
    from_location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    to_location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    reason = Column(Text, nullable=True)
    by_user = Column(Integer, ForeignKey("users.id"), nullable=True)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    batch = relationship("StockBatch")


class TestStockLink(Base):
    __tablename__ = "test_stock_links"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    stock_item_id = Column(Integer, ForeignKey("stock_items.id", ondelete="CASCADE"), nullable=False)
    test_id = Column(Integer, ForeignKey("tests.id", ondelete="CASCADE"), nullable=False)
    qty_per_test = Column(Numeric(12, 4), nullable=False, default=Decimal("1.0000"))
    unit = Column(String(40), nullable=True)
    cost = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    test = relationship("Test")
    __table_args__ = (UniqueConstraint("stock_item_id", "test_id", name="uq_stock_test_link"),)


class Machine(Base):
    __tablename__ = "machines"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    name = Column(String(150), nullable=False)
    connection_type = Column(String(40), nullable=False, default="TCP/IP")
    endpoint = Column(String(150), nullable=True)
    status = Column(String(30), nullable=False, default="Online")
    last_heartbeat = Column(DateTime, nullable=True)


class Equipment(Base):
    __tablename__ = "equipment"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    name = Column(String(150), nullable=False)
    model = Column(String(100), nullable=True)
    serial_no = Column(String(100), nullable=True)
    status = Column(String(30), nullable=False, default="Operational")
    next_calibration_date = Column(Date, nullable=True)
    next_maintenance_date = Column(Date, nullable=True)


class QCLot(Base):
    __tablename__ = "qc_lots"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    parameter_id = Column(Integer, ForeignKey("parameters.id"), nullable=False)
    level = Column(String(20), nullable=False, default="Level 1")
    lot_no = Column(String(80), nullable=False)
    expiry_date = Column(Date, nullable=False)
    target_mean = Column(Numeric(12, 4), nullable=False)
    sd = Column(Numeric(12, 4), nullable=False)
    parameter = relationship("Parameter")


class QCRun(Base):
    __tablename__ = "qc_runs"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    lot_id = Column(Integer, ForeignKey("qc_lots.id"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id"), nullable=True)
    obtained_value = Column(Numeric(12, 4), nullable=False)
    cv_pct = Column(Numeric(8, 2), nullable=True)
    status = Column(String(20), nullable=False)
    westgard_rule = Column(String(40), nullable=True)
    corrective_action = Column(Text, nullable=True)
    performed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    run_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    lot = relationship("QCLot")
    machine = relationship("Machine")


class MachineException(Base):
    __tablename__ = "machine_exceptions"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id"), nullable=True)
    exception_type = Column(String(60), nullable=False)
    raw_payload = Column(Text, nullable=False)
    status = Column(String(30), nullable=False, default="Pending")
    resolution = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class MachineTestMapping(Base):
    __tablename__ = "machine_test_mappings"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id", ondelete="CASCADE"), nullable=False)
    machine_code = Column(String(80), nullable=False)
    parameter_id = Column(Integer, ForeignKey("parameters.id", ondelete="CASCADE"), nullable=False)
    unit_override = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    machine = relationship("Machine")
    parameter = relationship("Parameter")
    __table_args__ = (UniqueConstraint("machine_id", "machine_code", name="uq_machine_code"),)


class MachineMessage(Base):
    __tablename__ = "machine_messages"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    machine_id = Column(Integer, ForeignKey("machines.id", ondelete="SET NULL"), nullable=True)
    protocol = Column(String(30), nullable=False, default="HL7")
    barcode = Column(String(80), nullable=True)
    raw_payload = Column(Text, nullable=False)
    status = Column(String(30), nullable=False, default="Processed")  # Processed, Exception
    matched_count = Column(Integer, nullable=False, default=0)
    summary = Column(Text, nullable=True)
    received_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    machine = relationship("Machine")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    role_name = Column(String(80), nullable=True)
    action = Column(String(100), nullable=False)
    entity = Column(String(80), nullable=False)
    entity_id = Column(String(60), nullable=True)
    patient_id = Column(Integer, nullable=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    ip = Column(String(64), nullable=True)
    device = Column(String(150), nullable=True)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    user = relationship("User")


class NumberingSetting(Base):
    __tablename__ = "numbering_settings"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(20), nullable=False)
    prefix = Column(String(20), nullable=False)
    frequency = Column(String(20), nullable=False, default="Daily")
    next_value = Column(Integer, nullable=False, default=1)
    is_locked_by_master = Column(Boolean, default=False, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "kind", name="uq_numbering_kind"),)


class PrintTemplate(Base):
    __tablename__ = "print_templates"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)  # NULL = Main Lab / Default
    name = Column(String(120), nullable=False)
    format = Column(String(20), nullable=False, default="A4")
    header_layout = Column(String(20), nullable=False, default="50-50")
    config_json = Column(Text, nullable=False)
    is_default = Column(Boolean, default=False, nullable=False)


class RegistrationFieldSetting(Base):
    __tablename__ = "registration_field_settings"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    field_key = Column(String(60), nullable=False)
    label = Column(String(100), nullable=False)
    visibility = Column(String(20), nullable=False, default="Shown")
    sort_order = Column(Integer, nullable=False, default=1)
    is_locked_by_master = Column(Boolean, default=False, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "field_key", name="uq_reg_field"),)


class WorkflowRule(Base):
    __tablename__ = "workflow_rules"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    rule_key = Column(String(80), nullable=False)
    label = Column(String(200), nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)
    is_locked_by_master = Column(Boolean, default=False, nullable=False)
    scope_type = Column(String(30), default="lab", nullable=False)  # lab | role | cc | payment
    role_id = Column(Integer, ForeignKey("roles.id"), nullable=True)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    __table_args__ = (UniqueConstraint("lab_id", "rule_key", name="uq_workflow_rule"),)


class OutsourcedTest(Base):
    __tablename__ = "outsourced_tests"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    registration_test_id = Column(Integer, ForeignKey("registration_tests.id"), nullable=True)
    external_lab = Column(String(150), nullable=False)
    cost = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    status = Column(String(30), nullable=False, default="Pending")
    sent_at = Column(DateTime, nullable=True)
    received_at = Column(DateTime, nullable=True)


class DiscountCard(Base):
    __tablename__ = "discount_cards"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    card_number = Column(String(40), nullable=False)
    patient_name = Column(String(150), nullable=False)
    family_group = Column(String(100), nullable=True)
    discount_pct = Column(Numeric(5, 2), nullable=False, default=Decimal("10.00"))
    max_limit = Column(Numeric(12, 2), nullable=False, default=Decimal("5000.00"))
    used_amount = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    used_count = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class WhatsAppTemplate(Base):
    __tablename__ = "whatsapp_templates"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    event_key = Column(String(60), nullable=False)  # invoice | sample_received | report_complete | critical_alert
    title = Column(String(120), nullable=False)
    message_text = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "event_key", name="uq_whatsapp_tpl"),)


class HardwareAgent(Base):
    __tablename__ = "hardware_agents"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    os_type = Column(String(30), nullable=False, default="Windows")  # Windows | macOS | Linux
    hostname = Column(String(120), nullable=True)
    pairing_token = Column(String(120), unique=True, nullable=False)
    printer_status = Column(String(80), nullable=False, default="Ready")
    hl7_port_status = Column(String(80), nullable=False, default="Listening")
    status = Column(String(30), nullable=False, default="Offline")  # Online | Offline
    last_heartbeat_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)


class ClientLabPayment(Base):
    __tablename__ = "client_lab_payments"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = Column(Numeric(12, 2), nullable=False)
    payment_method = Column(String(40), nullable=False, default="Bank Transfer")
    reference_no = Column(String(80), nullable=True)
    period_months = Column(Integer, nullable=False, default=1)
    notes = Column(Text, nullable=True)
    paid_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    recorded_by = Column(Integer, ForeignKey("users.id"), nullable=True)


class CCNumberingSetting(Base):
    __tablename__ = "cc_numbering_settings"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(20), nullable=False)  # MR | LAB | INV | RPT
    prefix = Column(String(20), nullable=False)
    frequency = Column(String(20), nullable=False, default="Daily")
    next_value = Column(Integer, nullable=False, default=1001)
    is_locked_by_master = Column(Boolean, default=False, nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "location_id", "kind", name="uq_cc_numbering_kind"),)


class PHCComplianceItem(Base):
    __tablename__ = "phc_compliance_items"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    standard_code = Column(String(40), nullable=False)
    category = Column(String(80), nullable=False)
    title = Column(String(200), nullable=False)
    status = Column(String(30), nullable=False, default="Compliant")  # Compliant | In Progress | Pending
    due_date = Column(Date, nullable=True)
    evidence_note = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    __table_args__ = (UniqueConstraint("lab_id", "standard_code", name="uq_phc_item"),)


class GeneratedBill(Base):
    __tablename__ = "generated_bills"
    id = Column(Integer, primary_key=True)
    lab_id = Column(Integer, ForeignKey("laboratories.id", ondelete="CASCADE"), nullable=False, index=True)
    bill_number = Column(String(40), nullable=False, index=True)
    bill_type = Column(String(20), nullable=False, index=True)  # cc | doctor
    target_id = Column(Integer, nullable=False, index=True)
    target_name = Column(String(160), nullable=False)
    date_from = Column(String(20), nullable=False)
    date_to = Column(String(20), nullable=False)
    due_date = Column(String(20), nullable=True)
    patient_count = Column(Integer, nullable=False, default=0)
    gross_amount = Column(Numeric(12, 2), nullable=False, default=0)
    discount_amount = Column(Numeric(12, 2), nullable=False, default=0)
    net_amount = Column(Numeric(12, 2), nullable=False, default=0)
    paid_amount = Column(Numeric(12, 2), nullable=False, default=0)
    balance_due = Column(Numeric(12, 2), nullable=False, default=0)
    status = Column(String(30), nullable=False, default="Generated")  # Generated | Sent | Partial | Paid
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    items_json = Column(Text, nullable=True)  # JSON snapshot of patient rows in this bill
