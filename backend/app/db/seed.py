from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
import json
from sqlalchemy.orm import Session
from app.core.security import hash_password
from app.db.models import (
    Laboratory, Location, Role, RolePermission, User, Doctor, Panel, Patient,
    TestCategory, Test, Parameter, TestParameter, ReferenceRange, Interpretation,
    RateList, Rate, Package, PackageTest, Registration, RegistrationTest,
    Invoice, Payment, Expense, DoctorProfitLedger, CorporateClient,
    Sample, SampleEvent, HomeCollection, Camp, CampRate, Result, CriticalResult,
    Report, Supplier, StockItem, StockBatch, StockTransaction, TestStockLink,
    Machine, Equipment, QCLot, QCRun, NumberingSetting, PrintTemplate,
    RegistrationFieldSetting, WorkflowRule
)


def seed_database(db: Session):
    from app.db.master_catalog import sync_master_test_ranges

    existing_lab = db.query(Laboratory).first()
    if existing_lab:
        # Ensure tadmin role and user carry user-friendly "Administrator" label
        tadmin_role = db.query(Role).filter(Role.code == "tadmin").first()
        if tadmin_role and "technical admin" in (tadmin_role.name or "").lower():
            tadmin_role.name = "Administrator"
        tadmin_user = db.query(User).filter(User.username == "techadmin").first()
        if tadmin_user and "technical admin" in (tadmin_user.full_name or "").lower():
            tadmin_user.full_name = "Administrator"
        if not db.query(User).filter(User.username == "doctor").first():
            doc_role = db.query(Role).filter(Role.lab_id == existing_lab.id, Role.code == "doctor").first()
            if not doc_role:
                doc_role = Role(lab_id=existing_lab.id, name="Doctor", code="doctor", is_system=True)
                db.add(doc_role)
                db.flush()
            db.add(User(lab_id=existing_lab.id, username="doctor", password_hash=hash_password("doctor123"), full_name="Dr. Imran Qureshi", role_id=doc_role.id, location_id=None, is_active=True))
            if not db.query(RolePermission).filter(RolePermission.role_id == doc_role.id, RolePermission.submenu_key == "doctor-portal").first():
                db.add(RolePermission(role_id=doc_role.id, menu_key="dashboard", submenu_key="overview", action="view", allowed=True))
                db.add(RolePermission(role_id=doc_role.id, menu_key="patient", submenu_key="doctor-portal", action="view", allowed=True))
        if db.query(Test).filter(Test.lab_id == existing_lab.id).count() < 100 or db.query(Test).filter(Test.lab_id == existing_lab.id, Test.base_rate <= 0).count() > 50:
            sync_master_test_ranges(db, existing_lab.id)
        else:
            db.commit()
        return

    # 1. Laboratory
    lab = Laboratory(
        name="Lab Software — Main Diagnostic Center",
        code="LAB01",
        status="active",
        subscription_plan="enterprise",
        phone="042-3577-0000",
        email="info@labsoftware.local",
        address="Main Boulevard, Lahore",
    )
    db.add(lab)
    db.flush()

    # 2. Locations (6 centers matching prototype)
    locs_data = [
        ("MAIN", "Main Laboratory", "Main Laboratory", "Direct", True),
        ("GULBERG", "Gulberg Collection Center", "Lab-Owned Collection Center", "Cash at Center", False),
        ("LIBERTY", "Liberty Collection Center", "Partner / Franchise Collection Center", "Cash at Center (share settled)", False),
        ("HDESK", "Hospital Desk — Services", "Non-Cash Collection Center", "Non-Cash (No Cash at Center)", False),
        ("CORP", "Corporate Panel Desk", "Credit / Account Collection Center", "Monthly Credit Account", False),
        ("CAMP", "Camp Collection Point", "Camp / Temporary Point", "Cash at Camp", False),
    ]
    locs = {}
    for code, name, ltype, ptype, is_main in locs_data:
        l = Location(lab_id=lab.id, code=code, name=name, type=ltype, payment_type=ptype, is_main=is_main)
        db.add(l)
        db.flush()
        locs[code] = l

    # 3. Roles & Permissions
    roles_data = [
        ("tadmin", "Administrator"),
        ("super", "Lab Super Admin"),
        ("reception", "Receptionist"),
        ("cashier", "Cashier"),
        ("tech", "Technician"),
        ("patho", "Pathologist"),
        ("doctor", "Doctor"),
    ]
    roles = {}
    for rcode, rname in roles_data:
        r = Role(lab_id=lab.id, code=rcode, name=rname)
        db.add(r)
        db.flush()
        roles[rcode] = r

    # Role permissions for non-admin roles
    role_subs = {
        "reception": {
            "dashboard": ["overview"],
            "patient": ["list", "new", "doctors"],
            "samples": ["tracking", "home", "camps", "labels"],
            "accounting": ["invoices"],
            "reports": ["online"],
        },
        "cashier": {
            "dashboard": ["overview"],
            "patient": ["list"],
            "accounting": ["invoices", "payments"],
            "reports": ["online"],
        },
        "tech": {
            "dashboard": ["overview"],
            "samples": ["tracking", "labels"],
            "results": ["entry", "pending"],
            "stock": ["list", "issue", "expiry", "test-wise"],
            "qc": ["runs", "summary", "equipment", "machines"],
            "msds": ["tests", "parameters", "normal-values", "interpretations"],
        },
        "patho": {
            "dashboard": ["overview"],
            "results": ["entry", "critical", "pending", "patient-reports"],
            "qc": ["runs", "summary"],
            "reports": ["templates", "online", "analytics"],
            "msds": ["tests", "normal-values", "interpretations"],
        },
        "doctor": {
            "dashboard": ["overview"],
            "patient": ["doctor-portal"],
        },
    }
    for rcode, menus in role_subs.items():
        r = roles[rcode]
        for mkey, skeys in menus.items():
            for sk in skeys:
                db.add(RolePermission(role_id=r.id, menu_key=mkey, submenu_key=sk, action="view", allowed=True))

    # Action permissions
    db.add(RolePermission(role_id=roles["cashier"].id, menu_key="_actions", submenu_key="_actions", action="add_payment", allowed=True))
    db.add(RolePermission(role_id=roles["tech"].id, menu_key="_actions", submenu_key="_actions", action="edit_result", allowed=True))
    db.add(RolePermission(role_id=roles["tech"].id, menu_key="_actions", submenu_key="_actions", action="verify_result", allowed=True))
    db.add(RolePermission(role_id=roles["patho"].id, menu_key="_actions", submenu_key="_actions", action="edit_result", allowed=True))
    db.add(RolePermission(role_id=roles["patho"].id, menu_key="_actions", submenu_key="_actions", action="verify_result", allowed=True))
    db.add(RolePermission(role_id=roles["patho"].id, menu_key="_actions", submenu_key="_actions", action="approve_report", allowed=True))
    db.add(RolePermission(role_id=roles["patho"].id, menu_key="_actions", submenu_key="_actions", action="return_result", allowed=True))

    # 4. Users (all demo logins)
    users_data = [
        ("admin", "admin123", "Rajab Ahmed", "super", None),
        ("mainlab", "main123", "Main Lab Desk", "super", locs["MAIN"].id),
        ("gulberg", "gulberg123", "Gulberg Desk", "reception", locs["GULBERG"].id),
        ("liberty", "liberty123", "Liberty Desk", "reception", locs["LIBERTY"].id),
        ("cashier", "cashier123", "Cashier Counter", "cashier", locs["MAIN"].id),
        ("techadmin", "tech123", "Administrator", "tadmin", None),
        ("bilal", "tech123", "Bilal Ahmed", "tech", locs["MAIN"].id),
        ("sana", "patho123", "Dr. Sana Tariq", "patho", locs["MAIN"].id),
        ("doctor", "doctor123", "Dr. Imran Qureshi", "doctor", None),
    ]
    users = {}
    for uname, pwd, fname, rcode, loc_id in users_data:
        u = User(
            lab_id=lab.id,
            username=uname,
            password_hash=hash_password(pwd),
            full_name=fname,
            role_id=roles[rcode].id,
            location_id=loc_id,
            is_active=True,
        )
        db.add(u)
        db.flush()
        users[uname] = u

    # 5. Doctors & Panels
    docs_data = [
        ("Dr. Sana Tariq", "Consultant Physician", "Lahore Medical", "0300-5551111", 15.0),
        ("Dr. Ahmed Raza", "General Practitioner", "Gulberg Clinic", "0321-5552222", 10.0),
        ("Dr. Hira Shahid", "Endocrinologist", "City Hospital", "0333-5553333", 15.0),
    ]
    docs = {}
    for name, spec, clinic, contact, share in docs_data:
        d = Doctor(lab_id=lab.id, name=name, specialization=spec, clinic=clinic, contact=contact, share_pct=Decimal(str(share)))
        db.add(d)
        db.flush()
        docs[name] = d

    panels_data = [
        ("PNL-SVC", "Services Hospital Panel", "042-3577-0001"),
        ("PNL-CCI", "City Care Insurance Panel", "042-3588-0002"),
    ]
    panels = {}
    for code, name, contact in panels_data:
        p = Panel(lab_id=lab.id, code=code, name=name, contact=contact)
        db.add(p)
        db.flush()
        panels[code] = p

    # 6. Test Categories, Tests, Parameters, Reference Ranges
    cats_data = [
        ("Haematology", "Haematology"),
        ("Biochemistry", "Biochemistry"),
        ("Pathology", "Pathology"),
        ("Hormones", "Hormones"),
    ]
    cats = {}
    for name, dept in cats_data:
        c = TestCategory(lab_id=lab.id, name=name, department=dept)
        db.add(c)
        db.flush()
        cats[name] = c

    tests_data = [
        ("CBC", "Complete Blood Count", "Haematology", "Whole Blood (EDTA)", "EDTA (Purple)", 600),
        ("LFT", "Liver Function Test", "Biochemistry", "Serum", "SST (Yellow)", 1200),
        ("LIPID", "Lipid Profile", "Biochemistry", "Serum", "SST (Yellow)", 1500),
        ("BG", "Blood Group (ABO/Rh)", "Haematology", "Whole Blood (EDTA)", "EDTA (Purple)", 300),
        ("RBS", "Random Blood Sugar", "Biochemistry", "Serum / Fluoride", "Grey Top", 250),
        ("HBA1C", "HbA1c", "Biochemistry", "Whole Blood (EDTA)", "EDTA (Purple)", 1400),
        ("UE", "Urine Examination", "Pathology", "Urine", "Sterile Container", 400),
        ("TSH", "Thyroid (TSH)", "Hormones", "Serum", "SST (Yellow)", 1100),
    ]
    tests = {}
    for code, name, cat_name, stype, cont, rate in tests_data:
        t = Test(
            lab_id=lab.id, code=code, name=name, category_id=cats[cat_name].id,
            sample_type=stype, container=cont, method="Automated Analyzer", tat_hours=6, base_rate=Decimal(str(rate)),
        )
        db.add(t)
        db.flush()
        tests[code] = t

    params_spec = {
        "CBC": [
            ("Haemoglobin", "g/dL", "numeric", 13.0, 17.0, 7.0, 20.0, "13.0 – 17.0"),
            ("WBC Count", "x10^9/L", "numeric", 4.0, 11.0, 2.0, 25.0, "4.0 – 11.0"),
            ("Platelets", "x10^9/L", "numeric", 150, 400, 50, 800, "150 – 400"),
            ("RBC Count", "x10^12/L", "numeric", 4.5, 5.5, 2.5, 7.0, "4.5 – 5.5"),
        ],
        "LFT": [
            ("ALT (SGPT)", "U/L", "numeric", 5, 40, None, 200, "5 – 40"),
            ("AST (SGOT)", "U/L", "numeric", 5, 40, None, 200, "5 – 40"),
            ("Bilirubin Total", "mg/dL", "numeric", 0.2, 1.2, None, 5.0, "0.2 – 1.2"),
            ("Alkaline Phosphatase", "U/L", "numeric", 40, 130, None, 400, "40 – 130"),
        ],
        "LIPID": [
            ("Cholesterol Total", "mg/dL", "numeric", 0, 200, None, 350, "< 200"),
            ("Triglycerides", "mg/dL", "numeric", 0, 150, None, 500, "< 150"),
            ("HDL", "mg/dL", "numeric", 40, 100, None, None, "> 40"),
            ("LDL", "mg/dL", "numeric", 0, 130, None, 250, "< 130"),
        ],
        "RBS": [
            ("Glucose (Random)", "mg/dL", "numeric", 70, 140, 45, 400, "70 – 140"),
        ],
        "HBA1C": [
            ("HbA1c", "%", "numeric", 4.0, 5.6, None, 12.0, "4.0 – 5.6"),
        ],
        "TSH": [
            ("TSH", "mIU/L", "numeric", 0.4, 4.2, None, 20.0, "0.4 – 4.2"),
        ],
        "UE": [
            ("Urine Protein", "—", "pos_neg", None, None, None, None, "Negative"),
            ("Urine Sugar", "—", "pos_neg", None, None, None, None, "Negative"),
            ("Pus Cells", "/HPF", "numeric", 0, 5, None, 50, "0 – 5"),
        ],
        "BG": [
            ("Blood Group (ABO/Rh)", "—", "blood_group", None, None, None, None, "ABO / Rh"),
        ],
    }
    params_by_name = {}
    for tcode, plist in params_spec.items():
        t = tests[tcode]
        for idx, (pname, unit, rtype, nl, nh, cl, ch, rtext) in enumerate(plist, start=1):
            p = Parameter(lab_id=lab.id, name=pname, unit=unit, result_type=rtype, decimals=2)
            db.add(p)
            db.flush()
            params_by_name[pname] = p
            db.add(TestParameter(test_id=t.id, parameter_id=p.id, sort_order=idx))
            db.add(ReferenceRange(
                lab_id=lab.id, parameter_id=p.id, sex="All", age_from=0, age_to=120,
                normal_low=Decimal(str(nl)) if nl is not None else None,
                normal_high=Decimal(str(nh)) if nh is not None else None,
                critical_low=Decimal(str(cl)) if cl is not None else None,
                critical_high=Decimal(str(ch)) if ch is not None else None,
                range_text=rtext,
            ))

    # 7. Rate Lists (Main Lab 100/0, Gulberg 70/30, Liberty 50/50)
    rl_main = RateList(lab_id=lab.id, name="Main Laboratory Rate List", location_id=locs["MAIN"].id, kind="center", discount_beared_by_lab_pct=Decimal("100.00"), discount_beared_by_center_pct=Decimal("0.00"), payment_pct_to_main_lab=Decimal("100.00"), is_default=True)
    rl_gul = RateList(lab_id=lab.id, name="Gulberg Center Rate List", location_id=locs["GULBERG"].id, kind="center", discount_beared_by_lab_pct=Decimal("70.00"), discount_beared_by_center_pct=Decimal("30.00"), payment_pct_to_main_lab=Decimal("50.00"))
    rl_lib = RateList(lab_id=lab.id, name="Liberty Center Rate List", location_id=locs["LIBERTY"].id, kind="center", discount_beared_by_lab_pct=Decimal("50.00"), discount_beared_by_center_pct=Decimal("50.00"), payment_pct_to_main_lab=Decimal("50.00"))
    db.add_all([rl_main, rl_gul, rl_lib])
    db.flush()
    for t in tests.values():
        db.add(Rate(rate_list_id=rl_main.id, test_id=t.id, rate=t.base_rate))
        db.add(Rate(rate_list_id=rl_gul.id, test_id=t.id, rate=t.base_rate))
        db.add(Rate(rate_list_id=rl_lib.id, test_id=t.id, rate=t.base_rate))

    # Packages
    pkg1 = Package(lab_id=lab.id, code="PKG-BASIC", name="Basic Health Package", price=Decimal("3200.00"), available_count=100, given_count=14)
    pkg2 = Package(lab_id=lab.id, code="PKG-DIAB", name="Diabetic Package", price=Decimal("2900.00"), available_count=100, given_count=9)
    db.add_all([pkg1, pkg2])
    db.flush()
    for tc in ["CBC", "LFT", "LIPID", "RBS"]:
        db.add(PackageTest(package_id=pkg1.id, test_id=tests[tc].id))
    for tc in ["RBS", "HBA1C", "LIPID", "UE"]:
        db.add(PackageTest(package_id=pkg2.id, test_id=tests[tc].id))

    # 8. Numbering Settings & Admin Defaults
    for kind, prefix, next_v in [("MR", "MR-", 2609), ("LAB", "LAB-", 260849), ("INV", "INV-", 5009), ("RPT", "RPT-", 9009)]:
        db.add(NumberingSetting(lab_id=lab.id, kind=kind, prefix=prefix, frequency="Daily", next_value=next_v))

    for idx, (fkey, flabel, vis) in enumerate([
        ("name", "Patient Name", "Compulsory"),
        ("mobile", "Mobile Number", "Compulsory"),
        ("gender", "Gender", "Compulsory"),
        ("age_years", "Age", "Shown"),
        ("cnic", "CNIC", "Shown"),
        ("father_name", "Father / Husband Name", "Shown"),
        ("blood_group", "Blood Group", "Shown"),
        ("address", "Address", "Shown"),
        ("emergency_contact", "Emergency Contact", "Hidden"),
        ("photo_url", "Patient Image (General)", "Shown"),
        ("ghcc_number", "GHCC Number (GAMCA)", "Shown"),
        ("passport_image_url", "Passport Image (GAMCA)", "Shown"),
        ("ticket_image_url", "Ticket Image (GAMCA)", "Shown"),
    ], start=1):
        db.add(RegistrationFieldSetting(lab_id=lab.id, field_key=fkey, label=flabel, visibility=vis, sort_order=idx))

    db.add(WorkflowRule(lab_id=lab.id, rule_key="block_release_uncommunicated_critical", label="Block report release until critical communication is recorded", enabled=True))
    db.add(WorkflowRule(lab_id=lab.id, rule_key="block_release_failed_qc", label="Block patient result release for a test whose QC failed", enabled=False))
    ready_templates = [
        ("Standard", "A4", "50-50", "Full header (Lab + PHC logos), ranges & remarks", True),
        ("Compact", "Half", "100", "Short header, results only", False),
        ("Detailed", "A4", "30-70", "Header with association logos, ranges, remarks & history", False),
        ("Classic Blue", "A4", "50-50", "Lab + PHC logos with blue accent strip", False),
        ("Minimal", "A4", "100", "Name and address only — no logo boxes", False),
        ("Hospital Letterhead", "A4", "70-30", "Wide lab header for hospital panels", False),
        ("Thermal Slip", "Thermal", "100", "Narrow thermal-printer report slip", False),
        ("Dual Logo", "A4", "50-50", "Lab logo left, PHC logo right, centered name", False),
        ("Association Plus", "A4", "30-70", "Association logos take the wide side", False),
    ]
    for tname, tfmt, tlayout, tdesc, is_def in ready_templates:
        db.add(PrintTemplate(
            lab_id=lab.id,
            name=tname,
            format=tfmt,
            header_layout=tlayout,
            config_json=json.dumps({
                "description": tdesc,
                "pathologist": "Dr. Sana Tariq, MBBS, MPhil (Pathology)",
                "disclaimer": "This is a computer-generated report.",
                "showLogos": tname != "Minimal",
                "showLabName": True,
                "showAddress": True,
                "showRanges": tname != "Compact",
                "showRemarks": tname != "Compact",
                "showFooter": True,
                "showDoctorSig": True,
            }),
            is_default=is_def,
        ))

    # 9. Seed 8 Patients, Registrations, Invoices, Payments, Samples, Results
    seed_patients = [
        ("MR-2601", "LAB-260841", "INV-5001", "RPT-9001", "Muhammad Imran", 42, "Male", "35202-1234567-1", "0300-1112233", "Dr. Sana Tariq", "MAIN", ["CBC", "LFT"], "Routine", 1800, 1800, "Cash", "Received"),
        ("MR-2602", "LAB-260842", "INV-5002", "RPT-9002", "Fatima Bibi", 31, "Female", "35201-7654321-2", "0321-4455667", "Dr. Ahmed Raza", "GULBERG", ["BG", "CBC"], "Routine", 900, 900, "Cash", "Approved"),
        ("MR-2603", "LAB-260843", "INV-5003", "RPT-9003", "Ali Hassan", 58, "Male", "33100-9988776-3", "0333-7788990", "Dr. Sana Tariq", "LIBERTY", ["LIPID", "HBA1C"], "Routine", 2900, 2000, "Card", "Received"),
        ("MR-2604", "LAB-260844", "INV-5004", "RPT-9004", "Ayesha Khan", 26, "Female", "35202-3344556-4", "0301-2233445", None, "MAIN", ["RBS"], "Routine", 250, 250, "Cash", "Approved"),
        ("MR-2605", "LAB-260845", "INV-5005", "RPT-9005", "Zainab Noor", 24, "Female", "35202-5566778-5", "0345-6677889", "Dr. Hira Shahid", "GULBERG", ["CBC", "TSH"], "Urgent", 1700, 1700, "Wallet", "Received"),
        ("MR-2606", "LAB-260846", "INV-5006", "RPT-9006", "Bilal Hussain", 37, "Male", "35201-1122334-6", "0322-9988776", "Dr. Ahmed Raza", "LIBERTY", ["LFT"], "Routine", 1200, 0, "Cash", "Received"),
        ("MR-2607", "LAB-260847", "INV-5007", "RPT-9007", "Hira Shahid", 29, "Female", "35202-9988112-7", "0308-1122998", None, "MAIN", ["UE", "CBC"], "Urgent", 1000, 1000, "Cash", "Approved"),
        ("MR-2608", "LAB-260848", "INV-5008", "RPT-9008", "Critical Demo Patient", 65, "Male", "35202-0001112-8", "0300-0001112", "Dr. Sana Tariq", "MAIN", ["CBC", "RBS"], "Urgent", 850, 850, "Cash", "Approved"),
    ]

    for mr, labno, invno, rptno, pname, age, gender, cnic, mob, doc_name, ccode, tcodes, prio, tot, paid, method, pstatus in seed_patients:
        doc = docs.get(doc_name) if doc_name else None
        loc = locs[ccode]
        pat = Patient(
            lab_id=lab.id, location_id=loc.id, mr_number=mr, name=pname,
            age_years=age, gender=gender, cnic=cnic, mobile=mob,
            referring_doctor_id=doc.id if doc else None,
        )
        db.add(pat)
        db.flush()

        reg = Registration(
            lab_id=lab.id, location_id=loc.id, lab_number=labno, patient_id=pat.id,
            doctor_id=doc.id if doc else None, priority=prio, status="Paid" if paid >= tot else "Partially Paid",
            registered_by=users["admin"].id,
        )
        db.add(reg)
        db.flush()

        for tc in tcodes:
            t = tests[tc]
            rt_status = "Approved" if mr == "MR-2604" else ("Verified" if mr == "MR-2603" else "Pending")
            rt = RegistrationTest(
                registration_id=reg.id, test_id=t.id, rate=t.base_rate, rate_source="Center",
                sample_type=t.sample_type, status=rt_status,
                entered_at=datetime.now(timezone.utc).replace(tzinfo=None) if rt_status in ("Approved", "Verified") else None,
                approved_at=datetime.now(timezone.utc).replace(tzinfo=None) if rt_status == "Approved" else None,
            )
            db.add(rt)
            db.flush()
            smp = Sample(lab_id=lab.id, location_id=loc.id, registration_id=reg.id, registration_test_id=rt.id, barcode=f"{labno}-{tc}", sample_type=t.sample_type, container=t.container, status="Received", received_at=datetime.now(timezone.utc).replace(tzinfo=None))
            db.add(smp)

            if mr == "MR-2604" and tc == "RBS":
                gl_p = params_by_name["Glucose (Random)"]
                db.add(Result(lab_id=lab.id, registration_test_id=rt.id, parameter_id=gl_p.id, value_text="112", value_numeric=Decimal("112"), unit="mg/dL", normal_range_text="70 – 140", entered_by=users["bilal"].id))

            # Seed critical result for MR-2608
            if mr == "MR-2608" and tc == "CBC":
                hb_p = params_by_name["Haemoglobin"]
                res = Result(lab_id=lab.id, registration_test_id=rt.id, parameter_id=hb_p.id, value_text="6.8", value_numeric=Decimal("6.8"), flag="CL", unit="g/dL", normal_range_text="13.0 – 17.0", entered_by=users["bilal"].id)
                db.add(res)
                db.flush()
                db.add(CriticalResult(lab_id=lab.id, result_id=res.id))
                rt.status = "Saved"
                rt.entered_at = datetime.now(timezone.utc).replace(tzinfo=None)

        inv = Invoice(
            lab_id=lab.id, location_id=loc.id, invoice_number=invno, registration_id=reg.id,
            subtotal=Decimal(str(tot)), total=Decimal(str(tot)), paid=Decimal(str(paid)), balance=Decimal(str(tot - paid)),
        )
        db.add(inv)
        db.flush()
        if paid > 0:
            db.add(Payment(lab_id=lab.id, location_id=loc.id, invoice_id=inv.id, amount=Decimal(str(paid)), method=method, received_by=users["admin"].id, approval_status=pstatus))

        db.add(Report(lab_id=lab.id, registration_id=reg.id, report_number=rptno, status="Released" if mr == "MR-2604" else "Draft", version_no=1, released_at=datetime.now(timezone.utc).replace(tzinfo=None) if mr == "MR-2604" else None))

    # 10. Corporate, Expenses, Home Collections, Camps
    db.add(CorporateClient(lab_id=lab.id, name="Packages Group (Pvt) Ltd", contact_person="HR Desk", phone="042-3577-9900", credit_limit=Decimal("500000"), billed=Decimal("138000"), paid=Decimal("100000"), balance=Decimal("38000")))
    db.add(CorporateClient(lab_id=lab.id, name="City School Network", contact_person="Admin", phone="042-3588-8800", credit_limit=Decimal("200000"), billed=Decimal("61500"), paid=Decimal("61500"), balance=Decimal("0")))
    db.add(Expense(lab_id=lab.id, location_id=locs["MAIN"].id, category="Reagents", description="Glucose kits — MedSupply", amount=Decimal("4200")))
    db.add(HomeCollection(lab_id=lab.id, location_id=locs["GULBERG"].id, patient_name="Fatima Bibi — MR-2602", mobile="0321-4455667", address="Block H, Gulberg II", slot_at=datetime.now(timezone.utc).replace(tzinfo=None), collector_name="Bilal Ahmed", tests_summary="Blood Group, CBC", amount_collected=Decimal("900"), status="Received at Lab"))

    camp1 = Camp(lab_id=lab.id, location_id=locs["GULBERG"].id, name="Gulberg Community Camp", camp_date=date.today(), venue="Gulberg Park", staff_assigned="Bilal Ahmed, Fatima Noor", expenses=Decimal("5500"))
    db.add(camp1)
    db.flush()
    db.add(CampRate(camp_id=camp1.id, test_id=tests["CBC"].id, rate=Decimal("400")))
    db.add(CampRate(camp_id=camp1.id, test_id=tests["RBS"].id, rate=Decimal("150")))

    # 11. Stock & Suppliers
    sup1 = Supplier(lab_id=lab.id, name="MedSupply Pakistan", contact="Tariq Mahmood", phone="042-3577-1100")
    sup2 = Supplier(lab_id=lab.id, name="LabEquip Traders", contact="Kamran Ali", phone="042-3666-2211")
    db.add_all([sup1, sup2])
    db.flush()

    st1 = StockItem(lab_id=lab.id, name="EDTA Vial", category="Consumable", unit="pcs", supplier_id=sup1.id)
    st2 = StockItem(lab_id=lab.id, name="Glucose Reagent", category="Reagent", unit="kits", supplier_id=sup1.id)
    st3 = StockItem(lab_id=lab.id, name="LFT Reagent Kit", category="Reagent", unit="kits", supplier_id=sup2.id)
    db.add_all([st1, st2, st3])
    db.flush()

    b1 = StockBatch(lab_id=lab.id, item_id=st1.id, location_id=locs["MAIN"].id, lot_no="B-1042", expiry_date=date.today() + timedelta(days=200), qty_received=Decimal("500"), qty_available=Decimal("420"), unit_cost=Decimal("25"))
    b2 = StockBatch(lab_id=lab.id, item_id=st2.id, location_id=locs["MAIN"].id, lot_no="R-1980", expiry_date=date.today() + timedelta(days=20), qty_received=Decimal("10"), qty_available=Decimal("6"), unit_cost=Decimal("2200"))
    b3 = StockBatch(lab_id=lab.id, item_id=st3.id, location_id=locs["MAIN"].id, lot_no="R-2210", expiry_date=date.today() + timedelta(days=90), qty_received=Decimal("20"), qty_available=Decimal("18"), unit_cost=Decimal("4800"))
    db.add_all([b1, b2, b3])
    db.flush()
    db.add(TestStockLink(lab_id=lab.id, stock_item_id=st1.id, test_id=tests["CBC"].id, qty_per_test=Decimal("1"), unit="pcs"))
    db.add(TestStockLink(lab_id=lab.id, stock_item_id=st1.id, test_id=tests["BG"].id, qty_per_test=Decimal("1"), unit="pcs"))

    # 12. Machines, Equipment & QC
    m1 = Machine(lab_id=lab.id, location_id=locs["MAIN"].id, name="Mindray BC-2800", connection_type="ASTM", endpoint="192.168.1.50:5000", status="Online", last_heartbeat=datetime.now(timezone.utc).replace(tzinfo=None))
    m2 = Machine(lab_id=lab.id, location_id=locs["MAIN"].id, name="Cobas c111", connection_type="HL7", endpoint="192.168.1.51:5001", status="Online", last_heartbeat=datetime.now(timezone.utc).replace(tzinfo=None))
    db.add_all([m1, m2])
    db.flush()

    db.add(Equipment(lab_id=lab.id, location_id=locs["MAIN"].id, name="Mindray BC-2800 Hematology Analyzer", model="BC-2800", serial_no="SN-88412", status="Operational", next_calibration_date=date.today() + timedelta(days=30)))
    db.add(Equipment(lab_id=lab.id, location_id=locs["MAIN"].id, name="Centrifuge 4000 RPM", model="CF-4000", serial_no="SN-10293", status="Operational", next_maintenance_date=date.today() + timedelta(days=15)))

    lot1 = QCLot(lab_id=lab.id, parameter_id=params_by_name["Haemoglobin"].id, level="Level 1", lot_no="Q-331", expiry_date=date.today() + timedelta(days=90), target_mean=Decimal("13.5"), sd=Decimal("0.27"))
    db.add(lot1)
    db.flush()
    for val in [13.42, 13.61, 13.38, 13.55, 13.47, 13.66, 13.44]:
        db.add(QCRun(lab_id=lab.id, lot_id=lot1.id, machine_id=m1.id, obtained_value=Decimal(str(val)), cv_pct=Decimal("2.0"), status="Pass", performed_by=users["bilal"].id))

    db.commit()
    sync_master_test_ranges(db, lab.id)
