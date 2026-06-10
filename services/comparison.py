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

    prompt = f"""You are a logistics data comparator. Compare Jordex system data against extracted document data.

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
- EMPTY VALUES: "", null, "--", "-" all mean EMPTY. If jordex_value is empty and document has data, status = "ADDED".
- PARTIES:
  - ALWAYS show the FULL address (including name, street, city, country) for both jordex_value and document_value. Do not abbreviate it.
  - If jordex party name is empty BUT address_book_full exists, use address_book_full as jordex_value and append "(from Address Book)" to it.
  - CRITICAL: Even if address_book matches document, status is still "ADDED" because the Jordex field itself is empty and needs filling.
  - MATCH only when the actual Jordex party field (not address_book) has data matching document.
  - MATCH if company name + country match (allow abbreviations).
  - MISMATCH only if entities are factually different companies or different cities/countries.
- CRITICAL DOCUMENT SELECTION RULE (HBL vs MBL):
  - If "HBL EXTRACTED" contains data (i.e. it is not empty {{}} or []), you MUST use the HBL data for ALL comparisons (Parties, Cargo, Compliance, Weights, Volumes). You may ONLY use MBL EXTRACTED to validate the MBL_Number or Carrier.
  - If "HBL EXTRACTED" is completely empty (i.e. it IS a Direct Shipment), then you MUST use the MBL EXTRACTED data for all comparisons.
- MULTIPLE HBLs RULE:
  - If "HBL EXTRACTED" contains multiple HBL documents (a list of objects), you MUST combine their reference numbers for the HBL_Number field.
  - If they share a prefix and only the last digits differ (e.g., HCMRTM85708-1, 85708-2, HCMRTM85708-3), abbreviate them using slashes: "HCMRTM85708-1/2/3/4".
  - Do this formatting precisely to keep the document_value short and readable.
- CARRIER: Alias mapping (OOCL=OOLU, CMA=CMA CGM, HAPAG-LLOYD=HAPAG LLOYD). MBL_Number: suffix match = MATCH. BL types: ORIGINAL or SEA WAYBILL.
  - If MBL EXTRACTED indicates is_direct is true, then for HBL_Number and HBL_Type, set status to "MATCH" and document_value to "(Direct Shipment)".
- VESSEL_NAME CRITICAL RULE:
  - Compare Jordex vesselName ONLY against TRACKING ARRIVAL VESSEL provided above.
  - Do NOT use loaded_vessel, loaded_voyage, or any vessel from HBL/MBL documents.
  - The arrival vessel is the vessel that ARRIVES at the port of discharge (final ocean vessel).
  - In transshipment scenarios, loaded_vessel != arrival_vessel. Always use ARRIVAL vessel.
  - If TRACKING ARRIVAL VESSEL is empty, set document_value to "(No tracking data)" and status to "MATCH".
  - source must be "tracking" for Vessel_Name.
- CARGO: Match by Container_No. Qty/Weight/Volume: 1% tolerance. Normalize package types (CTN=Carton, PKG=Package).
- COMPLIANCE: Compare customs_agent. ALWAYS set document_value to "Jordex Customs and Compliance B.V." (even if it's not present in the document). If the jordex_value is empty or does not contain "JORDEX", set status to "ADDED".
- Keep jordex_value and document_value SHORT (max 80 chars) ONLY for non-party fields. Parties must show full address.

{{
  "Parties": [
    {{"field": "Shipper", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "MATCH/MISMATCH/ADDED"}},
    {{"field": "Consignee", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "..."}},
    {{"field": "Notify_party", "jordex_value": "SHORT", "document_value": "SHORT", "address_book_value": "", "status": "..."}}
  ],
  "Carrier": [
    {{"field": "Carrier", "jordex_value": "...", "document_value": "...", "status": "...", "source": "document"}},
    {{"field": "Vessel_Name", "jordex_value": "...", "document_value": "{doc_vessel or '(No tracking data)'}", "status": "...", "source": "tracking"}},
    {{"field": "MBL_Type", "jordex_value": "...", "document_value": "...", "status": "...", "source": "document"}},
    {{"field": "MBL_Number", "jordex_value": "...", "document_value": "...", "status": "...", "source": "document"}},
    {{"field": "HBL_Type", "jordex_value": "...", "document_value": "...", "status": "...", "source": "document"}},
    {{"field": "HBL_Number", "jordex_value": "...", "document_value": "...", "status": "...", "source": "document"}}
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
    for attempt in range(3):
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
            res = _safe_parse_json(raw)
            break
        except Exception as e:
            log.warning("AI main comparison attempt %d failed: %s", attempt + 1, e)
            if attempt == 2:
                raise
            time.sleep(2)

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

    log.info("Main comparison completed (Parties/Carrier/Cargo/Compliance)")
    return res


# ══════════════════════════════════════════════════════════════════════
#  THREAD 2: ROUTING COMPARISON (per container)
# ══════════════════════════════════════════════════════════════════════

def _compare_routing_with_ai(system_data: dict, tracking_results: dict) -> list:
    """AI routing comparison per container with transits/on-carriage support."""
    routing_system = system_data.get("Routing", {})
    routing_containers = routing_system.get("containers", []) if isinstance(routing_system, dict) else []

    if not routing_containers or not tracking_results:
        log.warning("Routing comparison skipped: tracking_results empty or no routing containers.")
        return []

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=cfg.GEMINI_API_KEY)
        model_name = cfg.GEMINI_MODEL_SMART

        all_routing = []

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
                "Compare Jordex terminal vs tracking pod_terminal."
            )

            prompt = f"""Compare Jordex routing for container {cno or 'UNKNOWN'} against carrier tracking.

JORDEX ROUTING:
{json.dumps(lane, indent=2, ensure_ascii=True)}

TRACKING:
{json.dumps(track_clean, indent=2, default=str, ensure_ascii=True)}

RULES:
- STATUSES: "MATCH", "MISMATCH", "ADDED"
- EMPTY: "", null, "--" all mean empty. Empty jordex + tracking has data = "ADDED".
- Dates must match exactly. Port names: same city = MATCH even if format differs.
- Departure: departure_update or departure_original vs tracking etd
- Arrival: arrival_update or arrival_original vs tracking eta
- Port_of_Loading vs tracking pol
- Port_of_Discharge vs tracking pod
- VOYAGE RULE:
  - If tracking has NO transshipments (direct=true): Output ONLY ONE voyage field. Compare Jordex Origin voyage against tracking arrival_voyage (field: "Voyage"). Do NOT output "Arrival_Voyage".
  - If tracking HAS transshipments (direct=false): Output TWO separate fields for voyage:
    1. Compare Jordex Origin voyage against tracking loaded_voyage (field: "Voyage").
    2. Compare Jordex Arrival/Transit voyage against tracking arrival_voyage (field: "Arrival_Voyage").
- Terminal: {terminal_rule}

TRANSITS: If tracking has transshipments, output per transshipment:
  {{"field": "Transshipment_Port (<port>)", "jordex_value": "...", "document_value": "...", "status": "..."}},
  {{"field": "Transshipment_ETA (<port>)", "jordex_value": "...", "document_value": "...", "status": "..."}},
  {{"field": "Transshipment_ETD (<port>)", "jordex_value": "...", "document_value": "...", "status": "..."}}

ON-CARRIAGE: If tracking has carrier_on_carriage, output:
  {{"field": "Carrier_On_Carriage_Place (<place>)", "jordex_value": "...", "document_value": "...", "status": "..."}},
  {{"field": "Carrier_On_Carriage_Date (<place>)", "jordex_value": "...", "document_value": "...", "status": "..."}}

Return ONLY valid JSON object. Keep values short.

{{
  "container": "{cno or 'UNKNOWN'}",
  "fields": [
    {{"field": "Departure", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Arrival", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Port_of_Loading", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Port_of_Discharge", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Voyage", "jordex_value": "...", "document_value": "...", "status": "..."}},
    {{"field": "Arrival_Voyage", "jordex_value": "...", "document_value": "...", "status": "..."}} (ONLY IF TRANSIT),
    {{"field": "Destination_Terminal", "jordex_value": "...", "document_value": "...", "status": "..."}}
  ]
}}"""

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
                parsed = _safe_parse_json(raw)
                all_routing.append(parsed)
            except Exception as e:
                log.warning("AI routing failed for %s: %s", cno, e)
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
                _compare_routing_with_ai, system_data, tracking_results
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