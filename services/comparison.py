"""
services/comparison.py — AI comparison engine
===============================================
Compares Jordex system data against extracted documents + tracking data.

Architecture:
    compare_with_ai() ← orchestrator
        ├── Thread 1: _compare_main_with_ai()    (Parties + Carrier + Cargo + Compliance)
        └── Thread 2: _compare_routing_with_ai()  (Routing per container)
        → merge results → mismatch_count → return final comparison

Usage:
    from services.comparison import compare_with_ai
    result = compare_with_ai(system_data, hbl_data, mbl_data, tracking_results)
"""

import os
import re
import json
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor

from config import cfg, get_logger

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  JSON REPAIR HELPERS
# ══════════════════════════════════════════════════════════════════════

def _repair_json(s: str) -> str:
    """Fix common malformed JSON from LLM output."""
    s = re.sub(r',\s*([}\]])', r'\1', s)
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', ' ', s)
    s = s.replace('\u201c', '"').replace('\u201d', '"')
    s = s.replace('\u2018', "'").replace('\u2019', "'")
    return s


def _close_truncated_json(s: str) -> str:
    """Attempt to close a truncated JSON string by balancing braces/brackets."""
    in_string = False
    escaped = False
    for ch in s:
        if escaped:
            escaped = False
            continue
        if ch == '\\':
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string

    if in_string:
        s += '"'

    open_braces = 0
    open_brackets = 0
    in_str = False
    esc = False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == '\\':
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == '{':
            open_braces += 1
        elif ch == '}':
            open_braces -= 1
        elif ch == '[':
            open_brackets += 1
        elif ch == ']':
            open_brackets -= 1

    s = re.sub(r',\s*$', '', s.rstrip())
    s += ']' * max(0, open_brackets)
    s += '}' * max(0, open_braces)
    return s


def _safe_parse_json(raw: str):
    """Parse JSON from LLM output with multiple fallback strategies."""
    clean = raw.strip()
    clean = clean.lstrip('\ufeff\u200b\u200c\u200d')
    clean = clean.replace("```json", "").replace("```", "").strip()

    # Attempt 1: direct parse
    try:
        return json.loads(clean, strict=False)
    except json.JSONDecodeError:
        pass

    # Attempt 2: repair then parse
    repaired = _repair_json(clean)
    try:
        return json.loads(repaired, strict=False)
    except json.JSONDecodeError:
        pass

    # Attempt 3: close truncated JSON
    closed = _close_truncated_json(repaired)
    try:
        return json.loads(closed, strict=False)
    except json.JSONDecodeError:
        pass

    # Attempt 4: extract JSON object via regex
    match = re.search(r'(\{.*\}|\[.*\])', repaired, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1), strict=False)
        except json.JSONDecodeError:
            try:
                return json.loads(_close_truncated_json(match.group(1)), strict=False)
            except json.JSONDecodeError:
                pass

    # Attempt 5: fix literal newlines inside string values
    try:
        fixed = re.sub(
            r'"([^"\\]*(?:\\.[^"\\]*)*)"',
            lambda m: '"' + m.group(1).replace('\n', '\\n').replace('\r', '') + '"',
            clean,
        )
        return json.loads(_repair_json(fixed), strict=False)
    except (json.JSONDecodeError, Exception):
        pass

    raise ValueError(f"JSON parse failed. First 500 chars: {clean[:500]}")


# ══════════════════════════════════════════════════════════════════════
#  DATA CLEANING
# ══════════════════════════════════════════════════════════════════════

def _clean_system_data(system_data: dict) -> dict:
    """Normalize '--', '-', '—' to '' across scraped system data."""
    EMPTY_MARKERS = {"--", "-", "\u2014", "No address", "no address"}

    def _clean(val):
        if isinstance(val, str) and val.strip() in EMPTY_MARKERS:
            return ""
        return val

    def _clean_dict(d):
        if isinstance(d, dict):
            return {k: _clean_dict(v) for k, v in d.items()}
        if isinstance(d, list):
            return [_clean_dict(v) for v in d]
        if isinstance(d, str):
            return _clean(d)
        return d

    return _clean_dict(system_data)


# ══════════════════════════════════════════════════════════════════════
#  THREAD 1: MAIN COMPARISON (Parties + Carrier + Cargo + Compliance)
# ══════════════════════════════════════════════════════════════════════

def _compare_main_with_ai(system_data: dict, hbl_data: dict | list, mbl_data: dict,
                          tracking_results: dict) -> dict:
    """AI comparison for Parties, Carrier, Cargo, Compliance."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=cfg.GEMINI_API_KEY)
    model_name = cfg.GEMINI_MODEL_SMART

    # Extract ARRIVAL vessel from tracking (NOT loaded vessel)
    arrival_vessel = ""
    arrival_voyage = ""
    if tracking_results:
        first_track = next(iter(tracking_results.values()), {})
        arrival_vessel = first_track.get("arrival_vessel") or ""
        arrival_voyage = first_track.get("arrival_voyage") or ""
        if not arrival_vessel:
            log.warning("Tracking has no arrival_vessel — Vessel comparison will show ADDED")

    doc_vessel = arrival_vessel if arrival_vessel else ""
    doc_voyage = arrival_voyage if arrival_voyage else ""

    def _truncate_deep(obj, max_len=200):
        if isinstance(obj, str):
            return obj[:max_len] if len(obj) > max_len else obj
        if isinstance(obj, dict):
            return {k: _truncate_deep(v, max_len) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_truncate_deep(v, max_len) for v in obj]
        return obj

    parties_safe    = _truncate_deep(system_data.get("Parties", {}))
    carrier_safe    = _truncate_deep(system_data.get("Carrier", {}))
    cargo_safe      = _truncate_deep(system_data.get("Cargo", []))
    compliance_safe = _truncate_deep(system_data.get("Compliance", {}))
    hbl_safe        = _truncate_deep(hbl_data)
    mbl_safe        = _truncate_deep(mbl_data)
    parties_rules = """
═══ PARTY MATCHING PROCEDURE (FOLLOW THIS EXACTLY, STEP BY STEP) ═══

For EACH party (Shipper, Consignee, Notify_party), follow these steps IN ORDER:

STEP 1 — EMPTY CHECK:
  If Jordex party name is empty/null/"--"/"-" → status = "ADDED". STOP.

STEP 2 — NORMALIZE BOTH NAMES:
  - Strip these suffixes: B.V., BV, B.V, NV, N.V., LTD, LTD., PVT, PVT., LLC, INC, GMBH, SRL, S.A., CO., .nl, .com
  - Strip reference prefixes: "Consignee ref:", "Shipper ref:", any account codes like "P216342"
  - Strip content inside *asterisks* (e.g., "*027*" → removed) and "x," placeholders
  - Convert to UPPERCASE
  - Trim whitespace

STEP 3 — NAME MATCH TEST:
  Compare the normalized names. A name MATCHES if ANY of these are true:
  a) Exact match after normalization
  b) One name CONTAINS the other (e.g., "TUINMEUBELWERELD" matches "TUINMEUBELWERELD B.V.")
  c) The FIRST WORD matches AND the country matches (e.g., "ARASH" vs "ARASH RESHAD RASHID")
  d) Core company name matches ignoring legal suffixes (e.g., "CORNHOLE EUROPE WAREHOUSING" = "CORNHOLE EUROPE WAREHOUSING")

STEP 4 — COUNTRY CHECK:
  Extract country from both addresses. Treat "Netherlands" = "THE NETHERLANDS" = "NL".
  Treat "Turkey" = "TURKEY" = "TR". Allow all standard country abbreviations.

STEP 5 — FINAL DECISION:
  ✅ MATCH if: Name matches (Step 3) AND Country matches (Step 4).
     → CRITICAL: If Name and Country match, status MUST be "MATCH". You MUST NOT check street number, city, or other address details. Ignore them entirely!
  ❌ MISMATCH ONLY if: Companies are fundamentally different entities
     (e.g., "ABC Logistics" vs "XYZ Transport").

═══ EXAMPLES ═══
Jordex: "Cornhole Europe Warehousing B.V., Sikkel 34B, Heinenoord, Netherlands"
Document: "CORNHOLE EUROPE WAREHOUSING BV, DRIEBERGSESTRAATWEG 20, DOORN, THE NETHERLANDS"
→ Name: CORNHOLE EUROPE WAREHOUSING = CORNHOLE EUROPE WAREHOUSING ✅
→ Country: Netherlands = THE NETHERLANDS ✅
→ STATUS: MATCH (different street/city is irrelevant)

Jordex: "Tuinmeubelwereld.nl, Aston Martinlaan 36, Oud-Beijerland, Netherlands"
Document: "TUINMEUBELWERELD B.V., ASTON MARTINLAAN 36, OUD-BEIJERLAND, THE NETHERLANDS"
→ Name: TUINMEUBELWERELD = TUINMEUBELWERELD ✅ (strip .nl and B.V.)
→ Country: Netherlands = THE NETHERLANDS ✅
→ STATUS: MATCH

Jordex: "Ravi Foods *RAV*, x, Hyderabad, India"
Document: "RAVI FOODS PVT LTD, 7-4-112/1, MADHUBAN COLONY ROAD, HYDERABAD -500 077"
→ Name: RAVI FOODS = RAVI FOODS ✅ (strip *RAV* and PVT LTD)
→ Country: India = India ✅
→ STATUS: MATCH

Jordex: "CENTURY PACIFIC AGRICULTURAL VENTURES INC., MILLENNIUM INDUSTRIAL ECONOMIC ZONE, DAVAO, PHILIPPINES"
Document: "CENTURY PACIFIC AGRICULTURAL VENTURES INC., MILLENNIUM INDUSTRIAL ECONOMIC ZONE, PUROK LANSONG, BRGY.TAMBLER, GENERAL SANTOS, PHILIPPINES"
→ Name: CENTURY PACIFIC AGRICULTURAL VENTURES = CENTURY PACIFIC AGRICULTURAL VENTURES ✅
→ Country: PHILIPPINES = PHILIPPINES ✅
→ STATUS: MATCH (different city/region within same country is irrelevant)

Jordex: "ABC Logistics B.V., Rotterdam, Netherlands"
Document: "XYZ TRANSPORT LTD, ROTTERDAM, NETHERLANDS"
→ Name: ABC LOGISTICS ≠ XYZ TRANSPORT ❌
→ STATUS: MISMATCH (completely different companies)
"""
    prompt = f"""You are a logistics data comparator. Compare Jordex system data against extracted document data{parties_rules}.

JORDEX PARTIES:
{json.dumps(parties_safe, indent=2, ensure_ascii=True)}

JORDEX CARRIER:
{json.dumps(carrier_safe, indent=2, ensure_ascii=True)}

JORDEX CARGO:
{json.dumps(cargo_safe, indent=2, ensure_ascii=True)}

JORDEX COMPLIANCE:
{json.dumps(compliance_safe, indent=2, ensure_ascii=True)}

HBL EXTRACTED:
{json.dumps(hbl_safe, indent=2, ensure_ascii=True)}

MBL EXTRACTED:
{json.dumps(mbl_safe, indent=2, ensure_ascii=True)}

TRACKING ARRIVAL VESSEL: {doc_vessel}
TRACKING ARRIVAL VOYAGE: {doc_voyage}

RULES:
- STATUSES: "MATCH", "MISMATCH", "ADDED"
- EMPTY VALUES: "", null, "--", "-", "N.A", "N/A", "N.A." all mean EMPTY.
  - If BOTH jordex_value and document_value are EMPTY, status MUST be "MATCH".
  - If jordex_value is EMPTY but document_value HAS DATA (not empty), status MUST be "ADDED".
- CRITICAL DOCUMENT SELECTION RULE (HBL vs MBL):
  - CARRIER, MBL_Number, MBL_Type: Extract ONLY from "MBL EXTRACTED" section below. 
    The MBL carrier is "{mbl_safe.get('carrier_name', '') if isinstance(mbl_safe, dict) else ''}" with code "{mbl_safe.get('carrier_code', '') if isinstance(mbl_safe, dict) else ''}".
    The MBL reference is "{mbl_safe.get('reference_number', '') if isinstance(mbl_safe, dict) else ''}".
    The MBL bl_type is "{mbl_safe.get('bl_type', '') if isinstance(mbl_safe, dict) else ''}".
    DO NOT use HBL carrier (e.g. forwarder names like GREENX, SHIKHAR, FS CONTAINER LINE) for these fields.
  - HBL_Number, HBL_Type: ONLY from HBL EXTRACTED.
  - ALL OTHER FIELDS: HBL if available, else MBL.
  
  - TO BE CLEAR: Even when HBL exists, Carrier name and MBL number come from MBL. No exceptions.
- MULTIPLE HBLs RULE:
  - If "HBL EXTRACTED" contains multiple HBL documents (a list of objects), you MUST combine their reference numbers for the HBL_Number field.
  - If they share a prefix and only the last digits differ (e.g., HCMRTM85708-1, 85708-2, HCMRTM85708-3), abbreviate them using slashes: "HCMRTM85708-1/2/3/4".
  - Do this formatting precisely to keep the document_value short and readable.
- CARRIER MATCHING RULES:
  - You MUST match abbreviations to their full forms. Consider them a MATCH if they represent the same company.
  - Examples of MATCHES: "MSC" = "MEDITERRANEAN SHIPPING COMPANY", "CMA" = "CMA CGM", "OOCL" = "OOLU", "HAPAG" = "HAPAG-LLOYD", "COSCO" = "COSCO SHIPPING", "HMM" = "HYUNDAI MERCHANT MARINE", "ZIM" = "ZIM INTEGRATED SHIPPING".
  - Ignore suffixes like "S.A.", "B.V.", "LTD", "LLC".
  - MBL_Number: MUST include the carrier SCAC/code prefix to be a MATCH. If the document number has a carrier code prefix (e.g. "MAEU802277498") but the Jordex value is only the digits ("802277498") with no code, that is a MISMATCH, NOT a match — Jordex is missing the code and must be updated. Only treat as MATCH if both the code prefix and digits match (or, when the document number itself has no code prefix, if the digits match). BL types: ORIGINAL or SEA WAYBILL.
  - If MBL EXTRACTED indicates is_direct is true, then for HBL_Number and HBL_Type, set status to "MATCH" and document_value to "(Direct Shipment)".

- VESSEL_NAME CRITICAL RULE:
  - Compare Jordex vesselName ONLY against TRACKING ARRIVAL VESSEL provided above.
  - Do NOT use loaded_vessel, loaded_voyage, or any vessel from HBL/MBL documents.
  - The arrival vessel is the vessel that ARRIVES at the port of discharge (final ocean vessel).
  - In transshipment scenarios, loaded_vessel != arrival_vessel. Always use ARRIVAL vessel.
  - If TRACKING ARRIVAL VESSEL is empty, set document_value to "(No tracking data)" and status to "MATCH".
  - source must be "tracking" for Vessel_Name.
- CARGO: Match by Container_No. Qty/Weight/Volume: 1% tolerance. Normalize package types (CTN=Carton, PKG=Package).
  - MULTIPLE HBLs WITH SAME CONTAINER: If the SAME Container_No appears across multiple HBLs, you MUST SUM their Qty, Total_Gross_Weight, and Volume to determine the final document_value.
  - MISSING IN JORDEX: If a container exists in the applicable document but is NOT in JORDEX CARGO, include it with status="ADDED". CRITICAL: If an HBL exists (HBL EXTRACTED is not empty), ONLY use containers from the HBL and completely ignore MBL containers. If NO HBL exists, use MBL containers. NEVER mix HBL and MBL containers.
  - CONTAINER TYPE MATCHING: Be lenient. "40HQ" matches "40' high cube", "40GP" matches "40' container", "20GP" matches "20' container". As long as the base size (20/40/45) matches, consider it a MATCH. Do NOT output MISMATCH for standard vs high cube abbreviations.
- COMPLIANCE: Compare customs_agent. ALWAYS set document_value to "Jordex Customs and Compliance B.V." (even if it's not present in the document). If the jordex_value is empty or does not contain "JORDEX", set status to "ADDED".
- Keep jordex_value and document_value SHORT (max 80 chars) ONLY for non-party fields. Parties must show full address.

{{
  "Parties": [
    {{"field": "Shipper", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "MATCH/MISMATCH/ADDED"}},
    {{"field": "Consignee", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "..."}},
    {{"field": "Notify_party", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "..."}}
  ],
  "Carrier": [
    {{"field": "Carrier", "jordex_value": "...", "document_value": "...", "status": "...", "source": "MBL"}},
    {{"field": "Vessel_Name", "jordex_value": "...", "document_value": "...", "status": "...", "source": "tracking"}},
    {{"field": "MBL_Type", "jordex_value": "...", "document_value": "...", "status": "...", "source": "MBL"}},
    {{"field": "MBL_Number", "jordex_value": "...", "document_value": "...", "status": "...", "source": "MBL"}},
    {{"field": "HBL_Type", "jordex_value": "...", "document_value": "...", "status": "...", "source": "HBL"}},
    {{"field": "HBL_Number", "jordex_value": "...", "document_value": "...", "status": "...", "source": "HBL"}}
],
  "Cargo": [
    {{
      "container": "ABCD1234567",
      "fields": [
        {{"field": "Container_No", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Container_Type", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Qty", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Package_Type", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Total_Gross_Weight", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Volume", "jordex_value": "...", "document_value": "...", "status": "..."}},
        {{"field": "Goods_Description", "jordex_value": "...", "document_value": "...", "status": "..."}}
      ]
    }}
  ],
  "Compliance": [
    {{"field": "customs_agent", "jordex_value": "...", "document_value": "Jordex Customs and Compliance B.V.", "status": "MATCH/ADDED"}}
  ]
}}"""

    res = None
    for attempt in range(5):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    max_output_tokens=cfg.GEMINI_MAX_COMPARISON_TOKENS,
                    response_mime_type="application/json",
                ),
            )
            raw = response.text.strip() if response else ""
            # ── Log LLM call to DB (non-critical) ──────────────────
            try:
                from services.db import log_llm_call
                um = getattr(response, 'usage_metadata', None)
                log_llm_call(
                    oi_number="",
                    model=model_name,
                    call_type='comparison_main',
                    input_tokens=getattr(um, 'prompt_token_count', 0) or 0,
                    output_tokens=getattr(um, 'candidates_token_count', 0) or 0,
                    is_error=0,
                )
            except Exception:
                pass
            res = _safe_parse_json(raw)
            break
        except Exception as e:
            try:
                from services.db import log_llm_call
                log_llm_call(oi_number="", model=model_name,
                             call_type='comparison_main', is_error=1, error_msg=str(e)[:200])
            except Exception:
                pass
            log.warning("AI main comparison attempt %d failed: %s", attempt + 1, e)
            if attempt == 4:
                raise
            # Exponential backoff: 3s, 5s, 9s, 17s
            time.sleep(2 ** attempt + 2)

    if not res:
        res = {}
    for key in ["Parties", "Carrier", "Cargo", "Compliance"]:
        if key not in res:
            res[key] = []

    # Post-process Compliance to enforce exact logic
    compliance_list = res.get("Compliance", [])
    has_customs = False
    for comp in compliance_list:
        if comp.get("field") == "customs_agent":
            has_customs = True
            comp["document_value"] = "Jordex Customs and Compliance B.V."
            jv = str(comp.get("jordex_value") or "").upper().strip()
            if not jv or "JORDEX" not in jv or jv in ("--", "-"):
                comp["status"] = "ADDED"
            else:
                comp["status"] = "MATCH"
    
    if not has_customs:
        jv_dict = compliance_safe if isinstance(compliance_safe, dict) else {}
        jv = jv_dict.get("customs_agent", "")
        jv_upper = str(jv or "").upper().strip()
        status = "ADDED" if not jv_upper or "JORDEX" not in jv_upper or jv_upper in ("--", "-") else "MATCH"
        compliance_list.append({
            "field": "customs_agent",
            "jordex_value": jv,
            "document_value": "Jordex Customs and Compliance B.V.",
            "status": status
        })
    res["Compliance"] = compliance_list


    # ── POST-PROCESS: Force Carrier fields from MBL (AI sometimes uses HBL) ──
    carrier_list = res.get("Carrier", [])
    
    # Build MBL carrier values from actual MBL data
    mbl_carrier_name = (mbl_safe.get("carrier_name") or "").strip() if isinstance(mbl_safe, dict) else ""
    mbl_carrier_code = (mbl_safe.get("carrier_code") or "").strip() if isinstance(mbl_safe, dict) else ""
    mbl_ref = (mbl_safe.get("reference_number") or "").strip() if isinstance(mbl_safe, dict) else ""
    mbl_bl_type = (mbl_safe.get("bl_type") or "").strip() if isinstance(mbl_safe, dict) else ""
    
    # Map carrier name to Jordex dropdown code
    from services.extractor import CARRIER_NAME_TO_CODE
    mapped_code = None
    if mbl_carrier_name:
        for key, val in CARRIER_NAME_TO_CODE.items():
            if key.upper() in mbl_carrier_name.upper() or mbl_carrier_name.upper() in key.upper():
                mapped_code = val
                break
    
    for item in carrier_list:
        field = item.get("field", "")
        
        if field == "Carrier":
            # Force document_value from MBL carrier, with Jordex code
            doc_val = mapped_code or mbl_carrier_code or mbl_carrier_name
            if doc_val:
                item["document_value"] = doc_val
                item["source"] = "MBL"
                # Re-evaluate status
                jv = (item.get("jordex_value") or "").upper().strip()
                if not jv or jv in ("--", "-", ""):
                    item["status"] = "ADDED"
                else:
                    # Normalize both for comparison
                    jv_norm = re.sub(r'[^A-Z0-9]', '', jv)
                    dv_norm = re.sub(r'[^A-Z0-9]', '', doc_val.upper())
                    # Check if same carrier (abbreviation or full name match)
                    if jv_norm == dv_norm or jv_norm in dv_norm or dv_norm in jv_norm:
                        item["status"] = "MATCH"
                    else:
                        # Also check against all known aliases
                        jv_code = None
                        for key, val in CARRIER_NAME_TO_CODE.items():
                            if key.upper() in jv or jv in key.upper():
                                jv_code = val
                                break
                        if jv_code and jv_code == mapped_code:
                            item["status"] = "MATCH"
        
        elif field == "MBL_Number":
            if mbl_ref:
                item["document_value"] = mbl_ref
                item["source"] = "MBL"
                jv = (item.get("jordex_value") or "").upper().strip()
                mbl_ref_upper = mbl_ref.upper()
                if not jv or jv in ("--", "-", ""):
                    item["status"] = "ADDED"
                elif jv == mbl_ref_upper:
                    item["status"] = "MATCH"
                else:
                    # Split the doc MBL number into carrier SCAC/code prefix + digits,
                    # e.g. "MAEU802277498" -> code="MAEU", digits="802277498".
                    doc_code_match = re.match(r'^([A-Z]{2,4})(\d{4,})$', mbl_ref_upper)
                    if doc_code_match:
                        doc_code, doc_digits = doc_code_match.groups()
                        jv_code_match = re.match(r'^([A-Z]{2,4})(\d{4,})$', jv)
                        if jv_code_match:
                            jv_code, jv_digits = jv_code_match.groups()
                            item["status"] = "MATCH" if (jv_code == doc_code and jv_digits == doc_digits) else "MISMATCH"
                        else:
                            # Document has a carrier code prefix but Jordex value is digits-only
                            # (or otherwise lacks it) — Jordex needs to be updated WITH the code.
                            item["status"] = "MISMATCH"
                    elif mbl_ref_upper.endswith(jv) or jv.endswith(mbl_ref_upper):
                        item["status"] = "MATCH"
        
        elif field == "MBL_Type":
            if mbl_bl_type:
                item["document_value"] = mbl_bl_type
                item["source"] = "MBL"
                jv = (item.get("jordex_value") or "").upper().strip()
                if not jv or jv in ("--", "-", ""):
                    item["status"] = "ADDED"
                elif jv == mbl_bl_type.upper():
                    item["status"] = "MATCH"

        elif field == "Vessel_Name":
            # ALWAYS derive document_value from tracking arrival_vessel, NOT from HBL/MBL.
            # On MBLs the vessel in the document is the loaded vessel (departure port),
            # not necessarily the arrival vessel at POD (different in transshipment).
            if tracking_results:
                first_track = next(iter(tracking_results.values()), {})
                arr_vessel = (first_track.get("arrival_vessel") or "").strip()
                arr_voyage = (first_track.get("arrival_voyage") or "").strip()
                if arr_vessel:
                    dv = arr_vessel
                    if arr_voyage:
                        dv = f"{arr_vessel} {arr_voyage}"
                    item["document_value"] = dv
                    item["source"] = "tracking"
                    jv = re.sub(r'[^A-Z0-9]', '', (item.get("jordex_value") or "").upper())
                    dv_norm = re.sub(r'[^A-Z0-9]', '', arr_vessel.upper())
                    if not jv or jv in ("", "--", "-"):
                        item["status"] = "ADDED"
                    elif jv == dv_norm or jv in dv_norm or dv_norm in jv:
                        item["status"] = "MATCH"
                    else:
                        item["status"] = "MISMATCH"
                else:
                    item["document_value"] = "(No tracking data)"
                    item["status"] = "MATCH"
                    item["source"] = "tracking"
            else:
                item["document_value"] = "(No tracking data)"
                item["status"] = "MATCH"
                item["source"] = "tracking"
                    
    # Generic safeguard for all Carrier fields (like HBL_Number, HBL_Type)
    # If jordex_value is empty but we have a valid document_value, it must be "ADDED"
    for item in carrier_list:
        jv = (item.get("jordex_value") or "")
        jv_str = str(jv).upper().strip()
        dv = (item.get("document_value") or "")
        dv_str = str(dv).upper().strip()
        
        if not jv_str or jv_str in ("--", "-", "NULL", "NONE"):
            if dv_str and dv_str not in ("--", "-", "NULL", "NONE", "(DIRECT SHIPMENT)"):
                # Always enforce "ADDED" for newly found data
                item["status"] = "ADDED"
    
    res["Carrier"] = carrier_list

    log.info("Main comparison completed (Parties/Carrier/Cargo/Compliance)")
    return res


# ══════════════════════════════════════════════════════════════════════
#  THREAD 2: ROUTING COMPARISON (per container)
# ══════════════════════════════════════════════════════════════════════

def _postprocess_routing_voyages(parsed: dict, track: dict, lane: dict) -> dict:
    """
    Deterministic post-processing: enforce voyage fields from tracking data.
    Called after AI comparison returns, fixes any AI mistakes on voyage fields.
    
    Args:
        parsed: AI comparison result for one container
        track: tracking result dict (from carrier tracking)
        lane: Jordex scraped routing lane dict
    
    Returns:
        parsed dict with corrected voyage fields
    """
    if not parsed or not track:
        return parsed

    fields = parsed.get("fields", [])
    transshipments_ai = parsed.get("transshipments", [])
    
    is_direct = track.get("direct", True)
    loaded_voyage = (track.get("loaded_voyage") or "").strip()
    arrival_voyage = (track.get("arrival_voyage") or "").strip()
    
    # Jordex scraped values
    jdx_voyage = (lane.get("voyage") or "").strip()
    jdx_arrival_voyage = (lane.get("arrival_voyage") or "").strip()

    def _norm(v):
        return (v or "").strip().upper()

    def _status(jv, dv):
        j = _norm(jv)
        d = _norm(dv)
        empty_vals = ("", "--", "-", "N.A", "N/A", "N.A.")
        if j in empty_vals and d in empty_vals:
            return "MATCH"
        if j in empty_vals:
            return "ADDED" if d not in empty_vals else "MATCH"
        if d in empty_vals:
            return "MATCH"
        if j == d:
            return "MATCH"
        return "MISMATCH"

    # ── Fix Voyage field ──
    # For direct: compare against arrival_voyage (single voyage on the route)
    # For transshipment: compare against loaded_voyage (first vessel's voyage)
    voyage_doc = arrival_voyage if is_direct else loaded_voyage
    
    voyage_found = False
    for f in fields:
        if f.get("field") == "Voyage":
            f["jordex_value"] = jdx_voyage
            f["document_value"] = voyage_doc
            f["status"] = _status(jdx_voyage, voyage_doc)
            voyage_found = True
            break
    
    if not voyage_found and voyage_doc:
        fields.append({
            "field": "Voyage",
            "jordex_value": jdx_voyage,
            "document_value": voyage_doc,
            "status": _status(jdx_voyage, voyage_doc),
        })


    # ── Fix Transshipment_Voyage fields ──
    tracking_ts = track.get("transshipments") or []
    jdx_ts = lane.get("transshipments") or []
    
    if tracking_ts:
        # Ensure we have enough transshipment entries in the AI output
        # Group AI transshipment fields by sets of 3-4 (Port/ETA/ETD/Voyage per TS)
        ts_field_names = {"Transshipment_Port", "Transshipment_ETA", 
                          "Transshipment_ETD", "Transshipment_Voyage"}
        
        for i, t_ts in enumerate(tracking_ts):
            voyage_out = (t_ts.get("voyage_out") or "").strip()
            
            # Get Jordex transit voyage (if scraped)
            jdx_ts_voyage = ""
            if i < len(jdx_ts):
                jdx_ts_voyage = (jdx_ts[i].get("voyage") or "").strip()
            
            if not voyage_out:
                continue
            
            # Check if Transshipment_Voyage already exists in AI output
            # For single transshipment, field name is just "Transshipment_Voyage"
            # For multi, could be "Transshipment_Voyage_1", etc.
            ts_voy_exists = False
            for ts_f in transshipments_ai:
                if ts_f.get("field") in ("Transshipment_Voyage", f"Transshipment_Voyage_{i+1}"):
                    ts_f["jordex_value"] = jdx_ts_voyage
                    ts_f["document_value"] = voyage_out
                    ts_f["status"] = _status(jdx_ts_voyage, voyage_out)
                    ts_voy_exists = True
                    break
            
            if not ts_voy_exists:
                transshipments_ai.append({
                    "field": "Transshipment_Voyage",
                    "jordex_value": jdx_ts_voyage,
                    "document_value": voyage_out,
                    "status": _status(jdx_ts_voyage, voyage_out),
                })
    
    parsed["fields"] = fields
    parsed["transshipments"] = transshipments_ai
    return parsed


# ── Fallback offset when tracking gives a place but no date ──
_CARRIAGE_FALLBACK_DAYS = 3

_EMPTY_VALUES = ("", "--", "-", "N.A", "N/A", "N.A.", "NULL", "NONE")


def _parse_track_date(date_str: str):
    """Parse a tracking date string (DD-MM-YYYY, occasionally YYYY-MM-DD). Returns datetime or None."""
    if not date_str or not isinstance(date_str, str):
        return None
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


def _postprocess_routing_carriage(parsed: dict, track: dict, lane: dict,
                                   needs_pre: bool, needs_on: bool,
                                   hbl_por: str, hbl_pdl: str) -> dict:
    """
    Validity check + fallback fill for Pre-Carriage / On-Carriage fields.

    This does NOT blindly overwrite the AI's answer (unlike _postprocess_routing_voyages).
    It only:
      1. VALIDITY CHECK — if the AI already produced a non-empty document_value, leave it as-is.
      2. FALLBACK SET — if the field is missing entirely, or the AI left document_value empty/
         invalid, fill it deterministically from tracking data, then HBL place, then a computed
         date offset (ETD-3d for pre-carriage, ETA+3d for on-carriage) as a last resort.

    Tracking schema (tracking/tracking.py):
      pre_carriage:        [{"receipt_place": ..., "departure_date": "DD-MM-YYYY", ...}]
      carrier_on_carriage: [{"arrival_place": ..., "arrival_date": "DD-MM-YYYY", ...}]
    """
    if not parsed or not (needs_pre or needs_on):
        return parsed
    fields = parsed.get("fields", [])

    def _norm(v):
        return (v or "").strip().upper()

    def _valid(v):
        return bool(v) and _norm(v) not in _EMPTY_VALUES

    def _status(jv, dv):
        j, d = _norm(jv), _norm(dv)
        if j in _EMPTY_VALUES and d in _EMPTY_VALUES:
            return "MATCH"
        if j in _EMPTY_VALUES:
            return "ADDED" if d not in _EMPTY_VALUES else "MATCH"
        if d in _EMPTY_VALUES:
            return "MATCH"
        return "MATCH" if j == d else "MISMATCH"

    def _find(name):
        return next((f for f in fields if f.get("field") == name), None)

    def _ensure(name, jordex_value, fallback_document_value):
        f = _find(name)
        if f is None:
            # AI omitted the field entirely — only add it if we have a real fallback value
            if _valid(fallback_document_value):
                fields.append({
                    "field": name,
                    "jordex_value": jordex_value or "",
                    "document_value": fallback_document_value,
                    "status": _status(jordex_value, fallback_document_value),
                })
            return
        # AI produced the field — validity check: keep it unless it's empty/invalid
        if not _valid(f.get("document_value")) and _valid(fallback_document_value):
            f["document_value"] = fallback_document_value
            if not _valid(f.get("jordex_value")):
                f["jordex_value"] = jordex_value or f.get("jordex_value", "")
            f["status"] = _status(f.get("jordex_value"), fallback_document_value)

    # ── PRE-CARRIAGE ──
    if needs_pre:
        track_pre_list = track.get("pre_carriage") or []
        track_pre = track_pre_list[0] if track_pre_list else {}
        jdx_pre = lane.get("pre_carriage") or {}

        pre_place_fallback = (track_pre.get("receipt_place") or "").strip() or (hbl_por or "")
        pre_date_fallback = (track_pre.get("departure_date") or "").strip()
        if not pre_date_fallback:
            etd_dt = _parse_track_date(track.get("etd"))
            if etd_dt:
                pre_date_fallback = (etd_dt - timedelta(days=_CARRIAGE_FALLBACK_DAYS)).strftime("%d-%m-%Y")
                log.info("Pre-Carriage date fallback: ETD - %dd = %s",
                         _CARRIAGE_FALLBACK_DAYS, pre_date_fallback)

        _ensure("Pre_Carriage_Place", (jdx_pre.get("place") or "").strip(), pre_place_fallback)
        _ensure("Pre_Carriage_Date", (jdx_pre.get("date") or "").strip(), pre_date_fallback)

    # ── ON-CARRIAGE ──
    if needs_on:
        track_oc_list = track.get("carrier_on_carriage") or []
        track_oc = track_oc_list[0] if track_oc_list else {}
        jdx_oc = lane.get("on_carriage") or {}

        oc_place_fallback = (track_oc.get("arrival_place") or "").strip() or (hbl_pdl or "")
        oc_date_fallback = (track_oc.get("arrival_date") or "").strip()
        if not oc_date_fallback:
            eta_dt = _parse_track_date(track.get("eta"))
            if eta_dt:
                oc_date_fallback = (eta_dt + timedelta(days=_CARRIAGE_FALLBACK_DAYS)).strftime("%d-%m-%Y")
                log.info("On-Carriage date fallback: ETA + %dd = %s",
                         _CARRIAGE_FALLBACK_DAYS, oc_date_fallback)

        _ensure("Carrier_On_Carriage_Place", (jdx_oc.get("place") or "").strip(), oc_place_fallback)
        _ensure("Carrier_On_Carriage_Date", (jdx_oc.get("date") or "").strip(), oc_date_fallback)

    parsed["fields"] = fields
    return parsed


def _compare_routing_with_ai(system_data: dict, tracking_results: dict, hbl_data: dict | list) -> list:
    """AI routing comparison per container with transits/on-carriage support."""
    routing_system = system_data.get("Routing", {})
    routing_containers = routing_system.get("containers", []) if isinstance(routing_system, dict) else []

    if not tracking_results:
        log.warning("Routing comparison skipped: tracking_results empty.")
        return []


    # If Jordex has no routing containers, create dummy containers based on tracking results
    # so that the AI can output "ADDED" for all fields.
    if not routing_containers:
        routing_containers = [{"container_no": cno, "lane": {}} for cno in tracking_results.keys()]

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=cfg.GEMINI_API_KEY)
        model_name = cfg.GEMINI_MODEL_SMART

        all_routing = []

        # Extract HBL data for routing comparison
        hbl = hbl_data[0] if isinstance(hbl_data, list) and len(hbl_data) > 0 else (hbl_data if isinstance(hbl_data, dict) else {})
        hbl_pol = (hbl.get("port_of_loading") or "").strip().upper()
        hbl_por = (hbl.get("place_of_receipt") or "").strip().upper()
        hbl_pod = (hbl.get("port_of_discharge") or "").strip().upper()
        hbl_pdl = (hbl.get("place_of_delivery") or "").strip().upper()

        for rc in routing_containers:
            cno = rc.get("container_no", "")
            lane = rc.get("lane", {})

            track = tracking_results.get(cno) if cno else None
            if not track and tracking_results:
                track = next(iter(tracking_results.values()), {})
            if not track:
                continue

            track_clean = {k: v for k, v in track.items() if k not in ('all_events', 'events')}

            has_on_carriage = bool(track.get("carrier_on_carriage"))
            terminal_rule = (
                "SKIP Terminal entirely - do NOT include it, because carrier_on_carriage exists."
                if has_on_carriage else
                "Compare Jordex Destination_Terminal vs tracking pod_terminal. CRITICAL: If tracking has a pod_terminal, you MUST output it as the document_value. Do not leave it empty!"
            )

            # ── Determine whether Pre-/On-Carriage apply ──
            # Tracking carriage data is the PRIMARY signal; HBL place mismatch is secondary.
            # When HBL places are empty, tracking data alone should trigger carriage.
            def norm_loc(s):
                import re
                return re.sub(r'[\s,\.-]', '', s).upper() if s else ""
                
            skip_pre = bool(hbl_por) and bool(hbl_pol) and norm_loc(hbl_por) == norm_loc(hbl_pol)
            skip_on  = bool(hbl_pdl) and bool(hbl_pod) and norm_loc(hbl_pdl) == norm_loc(hbl_pod)
            track_has_pre = bool(track.get("pre_carriage"))
            track_has_on  = bool(track.get("carrier_on_carriage"))
            hbl_pre_mismatch = bool(hbl_por) and bool(hbl_pol) and norm_loc(hbl_por) != norm_loc(hbl_pol)
            hbl_on_mismatch  = bool(hbl_pdl) and bool(hbl_pod) and norm_loc(hbl_pdl) != norm_loc(hbl_pod)
            needs_pre = (track_has_pre or hbl_pre_mismatch) and not skip_pre
            needs_on  = (track_has_on  or hbl_on_mismatch)  and not skip_on

            if skip_pre:
                pre_carriage_rule = "SKIP Pre-Carriage entirely - do NOT include it, because Place of Receipt matches Port of Loading."
            elif needs_pre:
                pre_carriage_rule = (
                    "REQUIRED: You MUST include Pre_Carriage_Place and Pre_Carriage_Date in the fields array "
                    "(see schema below — they are NOT optional here). "
                    f"If tracking has pre_carriage, use that. If tracking DOES NOT have pre_carriage, use '{hbl_por}' as the document_value for Pre_Carriage_Place."
                )
            else:
                pre_carriage_rule = "No Pre-Carriage signal detected — omit Pre_Carriage_Place/Date from fields."

            if skip_on:
                on_carriage_rule = "SKIP On-Carriage entirely - do NOT include it, because Place of Delivery matches Port of Discharge."
            elif needs_on:
                on_carriage_rule = (
                    "REQUIRED: You MUST include Carrier_On_Carriage_Place and Carrier_On_Carriage_Date in the fields array "
                    "(see schema below — they are NOT optional here). "
                    f"If tracking has carrier_on_carriage, use that. If tracking DOES NOT have carrier_on_carriage, use '{hbl_pdl}' as the document_value for Carrier_On_Carriage_Place."
                )
            else:
                on_carriage_rule = "No On-Carriage signal detected — omit Carrier_On_Carriage_Place/Date from fields."

            # Build a concrete schema anchor for these fields ONLY when applicable —
            # this is what makes the LLM actually emit them (free-text rules alone are
            # unreliable in strict JSON mode without a matching example key).
            extra_field_examples = []
            if needs_pre:
                extra_field_examples.append('{"field": "Pre_Carriage_Place", "jordex_value": "...", "document_value": "...", "status": "..."}')
                extra_field_examples.append('{"field": "Pre_Carriage_Date", "jordex_value": "...", "document_value": "...", "status": "..."}')
            if needs_on:
                extra_field_examples.append('{"field": "Carrier_On_Carriage_Place", "jordex_value": "...", "document_value": "...", "status": "..."}')
                extra_field_examples.append('{"field": "Carrier_On_Carriage_Date", "jordex_value": "...", "document_value": "...", "status": "..."}')
            extra_fields_json = (",\n    " + ",\n    ".join(extra_field_examples)) if extra_field_examples else ""

            prompt = f"""Compare Jordex routing for container {cno or 'UNKNOWN'} against carrier tracking.

JORDEX ROUTING:
{json.dumps(lane, indent=2, ensure_ascii=True)}

TRACKING:
{json.dumps(track_clean, indent=2, default=str, ensure_ascii=True)}

HBL ROUTING REFERENCE:
  Place of Receipt: {hbl_por}
  Port of Loading: {hbl_pol}
  Port of Discharge: {hbl_pod}
  Place of Delivery: {hbl_pdl}

RULES:
- STATUSES: "MATCH", "MISMATCH", "ADDED"
- EMPTY VALUES: "", null, "--", "-", "N.A", "N/A", "N.A." all mean EMPTY.
  - If BOTH jordex_value and document_value are EMPTY, status MUST be "MATCH".
  - If jordex_value is EMPTY but tracking HAS DATA (not empty), status MUST be "ADDED".
  - If jordex_value HAS DATA but tracking is EMPTY, status MUST be "MATCH".
- Dates must match exactly. Port names: same city = MATCH even if format differs.
- Departure: departure_update or departure_original vs tracking etd
- Arrival: arrival_update or arrival_original vs tracking eta
- Port_of_Loading vs tracking pol
- Port_of_Discharge vs tracking pod
- PORT OVERRIDE: If you see "Antwrep" or "Antwerp" in Jordex routing or tracking, explicitly output "Antwerpen" for Port of Loading / Discharge.
- VOYAGE RULE:
  - If tracking has NO transshipments (direct=true): Compare Jordex Origin voyage against tracking arrival_voyage (field: "Voyage").
  - If tracking HAS transshipments (direct=false): Compare Jordex Origin voyage against tracking loaded_voyage (field: "Voyage").
- Terminal: {terminal_rule}

TRANSITS: If tracking has transshipments, you MUST output them inside a separate "transshipments" array (NOT inside "fields" and NOT inside "transits"). Use this exact format per transshipment WITHOUT any port name suffix:
  {{"field": "Transshipment_Port", "jordex_value": "...", "document_value": "...", "status": "..."}}
  {{"field": "Transshipment_ETA", "jordex_value": "...", "document_value": "...", "status": "..."}}
  {{"field": "Transshipment_ETD", "jordex_value": "...", "document_value": "...", "status": "..."}}
  {{"field": "Transshipment_Voyage", "jordex_value": "...", "document_value": "...", "status": "..."}}
  The Transshipment_Voyage document_value = tracking transshipments[i].voyage_out (the departing vessel's voyage code at the transshipment port).
  The jordex_value = the transit row's voyage value from Jordex routing (if any).

DATE FORMAT RULE: If a jordex_value contains a time (e.g., '08-07-26 13:55' or '2026-07-08 13:55') but the document_value only contains the date (e.g., '08-07-26' or '2026-07-08'), you MUST consider it a MATCH as long as the dates match. Do not output a mismatch purely because of the time difference.

══════════════════════════════════════════════════════════
 PRE-CARRIAGE & ON-CARRIAGE — STRICT RULES (MUST FOLLOW)
══════════════════════════════════════════════════════════
These rules are ABSOLUTE. Even if tracking JSON contains pre_carriage or carrier_on_carriage arrays, you MUST obey the SKIP/REQUIRED instruction below. The code has already evaluated whether carriage legs are needed — do NOT override.

**PRE-CARRIAGE:**

Pre-Carriage logic (do NOT override the instruction above, this is for understanding only):
 - If Place of Receipt is empty/blank/missing → NO pre-carriage. SKIP.
 - If Place of Receipt and Port of Loading are the SAME city → SKIP. Same city means same place even with spelling differences (Ennore=Chennai, Jodpur=Jodhpur, Mundra Port=Mundra, Madras=Chennai, Nhava Sheva=Mumbai).
 - If tracking has pre_carriage but its receipt_place is the same city as POL → SKIP. The pickup point IS the port.
 - Only include pre-carriage when POR and POL are genuinely DIFFERENT cities (e.g. Jodhpur→Mundra, Delhi→Nhava Sheva, Jaipur→Chennai).
 - NEVER output Pre_Carriage fields when the instruction says SKIP.

**ON-CARRIAGE:**

On-Carriage logic (do NOT override the instruction above, this is for understanding only):
 - If Place of Delivery is empty/blank/missing → NO on-carriage. SKIP.
 - If Place of Delivery and Port of Discharge are the SAME city → SKIP. This is the MOST COMMON ERROR: e.g. POD=Rotterdam + PDL=Rotterdam → NO on-carriage. Do NOT output Rotterdam as on-carriage destination.
 - Same city includes spelling variants: Antwerp=Antwerpen, Rotterdam=Rtdam, Hamburg=Hamborg, Felixstowe=Felixtowe.
 - If tracking has carrier_on_carriage but its arrival_place is the same city as POD → SKIP.
 - Only include on-carriage when PDL and POD are genuinely DIFFERENT cities (e.g. Rotterdam→Tilburg, Antwerpen→Gent, Felixstowe→Birmingham).
 - NEVER output Carrier_On_Carriage fields when the instruction says SKIP.
══════════════════════════════════════════════════════════

Return ONLY valid JSON object. Keep values short.

{{
  "container": "{cno or 'UNKNOWN'}",
  "fields": [
    {{"field": "Departure", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Arrival", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Port_of_Loading", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Port_of_Discharge", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Voyage", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Destination_Terminal", "jordex_value": "...", "document_value": "...", "status": "..."}}{extra_fields_json}
  ],
  "transshipments": [
    {{"field": "Transshipment_Port", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Transshipment_ETA", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Transshipment_ETD", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Transshipment_Voyage", "jordex_value": "...", "document_value": "...", "status": "..."}}
  ]
}}"""

            parsed = None
            for attempt in range(5):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.1,
                            max_output_tokens=cfg.GEMINI_MAX_COMPARISON_TOKENS,
                            response_mime_type="application/json",
                        ),
                    )
                    raw = resp.text.strip() if resp else ""
                    # ── Log LLM call to DB (non-critical) ──────────────────
                    try:
                        from services.db import log_llm_call as _log_llm
                        _um = getattr(resp, 'usage_metadata', None)
                        _log_llm(
                            oi_number="",
                            model=model_name,
                            call_type='comparison_routing',
                            input_tokens=getattr(_um, 'prompt_token_count', 0) or 0,
                            output_tokens=getattr(_um, 'candidates_token_count', 0) or 0,
                            is_error=0,
                        )
                    except Exception:
                        pass
                    parsed = _safe_parse_json(raw)
                    break
                except Exception as e:
                    try:
                        from services.db import log_llm_call as _log_llm
                        _log_llm(oi_number="", model=model_name,
                                 call_type='comparison_routing', is_error=1, error_msg=str(e)[:200])
                    except Exception:
                        pass
                    log.warning("AI routing attempt %d failed for %s: %s", attempt + 1, cno, e)
                    if attempt == 4:
                        break
                    # Exponential backoff: 3s, 5s, 9s, 17s
                    time.sleep(2 ** attempt + 2)
            
            if parsed:
                # Deterministic post-processing: fix voyage fields
                parsed = _postprocess_routing_voyages(parsed, track, lane)
                # Validity check + fallback fill for Pre-Carriage / On-Carriage
                parsed = _postprocess_routing_carriage(parsed, track, lane, needs_pre, needs_on, hbl_por, hbl_pdl)
                all_routing.append(parsed)
            else:
                log.warning("AI routing completely failed for %s after 3 attempts.", cno)
                all_routing.append({"container": cno or "UNKNOWN", "fields": []})

            time.sleep(1)

        log.info("Routing comparison completed for %d container(s)", len(all_routing))
        return all_routing

    except Exception as e:
        log.error("AI routing comparison failed: %s", e)
        return []


# ══════════════════════════════════════════════════════════════════════
#  ORCHESTRATOR: runs main + routing in PARALLEL, merges results
# ══════════════════════════════════════════════════════════════════════

def compare_with_ai(system_data: dict, hbl_data: dict | list, mbl_data: dict,
                    tracking_results: dict) -> dict:
    """
    Entry point for AI comparison.

    compare_with_ai() ← orchestrator
        ├── Thread 1: _compare_main_with_ai()    (Parties + Carrier + Cargo + Compliance)
        └── Thread 2: _compare_routing_with_ai()  (Routing per container)
        → merge results → mismatch_count → return final comparison
    """
    try:
        if not cfg.GEMINI_API_KEY:
            log.warning("No GEMINI_API_KEY — cannot run AI comparison")
            return {"error": "Missing GEMINI_API_KEY"}

        main_result = {}
        routing_result = []

        with ThreadPoolExecutor(max_workers=2) as executor:
            future_main = executor.submit(
                _compare_main_with_ai, system_data, hbl_data, mbl_data, tracking_results
            )
            future_routing = executor.submit(
                _compare_routing_with_ai, system_data, tracking_results, hbl_data
            )

            try:
                main_result = future_main.result(timeout=120)
            except Exception as e:
                log.error("Main comparison thread failed: %s", e)
                main_result = {"Parties": [], "Carrier": [], "Cargo": [], "Compliance": []}

            try:
                routing_result = future_routing.result(timeout=120)
            except Exception as e:
                log.error("Routing comparison thread failed: %s", e)
                routing_result = []

        # Merge
        result = main_result
        result["Routing"] = routing_result

        # ── ROUTING RETRY: if routing came back empty but tracking IS available,
        # it means routing failed with a transient error (e.g. 503) while main
        # was retrying. Re-run routing now that main has finished.
        if not routing_result and tracking_results:
            log.info("Routing returned empty despite tracking data — retrying routing now...")
            time.sleep(3)  # brief back-off before retry
            try:
                routing_retry = _compare_routing_with_ai(system_data, tracking_results, hbl_data)
                if routing_retry:
                    log.info("Routing RETRY succeeded: %d container(s)", len(routing_retry))
                    result["Routing"] = routing_retry
                else:
                    log.warning("Routing retry also returned empty.")
            except Exception as re_err:
                log.error("Routing retry failed: %s", re_err)

        # Generic Post-Processing: Force "ADDED" if jordex is empty and document has data
        for section in ["Parties", "Carrier", "Cargo", "Compliance", "Routing"]:
            for item in result.get(section, []):
                if isinstance(item, dict) and "fields" in item:
                    for f in item["fields"]:
                        jv = str(f.get("jordex_value") or "").upper().strip()
                        dv = str(f.get("document_value") or "").upper().strip()
                        if not jv or jv in ("--", "-", "NULL", "NONE"):
                            if dv and dv not in ("--", "-", "NULL", "NONE", "(DIRECT SHIPMENT)", "(NO TRACKING DATA)"):
                                f["status"] = "ADDED"
                        elif jv and jv not in ("--", "-", "NULL", "NONE"):
                            if not dv or dv in ("--", "-", "NULL", "NONE", "(DIRECT SHIPMENT)", "(NO TRACKING DATA)"):
                                f["status"] = "MATCH"
                elif isinstance(item, dict):
                    jv = str(item.get("jordex_value") or "").upper().strip()
                    dv = str(item.get("document_value") or "").upper().strip()
                    if not jv or jv in ("--", "-", "NULL", "NONE"):
                        if dv and dv not in ("--", "-", "NULL", "NONE", "(DIRECT SHIPMENT)", "(NO TRACKING DATA)"):
                            item["status"] = "ADDED"
                    elif jv and jv not in ("--", "-", "NULL", "NONE"):
                        if not dv or dv in ("--", "-", "NULL", "NONE", "(DIRECT SHIPMENT)", "(NO TRACKING DATA)"):
                            item["status"] = "MATCH"

        # Count mismatches
        mismatch_count = 0
        for section in ["Parties", "Carrier", "Cargo", "Compliance", "Routing"]:
            for item in result.get(section, []):
                if isinstance(item, dict) and "fields" in item:
                    for f in item["fields"]:
                        if f.get("status") in ("MISMATCH", "ADDED", "UPDATED"):
                            mismatch_count += 1
                elif isinstance(item, dict) and item.get("status") in ("MISMATCH", "ADDED", "UPDATED"):
                    mismatch_count += 1

        result["mismatch_count"] = mismatch_count
        result["scraped_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

        # is_oocl flag (manual carriers that skip tracking)
        jdx_carrier = system_data.get("Carrier", {}).get("carrier", "")
        doc_carrier = mbl_data.get("carrier_name", "") or mbl_data.get("carrier_code", "")

        def _norm_carr(c):
            return re.sub(r'[^A-Z]', '', str(c).upper().replace("COMPANY", "").replace("LINE", "").replace("LTD", ""))

        is_manual = (
            _norm_carr(jdx_carrier) in ["OOCL", "CMACGM", "CMA"]
            or _norm_carr(doc_carrier) in ["OOCL", "CMACGM", "CMA"]
        )
        result["is_oocl"] = is_manual
        result["is_direct"] = bool(mbl_data.get("is_direct", False))

        log.info("AI comparison completed: %d mismatches", mismatch_count)
        return result

    except Exception as e:
        log.error("AI comparison failed: %s", e)
        return {"error": str(e)}