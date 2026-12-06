from fastapi.testclient import TestClient
import pytest
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_health(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_super_admin_login_and_permissions(client: TestClient):
    token = _login(client, "admin", "admin123")
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["role_code"] == "super"
    assert "tadmin" not in me["permissions"]["admin"]
    assert len(me["permissions"]) == 10


def test_technical_admin_sees_tadmin(client: TestClient):
    token = _login(client, "techadmin", "tech123")
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["role_code"] == "tadmin"
    assert "tadmin" in me["permissions"]["admin"]
    assert list(me["permissions"].keys()) == ["admin"]


def test_center_isolation_gulberg(client: TestClient):
    token = _login(client, "gulberg", "gulberg123")
    patients = client.get("/api/v1/patients", headers={"Authorization": f"Bearer {token}"}).json()
    assert len(patients) > 0
    for p in patients:
        assert "Gulberg" in p["location_name"]


def test_cashier_cannot_delete_payment(client: TestClient):
    token = _login(client, "cashier", "cashier123")
    res = client.delete("/api/v1/payments/1", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403


def test_registration_and_result_flagging(client: TestClient):
    token = _login(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {token}"}
    tests = client.get("/api/v1/msds/tests", headers=headers).json()
    cbc = next(t for t in tests if t["code"] == "CBC")
    bg = next(t for t in tests if t["code"] == "BG")

    reg_res = client.post(
        "/api/v1/registrations",
        headers=headers,
        json={
            "name": "Test Integration Patient",
            "age_years": 35,
            "gender": "Male",
            "mobile": "0300-9998877",
            "priority": "Urgent",
            "test_ids": [cbc["id"], bg["id"]],
            "discount_type": "percent",
            "discount_value": 10,
            "paid_amount": 500,
            "payment_method": "Cash",
        },
    )
    assert reg_res.status_code == 200, reg_res.text
    reg_id = reg_res.json()["registration_id"]

    res_detail = client.get(f"/api/v1/results/{reg_id}", headers=headers).json()
    cbc_rt = next(t for t in res_detail["tests"] if t["test_code"] == "CBC")
    hb_param = next(p for p in cbc_rt["parameters"] if p["name"] == "Haemoglobin")

    save_res = client.put(
        f"/api/v1/results/{cbc_rt['registration_test_id']}",
        headers=headers,
        json={"parameters": [{"parameter_id": hb_param["parameter_id"], "value_text": "6.5"}]},
    )
    assert save_res.status_code == 200

    res_after = client.get(f"/api/v1/results/{reg_id}", headers=headers).json()
    cbc_after = next(t for t in res_after["tests"] if t["test_code"] == "CBC")
    hb_after = next(p for p in cbc_after["parameters"] if p["name"] == "Haemoglobin")
    assert hb_after["flag"] == "CL"

    # Blood Group Rh Negative must never be flagged
    bg_rt = next(t for t in res_after["tests"] if t["test_code"] == "BG")
    if bg_rt["parameters"]:
        bg_p = bg_rt["parameters"][0]
        client.put(
            f"/api/v1/results/{bg_rt['registration_test_id']}",
            headers=headers,
            json={"parameters": [{"parameter_id": bg_p["parameter_id"], "value_text": "O Negative"}]},
        )
        res_bg = client.get(f"/api/v1/results/{reg_id}", headers=headers).json()
        bg_after = next(t for t in res_bg["tests"] if t["test_code"] == "BG")
        assert bg_after["parameters"][0]["flag"] is None


def test_excel_import_and_logo_upload(client: TestClient):
    from io import BytesIO
    import openpyxl

    token = _login(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {token}"}

    # CSV must be rejected
    csv_res = client.post(
        "/api/v1/msds/tests/import",
        headers=headers,
        files={"file": ("bad.csv", b"test_code,test_name\nX,Y", "text/csv")},
    )
    assert csv_res.status_code == 400

    # Valid .xlsx import
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["test_code", "test_name", "category", "sample_type", "container", "tat_hours", "base_rate"])
    ws.append(["VITD", "Vitamin D (25-OH)", "Hormones", "Serum", "SST (Yellow)", 12, 2500])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    xlsx_res = client.post(
        "/api/v1/msds/tests/import",
        headers=headers,
        files={"file": ("tests.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert xlsx_res.status_code == 200
    assert xlsx_res.json()["imported_count"] == 1

    # Logo upload
    tpls = client.get("/api/v1/admin/print-templates", headers=headers).json()
    tpl_id = tpls[0]["id"]
    logo_res = client.post(
        f"/api/v1/admin/print-templates/{tpl_id}/images?slot=lab_logo",
        headers=headers,
        files={"file": ("logo.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
    )
    assert logo_res.status_code == 200
    assert logo_res.json()["url"].startswith("/uploads/logos/")


def test_suppliers_purchase_orders_and_packages(client: TestClient):
    token = _login(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Create supplier
    sup_res = client.post(
        "/api/v1/stock/suppliers",
        headers=headers,
        json={"name": "MedTech Reagents", "contact": "Bilal", "phone": "0300-9998887"},
    )
    assert sup_res.status_code == 200
    sup_id = sup_res.json()["id"]

    # 2. Create Purchase Order
    po_res = client.post(
        "/api/v1/stock/purchase-orders",
        headers=headers,
        json={
            "supplier_id": sup_id,
            "items": [{"item_name": "CBC Lyse 5L", "category": "Reagent", "unit": "bottles", "qty": 4, "unit_cost": 1200}],
        },
    )
    assert po_res.status_code == 200
    po_id = po_res.json()["id"]
    assert po_res.json()["total_amount"] == 4800.0

    # 3. Receive PO -> updates stock and supplier balance
    rcv_res = client.post(f"/api/v1/stock/purchase-orders/{po_id}/receive", headers=headers)
    assert rcv_res.status_code == 200
    assert rcv_res.json()["status"] == "Received"

    sups = client.get("/api/v1/stock/suppliers", headers=headers).json()
    medtech = next(s for s in sups if s["id"] == sup_id)
    assert medtech["balance"] == 4800.0

    # 4. Pay supplier
    pay_res = client.post(f"/api/v1/stock/suppliers/{sup_id}/pay", headers=headers, json={"amount": 2000})
    assert pay_res.status_code == 200
    assert pay_res.json()["balance"] == 2800.0

    # 5. Packages discount update
    pkgs = client.get("/api/v1/packages", headers=headers).json()
    assert len(pkgs) >= 1
    pkg_id = pkgs[0]["id"]
    upd_pkg = client.put(f"/api/v1/packages/{pkg_id}", headers=headers, json={"discount_pct": 20})
    assert upd_pkg.status_code == 200


def test_security_and_refund_before_delete(client: TestClient):
    admin_token = _login(client, "admin", "admin123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    gulberg_token = _login(client, "gulberg", "gulberg123")
    gulberg_headers = {"Authorization": f"Bearer {gulberg_token}"}

    # 1. Non-admin cannot mutate /admin/users
    unauth = client.post(
        "/api/v1/admin/users",
        headers=gulberg_headers,
        json={"username": "hackuser", "password": "Password1!", "full_name": "Hack", "role_id": 1},
    )
    assert unauth.status_code == 403

    # 2. Negative paid_amount is rejected
    tests = client.get("/api/v1/msds/tests", headers=admin_headers).json()
    neg_reg = client.post(
        "/api/v1/registrations",
        headers=admin_headers,
        json={"name": "Neg Test", "age_years": 25, "gender": "Male", "mobile": "0300-1112223", "test_ids": [tests[0]["id"]], "paid_amount": -100},
    )
    assert neg_reg.status_code == 400

    # 3. Refund-before-delete validation
    reg_res = client.post(
        "/api/v1/registrations",
        headers=admin_headers,
        json={"name": "Refund Check", "age_years": 30, "gender": "Male", "mobile": "0300-4445556", "test_ids": [tests[0]["id"]], "paid_amount": 500},
    )
    assert reg_res.status_code == 200
    pat_id = reg_res.json()["patient_id"]
    inv_id = reg_res.json()["invoice_id"]

    blocked_del = client.delete(f"/api/v1/patients/{pat_id}", headers=admin_headers)
    assert blocked_del.status_code == 400
    assert "refunded" in blocked_del.json()["detail"].lower()

    ref_res = client.post(f"/api/v1/invoices/{inv_id}/refund", headers=admin_headers)
    assert ref_res.status_code == 200

    ok_del = client.delete(f"/api/v1/patients/{pat_id}", headers=admin_headers)
    assert ok_del.status_code == 200


def test_msds_catalog_and_all_accounting_reports(client: TestClient):
    import uuid
    token = _login(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {token}"}
    unique_code = f"TST{uuid.uuid4().hex[:5].upper()}"

    # 1. Create test with parameters, edit, duplicate, bulk-update
    create_res = client.post(
        "/api/v1/msds/tests",
        headers=headers,
        json={
            "code": unique_code,
            "name": "Custom Panel",
            "category_name": "Biochemistry",
            "sample_type": "Serum",
            "container": "SST (Yellow)",
            "tat_hours": 4,
            "base_rate": 1000,
            "parameters": [
                {"name": "Custom Param A", "unit": "mg/dL", "result_type": "numeric", "normal_low": 10, "normal_high": 50}
            ],
        },
    )
    assert create_res.status_code == 200
    tid = create_res.json()["id"]

    upd_res = client.put(
        f"/api/v1/msds/tests/{tid}",
        headers=headers,
        json={"name": "Custom Panel Updated", "base_rate": 1200},
    )
    assert upd_res.status_code == 200

    dup_res = client.post(f"/api/v1/msds/tests/{tid}/duplicate", headers=headers)
    assert dup_res.status_code == 200
    dup_id = dup_res.json()["id"]

    bulk_res = client.post(
        "/api/v1/msds/tests/bulk-update",
        headers=headers,
        json={"test_ids": [tid, dup_id], "rate_mode": "percent", "rate_value": 10, "tat_hours": 8},
    )
    assert bulk_res.status_code == 200
    assert bulk_res.json()["updated_count"] == 2

    # 2. Verify all 13 accounting summary reports return 200 with columns & rows
    for rk in (
        "daily_collection", "cash_book", "payment_received", "outstanding",
        "discounts", "test_revenue", "location_collection", "collector_collection",
        "camp_collection", "doctor_profit", "corporate_ledger", "expenses", "profit_loss",
    ):
        r = client.get(f"/api/v1/accounting/summary?report_key={rk}", headers=headers)
        assert r.status_code == 200, f"Report {rk} failed: {r.text}"
        data = r.json()
        assert "columns" in data and "rows" in data

    # 3. Verify overlapping age intervals for same sex are rejected (400) and valid multi-sex succeeds
    bad_range = client.put(
        f"/api/v1/msds/tests/{tid}",
        headers=headers,
        json={
            "parameters": [
                {
                    "name": "Overlap Param",
                    "unit": "mg/dL",
                    "result_type": "numeric",
                    "ranges": [
                        {"sex": "Male", "age_from": 0, "age_to": 30, "normal_low": 10, "normal_high": 20},
                        {"sex": "Male", "age_from": 25, "age_to": 60, "normal_low": 12, "normal_high": 22},
                    ],
                }
            ]
        },
    )
    assert bad_range.status_code == 400

    good_range = client.put(
        f"/api/v1/msds/tests/{tid}",
        headers=headers,
        json={
            "parameters": [
                {
                    "name": "Valid Age Sex Param",
                    "code": "P01",
                    "group_header": "Lipid Panel",
                    "method": "Enzymatic",
                    "unit": "mg/dL",
                    "result_type": "numeric",
                    "formula_expression": "CHOL - HDL",
                    "dropdown_options": "Normal | Elevated",
                    "ranges": [
                        {"sex": "Male", "age_from": 0, "age_to": 30, "normal_low": 10, "normal_high": 20},
                        {"sex": "Male", "age_from": 31, "age_to": 120, "normal_low": 12, "normal_high": 25},
                        {"sex": "Female", "age_from": 0, "age_to": 120, "normal_low": 9, "normal_high": 18},
                    ],
                }
            ],
            "interpretations": [
                {"title": "High Risk", "parameter_name": "Valid Age Sex Param", "condition_type": "high", "text": "Consult physician."}
            ],
        },
    )
    assert good_range.status_code == 200
    det = client.get(f"/api/v1/msds/tests/{tid}/detail", headers=headers).json()
    assert len(det["parameters"][0]["ranges"]) == 3
    assert len(det["interpretations"]) == 1


def test_multi_lab_platform_controls(client: TestClient):
    import uuid
    tadmin_token = _login(client, "techadmin", "tech123")
    th = {"Authorization": f"Bearer {tadmin_token}"}
    suffix = uuid.uuid4().hex[:5].upper()
    lab_code = f"CLAB{suffix}"
    admin_uname = f"adm_{suffix.lower()}"

    # 1. Non-tadmin cannot access platform lab creation
    super_token = _login(client, "admin", "admin123")
    forb = client.post(
        "/api/v1/admin/platform/laboratories",
        headers={"Authorization": f"Bearer {super_token}"},
        json={"name": "Nope", "code": "NOPE", "admin_username": "x", "admin_full_name": "X", "admin_password": "x"},
    )
    assert forb.status_code == 403

    # 2. Platform Admin creates a new client lab + admin login with quota max_collection_centers=1
    cr = client.post(
        "/api/v1/admin/platform/laboratories",
        headers=th,
        json={
            "name": f"Client Lab {suffix}",
            "code": lab_code,
            "subscription_plan": "pro",
            "admin_username": admin_uname,
            "admin_full_name": "Client Super Admin",
            "admin_password": "Client@123",
            "max_collection_centers": "1",
            "max_employees": "5",
        },
    )
    assert cr.status_code == 200
    new_lab_id = cr.json()["id"]

    # 3. Client Lab Admin logs in and hits max_collection_centers=1 quota (MAIN already exists)
    client_token = _login(client, admin_uname, "Client@123")
    ch = {"Authorization": f"Bearer {client_token}"}
    quota_err = client.post("/api/v1/admin/locations", headers=ch, json={"name": "Extra CC", "code": "EX1"})
    assert quota_err.status_code == 403

    # 4. Platform Admin inspects telemetry, controls, users, roles & updates user settings
    labs = client.get("/api/v1/admin/platform/laboratories", headers=th).json()
    found = next(l for l in labs if l["id"] == new_lab_id)
    assert "samples_total" in found and found["users_total"] == 1

    udata = client.get(f"/api/v1/admin/platform/laboratories/{new_lab_id}/users", headers=th).json()
    target_uid = udata["users"][0]["id"]
    up_user = client.patch(
        f"/api/v1/admin/platform/users/{target_uid}",
        headers=th,
        json={"full_name": "Updated Client Admin", "location_id": 0, "is_active": True},
    )
    assert up_user.status_code == 200
    udata2 = client.get(f"/api/v1/admin/platform/laboratories/{new_lab_id}/users", headers=th).json()
    assert udata2["users"][0]["full_name"] == "Updated Client Admin"

    susp = client.patch(f"/api/v1/admin/platform/laboratories/{new_lab_id}", headers=th, json={"status": "suspended"})
    assert susp.status_code == 200

    blocked_login = client.post("/api/v1/auth/login", json={"username": admin_uname, "password": "Client@123"})
    assert blocked_login.status_code == 403


def test_master_admin_8_menu_controls_and_locks(client: TestClient):
    tadmin_token = _login(client, "techadmin", "tech123")
    th = {"Authorization": f"Bearer {tadmin_token}"}

    # 1. Master Overview & Global MSDS Master
    ov = client.get("/api/v1/admin/platform/overview", headers=th)
    assert ov.status_code == 200 and "total_labs" in ov.json()
    msds = client.get("/api/v1/admin/platform/msds-master", headers=th)
    assert msds.status_code == 200 and len(msds.json()) > 0

    # 2. Module flags: disable 'qc' for lab 1, verify lab 1 super admin no longer sees 'qc' in /auth/me, then restore
    mod_put = client.put("/api/v1/admin/platform/laboratories/1/modules", headers=th, json={"disabled_modules": ["qc"]})
    assert mod_put.status_code == 200
    super_token = _login(client, "admin", "admin123")
    me_no_qc = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {super_token}"}).json()
    assert "qc" not in me_no_qc["permissions"]
    client.put("/api/v1/admin/platform/laboratories/1/modules", headers=th, json={"disabled_modules": []})

    # 3. Lock engine: lock rule #1 from Master Admin, verify Lab Admin gets 403, then unlock
    ctrls = client.get("/api/v1/admin/platform/laboratories/1/controls", headers=th).json()
    rule0 = ctrls["rules"][0]
    client.put("/api/v1/admin/platform/laboratories/1/controls", headers=th, json={"rules": [{"id": rule0["id"], "enabled": rule0["enabled"], "is_locked_by_master": True}]})
    locked_res = client.put(f"/api/v1/admin/workflow-rules/{rule0['id']}?enabled={not rule0['enabled']}", headers={"Authorization": f"Bearer {super_token}"})
    assert locked_res.status_code == 403
    client.put("/api/v1/admin/platform/laboratories/1/controls", headers=th, json={"rules": [{"id": rule0["id"], "enabled": rule0["enabled"], "is_locked_by_master": False}]})

    # 4. Hardware OS Agent pairing + heartbeat + Impersonate + Snapshot
    ag = client.post("/api/v1/admin/platform/agents", headers=th, json={"lab_id": 1, "name": "Test Reception PC", "os_type": "Windows"})
    assert ag.status_code == 200
    hb = client.post("/api/v1/admin/platform/agents/heartbeat", json={"pairing_token": ag.json()["pairing_token"], "os_type": "Windows", "hostname": "WIN-LAB-01"})
    assert hb.status_code == 200 and hb.json()["ok"] is True
    client.delete(f"/api/v1/admin/platform/agents/{ag.json()['id']}", headers=th)

    imp = client.post("/api/v1/admin/platform/laboratories/1/impersonate", headers=th)
    assert imp.status_code == 200 and "access_token" in imp.json()
    snap = client.get("/api/v1/admin/platform/laboratories/1/snapshot", headers=th)
    assert snap.status_code == 200 and snap.json()["laboratory"]["id"] == 1


def test_client_payments_doctor_portal_and_public_report(client: TestClient):
    tadmin_token = _login(client, "techadmin", "tech123")
    th = {"Authorization": f"Bearer {tadmin_token}"}

    # 1. Record & list client lab payment
    cp = client.post(
        "/api/v1/admin/platform/client-payments",
        headers=th,
        json={"lab_id": 1, "amount": 25000, "payment_method": "Bank Transfer", "period_months": 1, "reference_no": "TXN-1001"},
    )
    assert cp.status_code == 200
    cps = client.get("/api/v1/admin/platform/client-payments?lab_id=1", headers=th).json()
    assert any(x["reference_no"] == "TXN-1001" for x in cps)
    client.delete(f"/api/v1/admin/platform/client-payments/{cp.json()['id']}", headers=th)

    # 2. Doctor Portal
    doc_token = _login(client, "doctor", "doctor123")
    dp = client.get("/api/v1/doctor/portal", headers={"Authorization": f"Bearer {doc_token}"})
    assert dp.status_code == 200 and "summary" in dp.json()

    # 3. Public Patient Report Portal (unauthenticated search by existing LAB number)
    super_token = _login(client, "admin", "admin123")
    pts = client.get("/api/v1/patients", headers={"Authorization": f"Bearer {super_token}"}).json()
    if pts and pts[0].get("latest_lab_number"):
        pub = client.get(f"/api/v1/public/report-status?q={pts[0]['latest_lab_number']}")
        assert pub.status_code == 200
        assert "overall_status" in pub.json() and "estimated_ready_at" in pub.json()


def test_qa_roles_user_menus_cc_numbering_phc_westgard_and_graphic_pdf(client: TestClient):
    import uuid
    from datetime import date, timedelta

    tadmin_token = _login(client, "techadmin", "tech123")
    th = {"Authorization": f"Bearer {tadmin_token}"}
    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}

    # 1. Roles Create & Rename (both Lab Admin & Master Admin)
    rc_name = f"CustomQA_{uuid.uuid4().hex[:4]}"
    r_res = client.post("/api/v1/admin/roles", headers=sh, json={"name": rc_name})
    assert r_res.status_code == 200
    rid = r_res.json()["id"]
    ren = client.put(f"/api/v1/admin/roles/{rid}", headers=sh, json={"name": f"{rc_name}_Renamed"})
    assert ren.status_code == 200 and ren.json()["name"] == f"{rc_name}_Renamed"
    roles_all = client.get("/api/v1/admin/roles", headers=sh).json()["roles"]
    assert any(r["id"] == rid and r["name"] == f"{rc_name}_Renamed" for r in roles_all)
    assert client.delete(f"/api/v1/admin/roles/{rid}", headers=sh).status_code == 200

    # 2. Per-User Menu Override (Lab -> Role -> User -> Grant/Remove Menus)
    udata = client.get("/api/v1/admin/platform/laboratories/1/users", headers=th).json()
    cashier_u = next(u for u in udata["users"] if u["username"] == "cashier")
    ov_res = client.put(
        f"/api/v1/admin/platform/users/{cashier_u['id']}/permissions",
        headers=th,
        json={"allow": {"reports": ["analytics"]}, "deny": {"patient": ["list"]}},
    )
    assert ov_res.status_code == 200
    c_token = _login(client, "cashier", "cashier123")
    c_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {c_token}"}).json()
    assert "analytics" in c_me["permissions"].get("reports", [])
    assert "list" not in c_me["permissions"].get("patient", [])
    # Clean up override
    client.put(f"/api/v1/admin/platform/users/{cashier_u['id']}/permissions", headers=th, json={"allow": {}, "deny": {}})

    # 3. CC-wise Numbering & PHC Compliance
    import time
    locs = client.get("/api/v1/admin/locations", headers=sh).json()
    cc_before_list = client.get("/api/v1/admin/cc-numbering", headers=sh).json()
    prev_inv = next((x for x in cc_before_list if x["location_id"] == locs[0]["id"] and x["kind"] == "INV"), None)
    cc_set = client.post(
        "/api/v1/admin/cc-numbering",
        headers=sh,
        json={"location_id": locs[0]["id"], "kind": "INV", "prefix": f"QA{uuid.uuid4().hex[:3].upper()}-", "frequency": "Daily", "next_value": 5001},
    )
    assert cc_set.status_code == 200
    cc_list = client.get("/api/v1/admin/cc-numbering", headers=sh).json()
    assert any(x["prefix"].startswith("QA") for x in cc_list)
    # Restore previous prefix & monotonic counter so subsequent tests never collide
    client.post(
        "/api/v1/admin/cc-numbering",
        headers=sh,
        json={
            "location_id": locs[0]["id"],
            "kind": "INV",
            "prefix": prev_inv["prefix"] if prev_inv and not prev_inv["prefix"].startswith("QA") else "INV-",
            "frequency": prev_inv["frequency"] if prev_inv else "Daily",
            "next_value": max(int(time.time()) % 900000 + 10000, (prev_inv["next_value"] if prev_inv else 1000) + 100),
        },
    )

    phc_items = client.get("/api/v1/admin/phc-compliance", headers=sh).json()
    assert len(phc_items) >= 8
    phc_up = client.put(f"/api/v1/admin/phc-compliance/{phc_items[0]['id']}", headers=sh, json={"status": "Compliant", "evidence_note": "PHC-CERT-01"})
    assert phc_up.status_code == 200

    # 4. Payment Due Notification Banner before due date
    soon = (date.today() + timedelta(days=3)).isoformat()
    client.patch("/api/v1/admin/platform/laboratories/1", headers=th, json={"subscription_expiry": soon})
    me_due = client.get("/api/v1/auth/me", headers=sh).json()
    assert me_due["billing_alert"] is not None and me_due["billing_alert"]["is_due"] is True
    # Reset expiry to far future so no test noise
    client.patch("/api/v1/admin/platform/laboratories/1", headers=th, json={"subscription_expiry": (date.today() + timedelta(days=365)).isoformat()})

    # 5. Graphical Report Preview & Graphical PDF Sync
    rpts = client.get("/api/v1/reports", headers=sh).json()
    if rpts:
        rid_pdf = rpts[0]["id"]
        prev = client.get(f"/api/v1/reports/{rid_pdf}/preview", headers=sh)
        assert prev.status_code == 200 and "lab_info" in prev.json()
        pdf_res = client.get(f"/api/v1/reports/{rid_pdf}/pdf?body_style=Range+Bars", headers=sh)
        assert pdf_res.status_code == 200 and pdf_res.content[:4] == b"%PDF"


def test_accounting_panel_discounts_cc_doctor_bills_and_direct_approve(client: TestClient):
    import uuid

    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}
    suffix = uuid.uuid4().hex[:5].upper()

    # 1. Panel % discount + Multiple Rate Lists under same Panel + Copy Rate List
    p_res = client.post(
        "/api/v1/panels",
        headers=sh,
        json={"name": f"QA Panel {suffix}", "code": f"QAP{suffix}", "contact": "qa@panel.test", "discount_pct": 12.5},
    )
    assert p_res.status_code == 200
    pid = p_res.json()["id"]
    assert p_res.json()["discount_pct"] == 12.5

    p_upd = client.put(f"/api/v1/panels/{pid}", headers=sh, json={"discount_pct": 15.0})
    assert p_upd.status_code == 200 and p_upd.json()["discount_pct"] == 15.0

    rl_res = client.post(
        f"/api/v1/panels/{pid}/rate-lists",
        headers=sh,
        json={"name": f"Executive {suffix}", "discount_pct": 20.0, "copy_from_panel_id": pid},
    )
    assert rl_res.status_code == 200
    rl_id = rl_res.json()["id"]

    panels_all = client.get("/api/v1/panels", headers=sh).json()
    found_p = next(x for x in panels_all if x["id"] == pid)
    assert any(rl["id"] == rl_id for rl in found_p["rate_lists"])

    # 2. CC Bills & CC Payment Records
    cc_before = client.get("/api/v1/cc-bills", headers=sh)
    assert cc_before.status_code == 200 and len(cc_before.json()["bills"]) >= 1
    loc_id = cc_before.json()["bills"][0]["location_id"]
    cc_pay = client.post(f"/api/v1/cc-bills/{loc_id}/pay", headers=sh, json={"amount": 100})
    assert cc_pay.status_code == 200
    cc_after = client.get("/api/v1/cc-bills", headers=sh).json()
    assert len(cc_after["payments"]) >= 1

    # 3. Doctor Bills & Doctor Payment Records
    docs = client.get("/api/v1/doctor-profit", headers=sh).json()
    if docs:
        did = docs[0]["doctor_id"]
        dp = client.post(f"/api/v1/doctor-profit/{did}/pay", headers=sh, json={"amount": 50})
        assert dp.status_code == 200
        d_recs = client.get("/api/v1/doctor-payments", headers=sh)
        assert d_recs.status_code == 200 and len(d_recs.json()) >= 1

    # 4. Direct Approve without Verify step + history_series max 3 (current + up to 2 previous)
    tests = client.get("/api/v1/msds/tests", headers=sh).json()
    if tests:
        tid = tests[0]["id"]
        reg = client.post(
            "/api/v1/registrations",
            headers=sh,
            json={
                "name": f"DirectApprove {suffix}",
                "age_years": 30,
                "gender": "Male",
                "mobile": "03001112233",
                "test_ids": [tid],
                "panel_id": pid,
                "panel_rate_list_id": rl_id,
                "discount_type": "percent",
                "discount_value": 15.0,
                "payment_method": "Cash",
                "paid_amount": 0,
            },
        )
        assert reg.status_code == 200, reg.text
        reg_id = reg.json()["registration_id"]
        res_det = client.get(f"/api/v1/results/{reg_id}", headers=sh).json()
        if res_det.get("tests"):
            rt = res_det["tests"][0]
            rt_id = rt["registration_test_id"]
            params = rt.get("parameters", [])
            for p in params:
                assert len(p.get("history_series", [])) <= 3
            if params:
                sv = client.put(
                    f"/api/v1/results/{rt_id}",
                    headers=sh,
                    json={"parameters": [{"parameter_id": params[0]["parameter_id"], "value_text": "10"}]},
                )
                assert sv.status_code == 200
                ap = client.post(f"/api/v1/results/{rt_id}/approve", headers=sh, json={})
                assert ap.status_code == 200
                assert ap.json()["status"] == "Approved"


def test_po_partial_shipment_admin_test_settings_and_all_accounting_filters(client: TestClient):
    import uuid
    from datetime import date

    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}
    suffix = uuid.uuid4().hex[:5].upper()

    # 1. Partial & Complete PO Shipment with invoice, batch, expiry, charges, and 3 action modes
    sup = client.post("/api/v1/stock/suppliers", headers=sh, json={"name": f"ShipSup {suffix}"}).json()
    po = client.post(
        "/api/v1/stock/purchase-orders",
        headers=sh,
        json={
            "supplier_id": sup["id"],
            "items": [
                {"item_name": f"Reagent {suffix}", "category": "Reagent", "unit": "kits", "qty": 10, "unit_cost": 500}
            ],
        },
    ).json()
    pos = client.get("/api/v1/stock/purchase-orders", headers=sh).json()
    po_obj = next(x for x in pos if x["id"] == po["id"])
    it_id = po_obj["items"][0]["id"]

    # Partial shipment (4 of 10) + update price
    r1 = client.post(
        f"/api/v1/stock/purchase-orders/{po['id']}/receive",
        headers=sh,
        json={
            "invoice_number": f"SINV-{suffix}",
            "shipment_charges": 150,
            "other_charges": 50,
            "action_mode": "receive_stock_price",
            "items": [{"item_id": it_id, "receive_qty": 4, "batch_no": f"B1-{suffix}", "expiry_date": "2027-12-31", "unit_cost": 550}],
        },
    )
    assert r1.status_code == 200 and r1.json()["status"] == "Partial"

    # Remaining shipment (6 of 10)
    r2 = client.post(
        f"/api/v1/stock/purchase-orders/{po['id']}/receive",
        headers=sh,
        json={
            "invoice_number": f"SINV2-{suffix}",
            "shipment_charges": 0,
            "other_charges": 0,
            "action_mode": "receive_stock_price",
            "items": [{"item_id": it_id, "receive_qty": 6, "batch_no": f"B2-{suffix}", "expiry_date": "2028-01-31", "unit_cost": 550}],
        },
    )
    assert r2.status_code == 200 and r2.json()["status"] == "Received"
    st_items = client.get(f"/api/v1/stock/items?search=Reagent%20{suffix}", headers=sh).json()
    assert len(st_items) >= 2 and st_items[0]["item_unit_price"] == 550.0

    # 2. Admin Test Settings GET/PUT
    ts_get = client.get("/api/v1/admin/test-settings", headers=sh)
    assert ts_get.status_code == 200 and "prev_history_count" in ts_get.json()
    ts_put = client.put("/api/v1/admin/test-settings", headers=sh, json={"prev_history_count": 2, "decimal_precision": 1})
    assert ts_put.status_code == 200 and ts_put.json()["decimal_precision"] == 1

    # 3. All Accounting Summary Reports & Filters (date_from, date_to, location_id, xlsx)
    today_str = date.today().isoformat()
    report_keys = [
        "daily_collection",
        "cash_book",
        "payment_received",
        "outstanding",
        "discounts",
        "test_revenue",
        "location_collection",
        "collector_collection",
        "camp_collection",
        "doctor_profit",
        "corporate_ledger",
        "expenses",
        "profit_loss",
    ]
    for rk in report_keys:
        res = client.get(
            f"/api/v1/accounting/summary?report_key={rk}&date_from={today_str}&date_to={today_str}&location_id=1",
            headers=sh,
        )
        assert res.status_code == 200, f"Failed report_key={rk}: {res.text}"
        data = res.json()
        assert "totals" in data and "columns" in data and "rows" in data
    xl = client.get(f"/api/v1/accounting/summary?report_key=daily_collection&date_from={today_str}&date_to={today_str}&format=xlsx", headers=sh)
    assert xl.status_code == 200 and len(xl.content) > 100


def test_collection_time_sample_lock_edited_payment_bills_and_dashboard_custom(client: TestClient):
    import uuid
    from datetime import date

    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}
    suffix = uuid.uuid4().hex[:5].upper()
    today_str = date.today().isoformat()

    # 1. Dashboard custom range filter
    dash = client.get(f"/api/v1/dashboard/overview?period=custom&date_from={today_str}&date_to={today_str}", headers=sh)
    assert dash.status_code == 200 and "kpis" in dash.json() and "trend" in dash.json()

    # 2. Registration with collected_at & location_id + Sample Processing -> Completed lock
    tests = client.get("/api/v1/msds/tests", headers=sh).json()
    tid = tests[0]["id"]
    reg = client.post(
        "/api/v1/registrations",
        headers=sh,
        json={
            "name": f"ColTime {suffix}",
            "age_years": 28,
            "gender": "Female",
            "mobile": "03005556677",
            "location_id": 1,
            "collected_at": f"{today_str}T10:30:00",
            "test_ids": [tid],
            "paid_amount": 100,
            "payment_method": "Cash",
        },
    )
    assert reg.status_code == 200, reg.text
    reg_id = reg.json()["registration_id"]
    lab_no = reg.json()["lab_number"]

    smps = client.get(f"/api/v1/samples?status=All&search={lab_no}", headers=sh).json()
    assert len(smps) >= 1
    sid = smps[0]["id"]
    client.patch(f"/api/v1/samples/{sid}/status", headers=sh, json={"status": "Collected"})
    client.patch(f"/api/v1/samples/{sid}/status", headers=sh, json={"status": "Received"})
    client.patch(f"/api/v1/samples/{sid}/status", headers=sh, json={"status": "Processing"})
    bad_comp = client.patch(f"/api/v1/samples/{sid}/status", headers=sh, json={"status": "Completed"})
    assert bad_comp.status_code == 400

    # Entering result moves sample to Completed automatically
    res_det = client.get(f"/api/v1/results/{reg_id}", headers=sh).json()
    rt = res_det["tests"][0]
    if rt.get("parameters"):
        client.put(
            f"/api/v1/results/{rt['registration_test_id']}",
            headers=sh,
            json={"parameters": [{"parameter_id": rt["parameters"][0]["parameter_id"], "value_text": "11"}]},
        )
        smps_after = client.get(f"/api/v1/samples?status=Completed&search={lab_no}", headers=sh).json()
        assert any(x["id"] == sid and x["status"] == "Completed" for x in smps_after)

    # 3. Payment edit marks is_edited=True
    pays = client.get("/api/v1/payments", headers=sh).json()
    if pays:
        pid = pays[0]["id"]
        ed = client.patch(f"/api/v1/payments/{pid}", headers=sh, json={"amount": pays[0]["amount"], "method": "Cash"})
        assert ed.status_code == 200
        pays2 = client.get("/api/v1/payments", headers=sh).json()
        assert any(x["id"] == pid and x["is_edited"] is True for x in pays2)

    # 4. Doctor Bill & CC Bill endpoints
    docs = client.get("/api/v1/doctor-profit", headers=sh).json()
    if docs:
        dbill = client.get(f"/api/v1/doctor-profit/{docs[0]['doctor_id']}/bill?date_from={today_str}&date_to={today_str}&location_id=1", headers=sh)
        assert dbill.status_code == 200 and "header" in dbill.json() and "rows" in dbill.json()
    ccbill = client.get(f"/api/v1/cc-bills/1/bill?date_from={today_str}&date_to={today_str}", headers=sh)
    assert ccbill.status_code == 200 and "header" in ccbill.json() and "rows" in ccbill.json()


def test_cc_roles_employee_cc_assignment_and_report_permissions(client: TestClient):
    import uuid

    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}
    suffix = uuid.uuid4().hex[:5].lower()

    # 1. Verify all 5 preset CC & report roles exist
    roles_res = client.get("/api/v1/admin/roles", headers=sh).json()["roles"]
    codes = {r["code"]: r for r in roles_res}
    for req_code in ("cc_admin", "cc_reception", "report_viewer", "report_printer", "report_approver"):
        assert req_code in codes, f"Missing preset role {req_code}"

    locs = client.get("/api/v1/admin/locations", headers=sh).json()
    cc2 = locs[1] if len(locs) > 1 else locs[0]

    # 2. Create an employee login assigned to cc2 with Only Report View role
    uname = f"emp_{suffix}"
    cr = client.post(
        "/api/v1/admin/users",
        headers=sh,
        json={
            "username": uname,
            "password": "Emp@123",
            "full_name": f"Employee {suffix}",
            "role_id": codes["report_viewer"]["id"],
            "location_id": cc2["id"],
        },
    )
    assert cr.status_code == 200, cr.text
    uid = cr.json()["id"]

    # 3. Log in as report_viewer -> print_report must be False & location_name matches cc2
    etok = _login(client, uname, "Emp@123")
    eme = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {etok}"}).json()
    assert eme["location_id"] == cc2["id"] and eme["location_name"] == cc2["name"]
    assert eme["actions"]["print_report"] is False

    # 4. Update employee role to cc_reception and confirm print_report & registration isolation
    up = client.put(
        f"/api/v1/admin/users/{uid}",
        headers=sh,
        json={"role_id": codes["cc_reception"]["id"], "location_id": cc2["id"]},
    )
    assert up.status_code == 200
    etok2 = _login(client, uname, "Emp@123")
    eme2 = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {etok2}"}).json()
    assert eme2["actions"]["print_report"] is True and eme2["actions"]["add_payment"] is True

    # 5. Per-user permission override directly via Lab Admin endpoint
    ov = client.put(
        f"/api/v1/admin/users/{uid}/permissions",
        headers=sh,
        json={"allow": {"reports": ["analytics"]}, "deny": {}},
    )
    assert ov.status_code == 200
    eme3 = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {etok2}"}).json()
    assert "analytics" in eme3["permissions"].get("reports", [])


def test_master_catalog_ranges_administrator_label_and_six_doctor_pdf(client: TestClient):
    # 1. Verify techadmin uses Administrator label (never "Technical Admin")
    t_token = _login(client, "techadmin", "tech123")
    th = {"Authorization": f"Bearer {t_token}"}
    tme = client.get("/api/v1/auth/me", headers=th).json()
    assert tme["role_name"] == "Administrator"
    assert "technical" not in tme["full_name"].lower()
    admin_menu = next(m for m in tme["menu_catalog"] if m["menu"] == "admin")
    assert all("technical" not in s["label"].lower() for s in admin_menu["submenus"])

    # 2. Verify Master Test Catalog (~633 imported tests + starter 8) & patient-type ranges
    super_token = _login(client, "admin", "admin123")
    sh = {"Authorization": f"Bearer {super_token}"}
    tests = client.get("/api/v1/msds/tests", headers=sh).json()
    assert len(tests) >= 630, f"Expected >=630 master tests, got {len(tests)}"
    codes = {t["code"]: t for t in tests}
    assert "5059" in codes and "3353" in codes and "58645623" in codes

    det = client.get(f"/api/v1/msds/tests/{codes['3353']['id']}/detail", headers=sh).json()
    sexes = {r["sex"] for p in det["parameters"] for r in p["ranges"]}
    assert {"Male", "Female", "Child", "Infant"}.issubset(sexes)

    interps = client.get("/api/v1/msds/interpretations", headers=sh).json()
    assert len(interps) >= 250

    # 3. Verify 6-doctor footer template PDF renders cleanly
    tpl_res = client.post(
        "/api/v1/admin/print-templates",
        headers=sh,
        json={
            "name": "Six Doctors Test",
            "format": "A4",
            "header_layout": "50-50",
            "is_default": False,
            "config_json": (
                '{"footerDoctors":['
                '{"name":"Dr. A","designation":"Pathologist","qualification":"MBBS"},'
                '{"name":"Dr. B","designation":"Hematologist","qualification":"FCPS"},'
                '{"name":"Dr. C","designation":"Microbiologist","qualification":"MPhil"},'
                '{"name":"Dr. D","designation":"Biochemist","qualification":"PhD"},'
                '{"name":"Dr. E","designation":"Histopathologist","qualification":"FCPS"},'
                '{"name":"Dr. F","designation":"Director Lab","qualification":"FRCP"}'
                ']}'
            ),
        },
    )
    assert tpl_res.status_code == 200
    tpl_id = tpl_res.json()["id"]
    rpts = client.get("/api/v1/reports", headers=sh).json()
    assert len(rpts) >= 1
    pdf = client.get(f"/api/v1/reports/{rpts[0]['id']}/pdf?template_id={tpl_id}", headers=sh)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")

    # 4. Non-registration role lacks patient.new permission & non-super cannot change CC on registration
    cashier_tok = _login(client, "cashier", "cashier123")
    cme = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {cashier_tok}"}).json()
    assert "new" not in cme["permissions"].get("patient", [])

    gulberg_tok = _login(client, "gulberg", "gulberg123")
    gh = {"Authorization": f"Bearer {gulberg_tok}"}
    g_reg = client.post(
        "/api/v1/registrations",
        headers=gh,
        json={
            "name": "Locked CC Check",
            "age_years": 26,
            "gender": "Male",
            "mobile": "03007778899",
            "location_id": 1,  # Attempting to forge Main Lab CC must be ignored
            "test_ids": [tests[0]["id"]],
            "paid_amount": 0,
            "payment_method": "Cash",
        },
    )
    assert g_reg.status_code == 200, g_reg.text
    gulberg_patients = client.get("/api/v1/patients?search=Locked CC Check", headers=gh).json()
    assert len(gulberg_patients) >= 1 and "Gulberg" in gulberg_patients[0]["location_name"]

    # 5. Super Admin has change_cc by default; role-wise & CC-wise assignment works and reverts cleanly
    admin_me = client.get("/api/v1/auth/me", headers=sh).json()
    assert admin_me["actions"]["change_cc"] is True
    g_me = client.get("/api/v1/auth/me", headers=gh).json()
    assert g_me["actions"]["change_cc"] is False

    # Enable CC-wise change_cc on Gulberg (loc_id=2), verify, then disable
    locs = client.get("/api/v1/admin/locations", headers=sh).json()
    gul_loc = next(l for l in locs if "Gulberg" in l["name"])
    client.patch(f"/api/v1/admin/locations/{gul_loc['id']}", headers=sh, json={"allow_cc_change": True})
    g_me2 = client.get("/api/v1/auth/me", headers=gh).json()
    assert g_me2["actions"]["change_cc"] is True
    client.patch(f"/api/v1/admin/locations/{gul_loc['id']}", headers=sh, json={"allow_cc_change": False})
    g_me3 = client.get("/api/v1/auth/me", headers=gh).json()
    assert g_me3["actions"]["change_cc"] is False

    # 6. Notification Center + Dashboard Category/Workflow Charts + Multi-Select Notes & Test-End Interpretation
    notif_res = client.get("/api/v1/dashboard/notifications", headers=sh)
    assert notif_res.status_code == 200
    njson = notif_res.json()
    assert "counts" in njson and "items" in njson
    dash_full = client.get("/api/v1/dashboard/overview?period=week", headers=sh).json()
    assert "category_breakdown" in dash_full and "workflow_pipeline" in dash_full and "notifications_summary" in dash_full

    wl = client.get("/api/v1/worklist?status=All", headers=sh).json()
    if wl:
        rdet = client.get(f"/api/v1/results/{wl[0]['registration_id']}", headers=sh).json()
        rt0 = rdet["tests"][0]
        if rt0.get("parameters"):
            p0 = rt0["parameters"][0]
            save_r = client.put(
                f"/api/v1/results/{rt0['registration_test_id']}",
                headers=sh,
                json={
                    "parameters": [{"parameter_id": p0["parameter_id"], "value_text": p0.get("value_text") or "12", "interpretation": "Param-wise note"}],
                    "selected_notes": ["Sample hemolyzed", "Correlate clinically"],
                    "test_interpretation": "Final test interpretation printed at last.",
                },
            )
            assert save_r.status_code == 200
            rdet2 = client.get(f"/api/v1/results/{wl[0]['registration_id']}", headers=sh).json()
            rt_saved = next(x for x in rdet2["tests"] if x["registration_test_id"] == rt0["registration_test_id"])
            assert rt_saved["selected_notes"] == ["Sample hemolyzed", "Correlate clinically"]
            assert rt_saved["test_interpretation"] == "Final test interpretation printed at last."


def test_refresh_token_and_token_type_guard(client: TestClient):
    login_res = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert login_res.status_code == 200
    tokens = login_res.json()
    assert "refresh_token" in tokens

    bad_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['refresh_token']}"})
    assert bad_me.status_code == 401

    ref_res = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert ref_res.status_code == 200
    new_access = ref_res.json()["access_token"]
    ok_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"})
    assert ok_me.status_code == 200 and ok_me.json()["username"] == "admin"


def test_machine_integration_hl7_astm_mappings_and_exceptions(client: TestClient):
    token = _login(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Create analyzer + verify heartbeat & status toggle
    m_res = client.post(
        "/api/v1/qc/machines",
        headers=headers,
        json={"name": "Sysmex XN-1000 QA", "connection_type": "HL7 / TCP", "endpoint": "127.0.0.1:5000", "status": "Online"},
    )
    assert m_res.status_code == 200
    mid = m_res.json()["id"]

    hb = client.post(f"/api/v1/machine-integration/machines/{mid}/heartbeat", headers=headers)
    assert hb.status_code == 200 and hb.json()["status"] == "Online"

    st = client.patch(f"/api/v1/machine-integration/machines/{mid}/status", headers=headers, json={"status": "Offline"})
    assert st.status_code == 200 and st.json()["status"] == "Offline"

    # 2. Register a patient with CBC so we have a real sample barcode & Haemoglobin parameter
    tests = client.get("/api/v1/msds/tests", headers=headers).json()
    cbc = next(t for t in tests if t["code"] == "CBC")
    reg_res = client.post(
        "/api/v1/registrations",
        headers=headers,
        json={"name": "Machine Ingest Patient", "age_years": 30, "gender": "Male", "mobile": "0300-7778899", "test_ids": [cbc["id"]], "paid_amount": 0},
    )
    assert reg_res.status_code == 200
    reg_id = reg_res.json()["registration_id"]

    samples = client.get(f"/api/v1/samples?search={reg_res.json()['lab_number']}", headers=headers).json()
    sample = samples[0]
    barcode = sample["barcode"]

    res_det = client.get(f"/api/v1/results/{reg_id}", headers=headers).json()
    cbc_rt = next(t for t in res_det["tests"] if t["test_code"] == "CBC")
    hb_param = next(p for p in cbc_rt["parameters"] if p["name"] == "Haemoglobin")

    # 3. Map analyzer code HGB_ANALYZER -> Haemoglobin parameter
    mp_res = client.post(
        "/api/v1/machine-integration/mappings",
        headers=headers,
        json={"machine_id": mid, "machine_code": "HGB_ANALYZER", "parameter_id": hb_param["parameter_id"]},
    )
    assert mp_res.status_code == 200
    mp_id = mp_res.json()["id"]

    # 4. Ingest HL7 message with mapped code and verify result is populated + flagged
    hl7_payload = f"MSH|^~\\&|SYSMEX|LAB|LABFLOW|LAB|20261206||ORU^R01|1|P|2.3\nOBR|1||{barcode}|CBC\nOBX|1|NM|HGB_ANALYZER||6.2|g/dL"
    ing = client.post(
        "/api/v1/machine-integration/ingest",
        headers=headers,
        json={"machine_id": mid, "protocol": "HL7", "raw_payload": hl7_payload},
    )
    assert ing.status_code == 200
    assert ing.json()["status"] == "processed"
    assert ing.json()["matched_count"] == 1
    assert ing.json()["results"][0]["flag"] == "CL"

    # 5. Ingest ASTM message with unmatched barcode -> creates MachineException, then resolve it
    astm_bad = "H|\\^&|||SYSMEX\nP|1\nO|1|UNKNOWN-BARCODE-999\nR|1|^^^HGB_ANALYZER|13.5|g/dL\nL|1|N"
    ing_bad = client.post(
        "/api/v1/machine-integration/ingest",
        headers=headers,
        json={"machine_id": mid, "protocol": "ASTM", "raw_payload": astm_bad},
    )
    assert ing_bad.status_code == 200
    assert ing_bad.json()["status"] == "exception"
    ex_id = ing_bad.json()["exception_id"]

    res_ex = client.post(
        f"/api/v1/machine-integration/exceptions/{ex_id}/resolve",
        headers=headers,
        json={"resolution": "Verified test barcode"},
    )
    assert res_ex.status_code == 200 and res_ex.json()["status"] == "Resolved"

    # Clean up mapping and machine
    assert client.delete(f"/api/v1/machine-integration/mappings/{mp_id}", headers=headers).status_code == 200
    assert client.delete(f"/api/v1/qc/machines/{mid}", headers=headers).status_code == 200










