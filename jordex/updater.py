"""
jordex/updater.py — Import update orchestrator
================================================
Executes field updates in Jordex for a specific OI.
Calls tab-specific update functions and manages the update lifecycle.

Usage:
    from jordex.updater import run_import_update, start_update, get_import_update_status
"""

import json
import threading
from datetime import datetime

from playwright.sync_api import Page

from config import cfg, get_logger
from jordex.browser import apply_zoom, search_and_open, go_back, set_load_type_all, click_save
from jordex.scraper import _log, _load_extraction

log = get_logger(__name__)

_update_status = {}


def get_import_update_status(folder_name: str) -> dict:
    return _update_status.get(folder_name, {"status": "idle", "message": "No update queued"})


def _update_comparison_json(folder_name: str, updated_fields: set):
    """Mark ADDED/MISMATCH → UPDATED in Comparison_Result.json after successful updates."""
    if not updated_fields:
        return
    try:
        comp_path = cfg.SHIPMENTS_DIR / folder_name / "json" / "Comparison_Result.json"
        if not comp_path.exists():
            return
        with open(comp_path, "r") as f:
            comp = json.load(f)

        changed = False
        for section in ["Parties", "Carrier", "Compliance"]:
            for item in comp.get(section, []):
                if item.get("field") in updated_fields and item.get("status") in ("MISMATCH", "ADDED"):
                    item["status"] = "UPDATED"; changed = True

        for section in ["Cargo", "Routing"]:
            for container_entry in comp.get(section, []):
                for field in container_entry.get("fields", []):
                    if field.get("field") in updated_fields and field.get("status") in ("MISMATCH", "ADDED"):
                        field["status"] = "UPDATED"; changed = True

        if changed:
            with open(comp_path, "w") as f:
                json.dump(comp, f, indent=2)
            log.info("Comparison updated: %d field(s) → UPDATED", len(updated_fields))
    except Exception as e:
        log.warning("_update_comparison_json failed: %s", e)


def run_import_update(page: Page, folder_name: str, fields: dict) -> bool:
    """
    Execute field updates in Jordex for a specific OI.
    `fields` comes from UI checkboxes — ONLY user-checked fields are updated.

    Format:
      Flat:   {"Carrier": {"Vessel_Name": "val"}, "Parties": {...}, "Compliance": {...}}
      Nested: {"Cargo": {"CNTR_NO": {"Qty": "10"}}, "Routing": {"CNTR_NO": {"Departure": "..."}}}
    """
    _log("running", f"{folder_name}: Starting field update...")

    # Load extraction data for MBL number + document upload
    ext = _load_extraction(folder_name)
    hbl_list = ext.get("hbl") or []
    mbl = ext.get("mbl") or {}
    mbl_number = (mbl.get("reference_number") or "").strip()

    # Fallback: read MBL number from Comparison_Result.json
    if not mbl_number:
        try:
            comp_path = cfg.SHIPMENTS_DIR / folder_name / "json" / "Comparison_Result.json"
            if comp_path.exists():
                with open(comp_path, "r") as f:
                    comp = json.load(f)
                for item in comp.get("Carrier", []):
                    if item.get("field") == "MBL_Number" and item.get("document_value"):
                        mbl_number = item["document_value"].strip()
                        break
        except Exception:
            pass

    # Navigate to shipment
    try:
        page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
        page.wait_for_timeout(3000); apply_zoom(page)
        try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
        except: pass
        page.wait_for_timeout(2000)
        set_load_type_all(page)
    except Exception as e:
        _log("running", f"{folder_name}: Navigation failed: {e}")
        return False

    if not search_and_open(page, folder_name):
        _log("running", f"{folder_name}: Could not find shipment.")
        return False

    updated_any = False
    all_updated_fields = set()

    # Import tab updaters (deferred to avoid circular imports at module load)
    from jordex.tabs.carrier import update_carrier
    from jordex.tabs.parties import update_parties
    from jordex.tabs.cargo import update_cargo
    from jordex.tabs.compliance import update_compliance
    from jordex.tabs.routing import update_routing
    from jordex.tabs.documents import process_documents_tab

    # ── CARRIER TAB ──
    carrier_fields = fields.get("Carrier", {})
    if carrier_fields:
        result = update_carrier(page, folder_name, carrier_fields)
        if result["updated"]:
            updated_any = True
            all_updated_fields.update(result["fields"])

    # ── PARTIES TAB ──
    parties_fields = fields.get("Parties", {})
    if parties_fields:
        result = update_parties(page, folder_name, parties_fields)
        if result["updated"]:
            updated_any = True
            all_updated_fields.update(result["fields"])

    # ── CARGO TAB ──
    cargo_fields = fields.get("Cargo", {})
    cargo_containers = {k: v for k, v in cargo_fields.items() if isinstance(v, dict) and v}
    if cargo_containers:
        result = update_cargo(page, folder_name, cargo_containers, mbl_number)
        if result["updated"]:
            updated_any = True
            all_updated_fields.update(result["fields"])

    # ── COMPLIANCE TAB ──
    compliance_fields = fields.get("Compliance", {})
    if compliance_fields:
        result = update_compliance(page, folder_name, compliance_fields)
        if result["updated"]:
            updated_any = True
            all_updated_fields.update(result["fields"])

    # ── ROUTING ──
    routing_fields = fields.get("Routing", {})
    routing_containers = {k: v for k, v in routing_fields.items() if isinstance(v, dict) and v}
    if routing_containers:
        result = update_routing(page, folder_name, routing_containers)
        if result["updated"]:
            updated_any = True
            all_updated_fields.update(result["fields"])

    # ── DOCUMENTS TAB ──
    if hbl_list or mbl:
        from jordex.browser import dismiss_all_popups
        dismiss_all_popups(page)
        page.wait_for_timeout(500)
        process_documents_tab(page, folder_name, folder_name, hbl_list, mbl, "auto")

    # ── UPDATE COMPARISON STATUS ──
    if all_updated_fields:
        _update_comparison_json(folder_name, all_updated_fields)
        _log("running", f"{folder_name}: Marked {len(all_updated_fields)} field(s) as UPDATED.")

    _log("running", f"{folder_name}: Update complete. Going back...")
    go_back(page)
    return updated_any


def start_update(folder_name: str, fields: dict) -> bool:
    """Open fresh browser, run update, close browser."""
    _update_status[folder_name] = {
        "status": "queued",
        "message": f"Update queued for {folder_name}",
        "fields": fields,
    }

    def _run():
        from jordex.login import login_flow, get_page, close_browser

        _update_status[folder_name]["status"] = "running"
        _update_status[folder_name]["message"] = "Opening Jordex..."

        try:
            login_flow()
            pg = get_page()
        except Exception as e:
            _update_status[folder_name] = {"status": "failed", "message": f"Login failed: {str(e)[:150]}"}
            return

        if not pg:
            _update_status[folder_name] = {"status": "failed", "message": "Could not open Jordex."}
            return

        try:
            _update_status[folder_name]["message"] = f"Updating {folder_name}..."
            apply_zoom(pg)
            success = run_import_update(pg, folder_name, fields)
            _update_status[folder_name] = {
                "status": "completed" if success else "failed",
                "message": f"{'Updated' if success else 'Failed'}: {folder_name}",
            }
        except Exception as e:
            _update_status[folder_name] = {"status": "failed", "message": f"Error: {str(e)[:200]}"}
        finally:
            try: close_browser()
            except: pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True