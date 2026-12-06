from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.db.models import (
    Machine,
    MachineException,
    MachineMessage,
    MachineTestMapping,
    Parameter,
    Registration,
    RegistrationTest,
    Result,
    Sample,
    TestParameter,
    User,
)
from app.services.audit import write_audit
from app.services.rules_engine import evaluate_flag
from .parsers import parse_machine_payload


def _record_exception(
    db: Session,
    lab_id: int,
    machine_id: Optional[int],
    exc_type: str,
    raw_payload: str,
    protocol: str,
    barcode: Optional[str],
    summary: str,
) -> Dict[str, Any]:
    ex = MachineException(
        lab_id=lab_id,
        machine_id=machine_id,
        exception_type=exc_type,
        raw_payload=raw_payload,
        status="Pending",
    )
    msg = MachineMessage(
        lab_id=lab_id,
        machine_id=machine_id,
        protocol=protocol,
        barcode=barcode,
        raw_payload=raw_payload,
        status="Exception",
        matched_count=0,
        summary=summary,
    )
    db.add(ex)
    db.add(msg)
    db.commit()
    db.refresh(ex)
    db.refresh(msg)
    return {
        "status": "exception",
        "exception_id": ex.id,
        "exception_type": exc_type,
        "message_id": msg.id,
        "barcode": barcode,
        "matched_count": 0,
        "summary": summary,
    }


def ingest_machine_payload(
    db: Session,
    lab_id: int,
    machine: Optional[Machine],
    raw_payload: str,
    protocol: Optional[str] = None,
    user: Optional[User] = None,
) -> Dict[str, Any]:
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    if machine:
        machine.last_heartbeat = now_naive
        machine.status = "Online"

    try:
        parsed = parse_machine_payload(raw_payload, protocol)
    except Exception as exc:
        return _record_exception(
            db,
            lab_id,
            machine.id if machine else None,
            "Parse Error",
            raw_payload,
            (protocol or "RAW").upper(),
            None,
            f"Failed to parse payload: {exc}",
        )

    if not parsed.barcode:
        return _record_exception(
            db,
            lab_id,
            machine.id if machine else None,
            "Missing Barcode",
            raw_payload,
            parsed.protocol,
            None,
            "No sample barcode found in payload",
        )

    sample = (
        db.query(Sample)
        .filter(Sample.lab_id == lab_id, Sample.barcode == parsed.barcode)
        .first()
    )
    if not sample:
        return _record_exception(
            db,
            lab_id,
            machine.id if machine else None,
            "Unmatched Barcode",
            raw_payload,
            parsed.protocol,
            parsed.barcode,
            f"Sample barcode '{parsed.barcode}' not found",
        )

    reg = db.query(Registration).filter(Registration.id == sample.registration_id).first()
    patient = reg.patient if reg else None
    sex = patient.gender if patient else "All"
    age_years = patient.age_years if patient else None

    reg_tests = (
        db.query(RegistrationTest)
        .filter(RegistrationTest.registration_id == sample.registration_id)
        .all()
    )
    if sample.registration_test_id:
        reg_tests = sorted(reg_tests, key=lambda rt: 0 if rt.id == sample.registration_test_id else 1)

    # Map parameter_id -> RegistrationTest for this registration
    param_to_rt: Dict[int, RegistrationTest] = {}
    param_by_code: Dict[str, Parameter] = {}
    for rt in reg_tests:
        tps = db.query(TestParameter).filter(TestParameter.test_id == rt.test_id).all()
        for tp in tps:
            param_to_rt.setdefault(tp.parameter_id, rt)
            p = tp.parameter
            if p:
                if p.code:
                    param_by_code[p.code.strip().upper()] = p
                param_by_code[p.name.strip().upper()] = p

    explicit_mappings: Dict[str, MachineTestMapping] = {}
    if machine:
        for m in (
            db.query(MachineTestMapping)
            .filter(MachineTestMapping.machine_id == machine.id)
            .all()
        ):
            explicit_mappings[m.machine_code.strip().upper()] = m

    updated_results: List[Dict[str, Any]] = []
    unmapped_codes: List[str] = []

    for obs in parsed.observations:
        code_key = obs.code.strip().upper()
        param: Optional[Parameter] = None
        if code_key in explicit_mappings:
            param = explicit_mappings[code_key].parameter
        elif code_key in param_by_code:
            param = param_by_code[code_key]

        if not param or param.id not in param_to_rt:
            unmapped_codes.append(obs.code)
            continue

        rt = param_to_rt[param.id]
        flag, num_val, symbol, range_text = evaluate_flag(db, param, obs.value, sex=sex, age_years=age_years)

        existing = (
            db.query(Result)
            .filter(Result.registration_test_id == rt.id, Result.parameter_id == param.id)
            .first()
        )
        if existing:
            existing.value_text = obs.value
            existing.value_numeric = num_val
            existing.symbol = symbol
            existing.flag = flag
            existing.unit = obs.unit or param.unit
            existing.normal_range_text = range_text
            existing.entered_by = user.id if user else existing.entered_by
            existing.entered_at = now_naive
        else:
            db.add(
                Result(
                    lab_id=lab_id,
                    registration_test_id=rt.id,
                    parameter_id=param.id,
                    value_text=obs.value,
                    value_numeric=num_val,
                    symbol=symbol,
                    flag=flag,
                    unit=obs.unit or param.unit,
                    normal_range_text=range_text,
                    entered_by=user.id if user else None,
                    entered_at=now_naive,
                )
            )
        if rt.status == "Pending":
            rt.status = "Entered"
            rt.entered_by = user.id if user else rt.entered_by
            rt.entered_at = now_naive

        updated_results.append(
            {
                "parameter_id": param.id,
                "parameter_name": param.name,
                "value": obs.value,
                "flag": flag,
            }
        )

    if not updated_results:
        return _record_exception(
            db,
            lab_id,
            machine.id if machine else None,
            "Unmapped Parameter",
            raw_payload,
            parsed.protocol,
            parsed.barcode,
            f"No parameters matched for barcode {parsed.barcode} (unmapped: {', '.join(unmapped_codes) or 'none'})",
        )

    summary = f"Imported {len(updated_results)} result(s) for {parsed.barcode}"
    if unmapped_codes:
        summary += f"; unmapped: {', '.join(unmapped_codes)}"

    msg = MachineMessage(
        lab_id=lab_id,
        machine_id=machine.id if machine else None,
        protocol=parsed.protocol,
        barcode=parsed.barcode,
        raw_payload=raw_payload,
        status="Processed",
        matched_count=len(updated_results),
        summary=summary,
    )
    db.add(msg)
    write_audit(
        db,
        user,
        "MACHINE_INGEST",
        "sample",
        parsed.barcode,
        new_value=summary,
    )
    db.commit()
    db.refresh(msg)
    return {
        "status": "processed",
        "message_id": msg.id,
        "protocol": parsed.protocol,
        "barcode": parsed.barcode,
        "matched_count": len(updated_results),
        "unmapped_codes": unmapped_codes,
        "results": updated_results,
        "summary": summary,
    }
