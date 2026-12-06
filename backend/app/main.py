import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from app.core.config import settings
from app.db.session import engine, Base, SessionLocal
from app.db.seed import seed_database
from app.api import auth, dashboard, patients, samples, results, accounting, stock, qc, msds, admin
from app.machine_integration import router as machine_integration_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    from sqlalchemy import text
    with engine.connect() as conn:
        for stmt in (
            "ALTER TABLE rates ADD COLUMN cc_share_pct NUMERIC(5,2)",
            "ALTER TABLE rates ADD COLUMN discount_beared_by VARCHAR(40)",
            "ALTER TABLE tests ADD COLUMN report_template VARCHAR(80) DEFAULT 'Standard laboratory A4'",
            "ALTER TABLE parameters ADD COLUMN code VARCHAR(40)",
            "ALTER TABLE parameters ADD COLUMN group_header VARCHAR(120)",
            "ALTER TABLE parameters ADD COLUMN method VARCHAR(120)",
            "ALTER TABLE parameters ADD COLUMN required_before_verify BOOLEAN DEFAULT 1",
            "ALTER TABLE parameters ADD COLUMN default_note TEXT",
            "ALTER TABLE parameters ADD COLUMN default_interpretation TEXT",
            "ALTER TABLE numbering_settings ADD COLUMN is_locked_by_master BOOLEAN DEFAULT 0",
            "ALTER TABLE registration_field_settings ADD COLUMN is_locked_by_master BOOLEAN DEFAULT 0",
            "ALTER TABLE workflow_rules ADD COLUMN is_locked_by_master BOOLEAN DEFAULT 0",
            "ALTER TABLE workflow_rules ADD COLUMN scope_type VARCHAR(30) DEFAULT 'lab'",
            "ALTER TABLE workflow_rules ADD COLUMN role_id INTEGER",
            "ALTER TABLE workflow_rules ADD COLUMN location_id INTEGER",
            "ALTER TABLE users ADD COLUMN custom_permissions_json TEXT",
            "ALTER TABLE tests ADD COLUMN report_body_style VARCHAR(40) DEFAULT 'Standard Table'",
            "ALTER TABLE panels ADD COLUMN discount_pct NUMERIC(5,2) DEFAULT 0",
            "ALTER TABLE rate_lists ADD COLUMN panel_id INTEGER",
            "ALTER TABLE rate_lists ADD COLUMN discount_pct NUMERIC(5,2) DEFAULT 0",
            "ALTER TABLE purchase_orders ADD COLUMN invoice_number VARCHAR(60)",
            "ALTER TABLE purchase_orders ADD COLUMN shipment_charges NUMERIC(12,2) DEFAULT 0",
            "ALTER TABLE purchase_orders ADD COLUMN other_charges NUMERIC(12,2) DEFAULT 0",
            "ALTER TABLE purchase_order_items ADD COLUMN received_qty NUMERIC(12,2) DEFAULT 0",
            "ALTER TABLE stock_items ADD COLUMN unit_price NUMERIC(12,2) DEFAULT 0",
            "ALTER TABLE registration_tests ADD COLUMN test_interpretation TEXT",
            "ALTER TABLE registration_tests ADD COLUMN selected_notes_json TEXT",
        ):
            try:
                conn.execute(text(stmt))
                conn.commit()
            except Exception:
                pass
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()
    yield


app = FastAPI(title=settings.APP_NAME, version="5.1.0", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


os.makedirs("uploads/logos", exist_ok=True)
os.makedirs("uploads/patients", exist_ok=True)
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health_check():
    return {"status": "ok", "version": "5.1.0"}


app.include_router(auth.router, prefix=settings.API_V1_PREFIX)
app.include_router(dashboard.router, prefix=settings.API_V1_PREFIX)
app.include_router(patients.router, prefix=settings.API_V1_PREFIX)
app.include_router(samples.router, prefix=settings.API_V1_PREFIX)
app.include_router(results.router, prefix=settings.API_V1_PREFIX)
app.include_router(accounting.router, prefix=settings.API_V1_PREFIX)
app.include_router(stock.router, prefix=settings.API_V1_PREFIX)
app.include_router(qc.router, prefix=settings.API_V1_PREFIX)
app.include_router(msds.router, prefix=settings.API_V1_PREFIX)
app.include_router(admin.router, prefix=settings.API_V1_PREFIX)
app.include_router(machine_integration_router, prefix=settings.API_V1_PREFIX)
