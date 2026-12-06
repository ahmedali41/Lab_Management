from dataclasses import dataclass, field
import json
from typing import List, Optional


@dataclass
class ParsedObservation:
    code: str
    value: str
    unit: Optional[str] = None


@dataclass
class ParsedMachineMessage:
    protocol: str
    barcode: Optional[str] = None
    observations: List[ParsedObservation] = field(default_factory=list)


def _parse_hl7(raw: str) -> ParsedMachineMessage:
    barcode: Optional[str] = None
    observations: List[ParsedObservation] = []
    lines = [ln.strip() for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    for line in lines:
        parts = line.split("|")
        seg = parts[0].strip().upper()
        if seg in ("OBR", "SPM") and not barcode:
            # OBR-2/3 or SPM-2 typically holds specimen barcode
            for idx in (2, 3):
                if len(parts) > idx and parts[idx].strip():
                    barcode = parts[idx].strip().split("^")[0]
                    break
        elif seg == "OBX" and len(parts) >= 6:
            obs_id = parts[3].strip().split("^")[0]
            obs_val = parts[5].strip()
            obs_unit = parts[6].strip().split("^")[0] if len(parts) > 6 and parts[6].strip() else None
            if obs_id and obs_val:
                observations.append(ParsedObservation(code=obs_id, value=obs_val, unit=obs_unit))
    return ParsedMachineMessage(protocol="HL7", barcode=barcode, observations=observations)


def _parse_astm(raw: str) -> ParsedMachineMessage:
    barcode: Optional[str] = None
    observations: List[ParsedObservation] = []
    lines = [ln.strip() for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    for line in lines:
        parts = line.split("|")
        rec = parts[0].strip().upper()
        if rec.startswith("O") and len(parts) > 2 and not barcode:
            candidate = parts[2].strip().split("^")[0]
            if candidate:
                barcode = candidate
        elif rec.startswith("R") and len(parts) >= 4:
            # R|1|^^^HGB|13.5|g/dL|...
            raw_test = parts[2].strip()
            code_parts = [c for c in raw_test.split("^") if c]
            code = code_parts[0] if code_parts else ""
            val = parts[3].strip()
            unit = parts[4].strip() if len(parts) > 4 and parts[4].strip() else None
            if code and val:
                observations.append(ParsedObservation(code=code, value=val, unit=unit))
    return ParsedMachineMessage(protocol="ASTM", barcode=barcode, observations=observations)


def _parse_json(raw: str) -> ParsedMachineMessage:
    data = json.loads(raw)
    barcode = data.get("barcode") or data.get("sample_id")
    observations: List[ParsedObservation] = []
    for item in data.get("observations") or data.get("results") or []:
        code = str(item.get("code") or item.get("parameter") or "").strip()
        val = str(item.get("value") or "").strip()
        unit = item.get("unit")
        if code and val:
            observations.append(ParsedObservation(code=code, value=val, unit=unit))
    return ParsedMachineMessage(protocol="JSON", barcode=barcode, observations=observations)


def parse_machine_payload(raw_payload: str, protocol: Optional[str] = None) -> ParsedMachineMessage:
    raw = (raw_payload or "").strip()
    proto = (protocol or "").strip().upper()
    if not proto:
        if raw.startswith("{"):
            proto = "JSON"
        elif "MSH|" in raw or "OBX|" in raw:
            proto = "HL7"
        else:
            proto = "ASTM"

    if proto == "JSON":
        return _parse_json(raw)
    if proto.startswith("HL7"):
        return _parse_hl7(raw)
    return _parse_astm(raw)
