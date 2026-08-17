"""
jordex/scraper.py — Autonomous scrape orchestrator
====================================================
Manages the scrape queue: opens each OI, scrapes all tabs,
runs AI comparison, saves results.

v2 CHANGES:
  - LCL detection: checks load type BEFORE opening OI, skips scrape for LCL
  - Uses detect_load_type() from the shipment list row

Usage:
    from jordex.scraper import (
        run_scrape_queue, scrape_one_item,
        process_status, get_status, start_processing,
    )
"""

import os
import re
import json
import time
import threading
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page

from config import cfg, get_logger
from services.comparison import compare_with_ai, _clean_system_data
from jordex.browser import apply_zoom, search_and_open, go_back, normalize_dashboard_filters

log = get_logger(__name__)

# ─── Shared process status (polled by UI) ─────────────────────────────

process_status = {
    "state": "idle",
    "message": "",
    "current_oi": None,
    "current_step": None,
    "progress": 0,
    "total": 0,
    "logs": [],
    "approve_mode": "user",
    "field_report": [],
    "cargo_report": [],
    "routing_report": [],
}


def _log(state: str, message: str, **kw):
    process_status["state"] = state
    process_status["message"] = message
    for k, v in kw.items():
        process_status[k] = v
    ts = datetime.now().strftime("%H:%M:%S")
    process_status["logs"].insert(0, {"time": ts, "msg": message})
    process_status["logs"] = process_status["logs"][:200]
    log.info("[SCRAPER] %s", message)


def get_status() -> dict:
    return dict(process_status)


# ─── LCL Detection ───────────────────────────────────────────────────

def detect_load_type(page: Page, oi: str) -> str:
    """
    Detect FCL or LCL from the shipment list row BEFORE clicking into the OI.

    Reads from the load type badge in the list row. The selector is:
        .mf-l-simple-container .mf-l-mode-text span

    Must be called AFTER the OI appears in the search results table
    (i.e. after typing the OI number in search and waiting for results).

    Returns: "FCL", "LCL", or "" if undetectable.
    """
    try:
        # Type OI in search box to filter the list
        search_filled = page.evaluate("""(oi) => {
            // Find the search input in the shipments table header
            const inputs = [...document.querySelectorAll('input')]
                .filter(i => i.offsetParent !== null &&
                    (i.placeholder || '').toLowerCase().includes('search'));
            if (inputs.length === 0) {
                // Try the main search bar
                const mainSearch = document.querySelector('.el-input__inner[placeholder*="Search"]') ||
                                   document.querySelector('input[placeholder*="search"]');
                if (mainSearch) {
                    mainSearch.focus();
                    mainSearch.value = '';
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(mainSearch, oi);
                    mainSearch.dispatchEvent(new Event('input', {bubbles: true}));
                    mainSearch.dispatchEvent(new Event('change', {bubbles: true}));
                    return true;
                }
                return false;
            }
            const inp = inputs[0];
            inp.focus();
            const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, oi);
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            inp.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        }""", oi)

        if not search_filled:
            log.warning("detect_load_type: could not fill search for %s", oi)
            return ""

        # Wait for table to refresh
        page.wait_for_timeout(2000)
        try:
            page.locator(".el-loading-mask").wait_for(state="hidden", timeout=5000)
        except:
            pass
        page.wait_for_timeout(1000)

        # Read load type from the visible row
        load_type = page.evaluate("""(oi) => {
            // Strategy 1: Find the specific row containing this OI and read its mode text
            const rows = document.querySelectorAll('.el-table__row, tr');
            for (const row of rows) {
                const rowText = (row.innerText || '').trim();
                if (rowText.includes(oi)) {
                    const modeEl = row.querySelector('.mf-l-mode-text');
                    if (modeEl) {
                        const t = (modeEl.innerText || modeEl.textContent || '').toUpperCase();
                        if (t.includes('FCL')) return 'FCL';
                        if (t.includes('LCL')) return 'LCL';
                    }
                }
            }

            // Strategy 2: Look for FCL/LCL text in any mode indicator globally
            const modeEls = document.querySelectorAll('.mf-l-mode-text, .mode-text');
            for (const m of modeEls) {
                const t = (m.innerText || m.textContent || '').toUpperCase();
                if (t.includes('FCL')) return 'FCL';
                if (t.includes('LCL')) return 'LCL';
            }

            return '';
        }""", oi) or ""

        result = load_type.strip().upper()
        log.info("detect_load_type(%s) = '%s'", oi, result)
        return result

    except Exception as e:
        log.warning("detect_load_type failed for %s: %s", oi, str(e)[:120])
        return ""


def _mark_as_lcl(oi: str, folder: str):
    """Mark an OI as LCL in queue, tracker, and database. No scrape needed."""
    _log("running", f"{oi}: LCL shipment — skipping scrape, marking as LCL.")

    # Update queue.json
    try:
        from workers.queue_manager import update_item_status
        update_item_status(folder, "lcl")
    except Exception as e:
        log.warning("LCL queue update failed for %s: %s", oi, e)

    # Update tracker
    try:
        from workers.queue_manager import load_tracker, update_tracker
        tracker = load_tracker()
        for k, v in tracker.items():
            if v.get("folder") == folder:
                update_tracker(k, status="lcl")
                break
    except Exception as e:
        log.warning("LCL tracker update failed for %s: %s", oi, e)

    # Update SQLite
    try:
        from services.db import upsert_oi
        upsert_oi(oi, status="lcl", scraped_at=datetime.now().isoformat())
    except Exception as e:
        log.debug("LCL SQLite update failed for %s: %s", oi, e)


# def _mark_as_not_found(oi: str, folder: str):
#     """Mark an OI as not found in queue, tracker, and database. No scrape needed."""
#     _log("running", f"{oi}: Not found in Jordex — marking as not_found.")

#     # Update queue.json
#     try:
#         from workers.queue_manager import update_item_status
#         update_item_status(folder, "not_found")
#     except Exception as e:
#         log.warning("not_found queue update failed for %s: %s", oi, e)

#     # Update tracker
#     try:
#         from workers.queue_manager import load_tracker, update_tracker
#         tracker = load_tracker()
#         for k, v in tracker.items():
#             if v.get("folder") == folder:
#                 update_tracker(k, status="not_found")
#                 break
#     except Exception as e:
#         log.warning("not_found tracker update failed for %s: %s", oi, e)

#     # Update SQLite
#     try:
#         from services.db import upsert_oi
#         upsert_oi(oi, status="not_found", scraped_at=datetime.now().isoformat())
#     except Exception as e:
#         log.debug("not_found SQLite update failed for %s: %s", oi, e)


# ─── Data loaders ─────────────────────────────────────────────────────    

def _load_extraction(folder_name: str) -> dict:
    """Load all HBL and MBL JSONs from shipment folder."""
    json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
    result = {"hbl": [], "mbl": None}
    if not json_dir.exists():
        return result
    for f in sorted(json_dir.iterdir()):
        name_upper = f.stem.upper()
        if f.suffix != ".json":
            continue
        try:
            if name_upper == "HBL_ALL":
                continue
            with open(f, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            if d.get("skip"):
                continue
            if name_upper.startswith("HBL"):
                result["hbl"].append(d)
            elif name_upper.startswith("MBL") and not result["mbl"]:
                result["mbl"] = d
        except Exception:
            continue
    return result


def _has_shared_containers(hbl_list: list) -> bool:
    """Return True if any container_no appears in more than one HBL."""
    seen = set()
    for hbl in hbl_list:
        for c in hbl.get("containers", []):
            cno = (c.get("container_no") or "").strip()
            if cno:
                if cno in seen:
                    return True
                seen.add(cno)
    return False


def _merge_hbl_containers(hbl_list: list, mbl: dict = None) -> dict:
    """
    Merge multiple HBL extractions into a single unified cargo source.

    3-case algorithm:
      Case 1 — Single HBL with no shared containers → return as-is.
      Case 2 — MBL exists AND all HBL container nos ⊆ MBL container nos
               → USE MBL data directly (MBL has authoritative per-container totals).
      Case 3 — Partial overlap or no MBL → SUM qty/weight/volume per container
               across every HBL that mentions that container.
    """
    if not hbl_list:
        return {}
    if len(hbl_list) == 1 and not _has_shared_containers(hbl_list):
        return hbl_list[0]

    from jordex.helpers import strip_units

    # ── Collect unique container nos from all HBLs ──────────────────────
    hbl_container_nos = set()
    for hbl in hbl_list:
        for c in hbl.get("containers", []):
            cno = (c.get("container_no") or "").strip()
            if cno:
                hbl_container_nos.add(cno)

    # ── Case 2: MBL covers all HBL containers → use MBL ────────────────
    if mbl and hbl_container_nos:
        mbl_container_nos = {
            (c.get("container_no") or "").strip()
            for c in mbl.get("containers", [])
            if (c.get("container_no") or "").strip()
        }
        if hbl_container_nos.issubset(mbl_container_nos):
            log.info(
                "Multi-HBL merge: all %d HBL container(s) found in MBL → using MBL cargo data",
                len(hbl_container_nos),
            )
            refs = list(dict.fromkeys(
                h.get("reference_number", "") for h in hbl_list
                if h.get("reference_number")
            ))
            
            result = dict(hbl_list[0])
            for field in ["containers", "packages", "gross_weight", "volume", "vgm"]:
                if field in mbl:
                    result[field] = mbl[field]
                    
            result["_source"] = "MBL_CARGO_HBL_PARTIES"
            result["_hbl_count"] = len(hbl_list)
            result["_hbl_refs"] = refs
            result["reference_number"] = "/".join(refs)

            _GENERIC_LINE_TOKENS = {
                "fcl", "lcl", "40hq", "40gp", "20gp", "40hc", "40rf", "40rh",
                "part of", "cy-cy", "cy/cy", "shipper's load", "said to contain",
                "s.t.c", "clean on board", "freight", "po nbr", "po number",
            }
            _PO_PATTERN = re.compile(r'^[a-z0-9]{5,12}[a-z]$')

            def _clean_desc_lines(desc: str) -> str:
                good_lines = []
                for line in desc.splitlines():
                    s = line.strip().lower()
                    if not s:
                        continue
                    if any(tok in s for tok in _GENERIC_LINE_TOKENS):
                        continue
                    if _PO_PATTERN.match(s):
                        continue
                    good_lines.append(line.strip())
                return "\n".join(good_lines)

            hbl_desc_map: dict[str, list] = {}
            for hbl in hbl_list:
                for c in hbl.get("containers", []):
                    cno = (c.get("container_no") or "").strip()
                    raw_desc = (c.get("goods_description") or "").strip()
                    if not cno or not raw_desc:
                        continue
                    cleaned = _clean_desc_lines(raw_desc)
                    if cleaned and cleaned not in hbl_desc_map.get(cno, []):
                        if cno not in hbl_desc_map:
                            hbl_desc_map[cno] = []
                        if cleaned not in hbl_desc_map[cno]:
                            hbl_desc_map[cno].append(cleaned)

            enriched_containers = []
            for c in result.get("containers", []):
                c = dict(c)
                cno = (c.get("container_no") or "").strip()
                descs = hbl_desc_map.get(cno, [])
                if descs:
                    c["goods_description"] = "\n".join(descs)
                enriched_containers.append(c)
            result["containers"] = enriched_containers
            return result

    # ── Case 3: Partial / no MBL → sum per container across HBLs ────────
    log.info(
        "Multi-HBL merge: %d HBL(s), containers not fully covered by MBL → summing",
        len(hbl_list),
    )
    merged = dict(hbl_list[0])
    container_map = {}

    for hbl in hbl_list:
        for c in hbl.get("containers", []):
            cno = (c.get("container_no") or "").strip()
            key = cno or f"unknown_{len(container_map)}"
            if key not in container_map:
                container_map[key] = dict(c)
                container_map[key]["_qty"] = 0
                container_map[key]["_weight"] = 0.0
                container_map[key]["_volume"] = 0.0
                container_map[key]["_descs"] = []

            entry = container_map[key]
            raw_qty = re.sub(r"[^\d]", "", str(c.get("package_qty") or "0"))
            try: entry["_qty"] += int(raw_qty or "0")
            except: pass
            try: entry["_weight"] += float(strip_units(str(c.get("gross_weight") or "0")))
            except: pass
            try: entry["_volume"] += float(strip_units(str(c.get("measurement") or "0")))
            except: pass

            desc = (c.get("goods_description") or "").strip()
            if desc and desc not in entry["_descs"]:
                entry["_descs"].append(desc)

    for entry in container_map.values():
        if entry["_qty"]:
            entry["package_qty"] = str(entry["_qty"])
        if entry["_weight"]:
            entry["gross_weight"] = f"{entry['_weight']:.3f} KGS"
        if entry["_volume"]:
            entry["measurement"] = f"{entry['_volume']:.3f} CBM"
        if entry["_descs"]:
            entry["goods_description"] = "\n".join(entry["_descs"])
        del entry["_qty"], entry["_weight"], entry["_volume"], entry["_descs"]

    merged["containers"] = list(container_map.values())
    merged["_source"] = "HBL_SUMMED"
    merged["_hbl_count"] = len(hbl_list)

    refs = list(dict.fromkeys(
        h.get("reference_number", "") for h in hbl_list
        if h.get("reference_number")
    ))
    if len(refs) > 1:
        merged["reference_number"] = "/".join(refs)
    return merged


def _load_all_tracking_data(oi: str) -> dict:
    tracking_map = {}
    track_dir = cfg.SHIPMENTS_DIR / oi / "tracking"
    if not track_dir.exists():
        return tracking_map
    for fpath in track_dir.glob("*_result.json"):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                tdata = json.load(f)
            tcno = tdata.get("container_number") or tdata.get("container_no") or tdata.get("tracking_number") or ""
            if not tcno:
                tcno = fpath.stem.replace("_result", "")
            if tcno:
                tracking_map[tcno] = tdata
        except Exception:
            pass
    return tracking_map


# ─── Scrape one item ──────────────────────────────────────────────────

def scrape_one_item(page: Page, item: dict) -> bool:
    """Open OI, scrape all tabs, enrich parties, save system_data + comparison.

    v2 CHANGES:
      - LCL detection: checks load type from the list row BEFORE opening.
        If LCL → marks status as "lcl" and skips all scraping.
    """
    oi = item["oi_number"]
    folder = item["folder"]
    process_status["current_oi"] = oi
    process_status["field_report"] = []
    process_status["cargo_report"] = []

    _log("running", f"{oi}: Starting autonomous scrape...")

    # ══════════════════════════════════════════════════════════════
    #  NEW: LCL DETECTION — check load type BEFORE opening OI
    # ══════════════════════════════════════════════════════════════
    load_type = detect_load_type(page, oi)
    if load_type == "LCL":
        _mark_as_lcl(oi, folder)
        item["status"] = "lcl"
        return True  # not an error — just skipped

    if load_type:
        log.info("%s: Load type = %s — proceeding with scrape", oi, load_type)
    else:
        log.info("%s: Load type undetected — proceeding with scrape (assuming FCL)", oi)

    # ══════════════════════════════════════════════════════════════

    # Load extraction data
    ext = _load_extraction(folder)
    hbl_list = ext.get("hbl") or []
    mbl = ext.get("mbl") or {}
    if len(hbl_list) > 1:
        hbl_data = _merge_hbl_containers(hbl_list, mbl=mbl)
        hbl_for_ai = hbl_list
        try:
            hbl_all_path = cfg.SHIPMENTS_DIR / folder / "json" / "HBL_ALL.json"
            hbl_all_path.parent.mkdir(parents=True, exist_ok=True)
            with open(hbl_all_path, "w", encoding="utf-8") as f:
                json.dump(hbl_list, f, indent=2, ensure_ascii=False)
        except Exception:
            pass
    elif hbl_list:
        hbl_data = hbl_list[0]
        hbl_for_ai = hbl_data
    else:
        hbl_data = {}
        hbl_for_ai = hbl_data

    if not search_and_open(page, oi):
        _log("running", f"{oi}: Could not find in Jordex — skipping.")
       
        item["status"] = "scrape_failed"
        return False

    # Import tab scrapers (deferred to avoid circular imports)
    from jordex.tabs.parties import scrape_parties_tab, enrich_empty_parties
    from jordex.tabs.carrier import scrape_carrier_tab
    from jordex.tabs.cargo import scrape_cargo_tab
    from jordex.tabs.compliance import scrape_compliance_tab
    from jordex.tabs.routing import scrape_routing_data

    # Scrape all tabs
    parties = scrape_parties_tab(page, oi)
    parties = enrich_empty_parties(page, oi, parties, hbl_data)
    system_data = {
        "Parties":    parties,
        "Carrier":    scrape_carrier_tab(page, oi),
        "Cargo":      scrape_cargo_tab(page, oi),
        "Compliance": scrape_compliance_tab(page, oi),
    }

    # Routing is LAST — navigates AWAY from OI detail
    system_data["Routing"] = scrape_routing_data(page, oi)
    system_data = _clean_system_data(system_data)

    _log("running", f"{oi}: All tabs scraped. Dispatching AI Comparison in background...")

    # Save system_data immediately
    json_dir = cfg.SHIPMENTS_DIR / folder / "json"
    json_dir.mkdir(parents=True, exist_ok=True)
    with open(json_dir / "system_data.json", "w", encoding="utf-8") as f:
        json.dump(system_data, f, indent=2)

    tracking_results = _load_all_tracking_data(oi)

    # Reload extraction data just in case tracking_worker updated MBL.json in the background
    ext_fresh = _load_extraction(folder)
    if ext_fresh.get("mbl"):
        mbl = ext_fresh["mbl"]

    try:
        comparison = compare_with_ai(system_data, hbl_for_ai, mbl, tracking_results)
        with open(json_dir / "Comparison_Result.json", "w", encoding="utf-8") as f:
            json.dump(comparison, f, indent=2)
        routing_count = len(comparison.get("Routing") or [])
        _log("running", f"{oi}: Comparison saved ({comparison.get('mismatch_count', 0)} mismatches, {routing_count} routing container(s)).")

        try:
            from services.db import upsert_oi, compute_oi_status
            oi_status = compute_oi_status(comparison)
            now_iso = datetime.now().isoformat()
            upsert_oi(
                oi,
                status=oi_status,
                has_comparison=1,
                all_match=int(oi_status == 'completed'),
                scraped_at=now_iso,
                completed_at=(now_iso if oi_status == 'completed' else None),
            )
            log.info("[SCRAPER] OI %s → SQLite status: %s", oi, oi_status)
        except Exception as _db_e:
            log.debug("upsert_oi scraped failed (non-critical): %s", _db_e)

    except Exception as e:
        _log("error", f"{oi}: Comparison failed: {e}")
        try:
            from services.db import upsert_oi
            upsert_oi(oi, status='scraped', has_comparison=0, scraped_at=datetime.now().isoformat())
        except Exception:
            pass

    return True


# ─── Run scrape queue ─────────────────────────────────────────────────

def run_scrape_queue(page: Page):
    """Autonomous: scrape all pending queue items."""
    from workers.queue_manager import load_queue, save_queue, recover_pending_queue

    process_status["logs"] = []
    process_status["field_report"] = []
    process_status["cargo_report"] = []

    recover_pending_queue()
    queue = load_queue()
    pending = [item for item in queue if item.get("status") == "pending"]

    if not pending:
        _log("done", "No pending items in queue.")
        return

    process_status["total"] = len(pending)
    process_status["progress"] = 0
    _log("running", f"Scraping {len(pending)} queue item(s)...")

    for i, item in enumerate(pending):
        process_status["progress"] = i + 1
        oi = item["oi_number"]

        # Navigate to shipments list
        _log("running", f"Navigating to shipments list for {oi}...")
        try:
            page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
            page.wait_for_timeout(3000); apply_zoom(page)
            try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=20000)
            except: pass
            try: page.locator(".el-table__body").first.wait_for(state="visible", timeout=15000)
            except: pass
            page.wait_for_timeout(3000)
            if i == 0: normalize_dashboard_filters(page)
        except Exception as e:
            if "browser has been closed" in str(e):
                _log("error", "Browser was closed."); break
            _log("running", f"Navigation failed: {e}")

        try:
            success = scrape_one_item(page, item)
            # item["status"] is set inside scrape_one_item for LCL
            if item.get("status") not in ["lcl"]:
                item["status"] = "scraped" if success else "scrape_failed"
            _log("running", f"{oi}: {item['status'].upper()} ({i+1}/{len(pending)})")
        except Exception as e:
            item["status"] = "scrape_failed"
            _log("running", f"{oi}: Error — {str(e)[:120]}")
            if "browser has been closed" in str(e):
                _log("error", "Browser was closed."); save_queue(queue); break

        save_queue(queue)

    # Close browser
    try:
        from jordex.login import close_browser
        close_browser()
    except Exception:
        pass

    _log("done", f"Scrape pass complete. {len(pending)} item(s) processed.")


# ─── Start processing (background thread) ─────────────────────────────

def start_processing(approve_mode: str = "auto") -> bool:
    if process_status["state"] == "running":
        return False

    def _run():
        try:
            from jordex.login import login_flow, get_page
            login_flow()
            pg = get_page()
            if pg:
                apply_zoom(pg)
                run_scrape_queue(pg)
        except Exception as e:
            _log("error", f"Processing failed: {e}")

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True

# ══════════════════════════════════════════════════════════════════════
#  PERSISTENT SCRAPER — watches queue, auto-scrapes as items arrive
# ══════════════════════════════════════════════════════════════════════

_scraper_stop = threading.Event()
_scraper_running = False

SCRAPER_POLL_INTERVAL = 15  # seconds between queue checks


def _persistent_scraper_loop():
    """
    Persistent browser loop: login once, stay on shipments page,
    poll queue for 'pending' items, scrape each one automatically.
    Runs until stop_persistent_scraper() is called.
    """
    global _scraper_running

    from jordex.login import login_flow, get_page, close_browser
    from workers.queue_manager import load_queue, save_queue

    _scraper_running = True
    _log("running", "Persistent scraper: opening browser...")

    try:
        success = False
        for login_attempt in range(1, 6):
            if _scraper_stop.is_set():
                _scraper_running = False
                return

            success = login_flow()
            if success:
                break

            wait_secs = min(30 * login_attempt, 120)
            _log("running", f"Persistent scraper: login failed (attempt {login_attempt}/5), retrying in {wait_secs}s...")
            _scraper_stop.wait(wait_secs)

        if not success:
            _log("error", "Persistent scraper: login failed after 5 attempts")
            _scraper_running = False
            return

        page = get_page()
        if not page:
            _log("error", "Persistent scraper: no page")
            _scraper_running = False
            return

        apply_zoom(page)

        page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
        page.wait_for_timeout(3000)
        apply_zoom(page)
        try:
            page.locator(".el-loading-mask").wait_for(state="hidden", timeout=20000)
        except:
            pass
        normalize_dashboard_filters(page)

        _log("running", "Persistent scraper: ready, watching queue...")

        while not _scraper_stop.is_set():
            queue = load_queue()
            pending = [q for q in queue if q.get("status") == "pending"]

            if not pending:
                _scraper_stop.wait(SCRAPER_POLL_INTERVAL)
                continue

            item = pending[0]
            oi = item["oi_number"]
            _log("running", f"Persistent scraper: picked up {oi} from queue")
            process_status["current_oi"] = oi
            process_status["progress"] += 1

            try:
                page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
                page.wait_for_timeout(3000)
                apply_zoom(page)
                try:
                    page.locator(".el-loading-mask").wait_for(state="hidden", timeout=20000)
                except:
                    pass
                try:
                    page.locator(".el-table__body").first.wait_for(state="visible", timeout=15000)
                except:
                    pass
                page.wait_for_timeout(2000)
            except Exception as e:
                if "browser has been closed" in str(e):
                    _log("error", "Browser closed, stopping scraper")
                    break
                _log("running", f"Navigation error: {e}")
                continue

            try:
                success = scrape_one_item(page, item)
                if item.get("status") not in ["lcl"]:
                    item["status"] = "scraped" if success else "scrape_failed"
                _log("running", f"{oi}: {item['status'].upper()}")
                if success and item["status"] not in ["lcl"]:
                    from workers.queue_manager import add_log
                    add_log("SCRAPE", f"{oi} scraped successfully")
                elif item["status"] == "lcl":
                    from workers.queue_manager import add_log
                    add_log("SCRAPE", f"{oi} is LCL — skipped")
            except Exception as e:
                item["status"] = "scrape_failed"
                _log("running", f"{oi}: Error — {str(e)[:120]}")
                if "browser has been closed" in str(e):
                    save_queue(queue)
                    break

            save_queue(queue)
            page.wait_for_timeout(2000)

    except Exception as e:
        _log("error", f"Persistent scraper crashed: {e}")
    finally:
        _scraper_running = False
        try:
            close_browser()
        except:
            pass
        _log("done", "Persistent scraper stopped.")


def _on_demand_scraper_loop():
    """
    Poll queue every 15s. When pending items found:
    open browser → scrape all → close browser.
    If new items arrive during scraping, process those too.
    """
    global _scraper_running
    from jordex.login import login_flow, get_page, close_browser
    from workers.queue_manager import load_queue, save_queue, recover_pending_queue

    _scraper_running = True
    _log("running", "On-demand scraper: watching queue...")

    while not _scraper_stop.is_set():
        recover_pending_queue()
        queue = load_queue()
        pending = [q for q in queue if q.get("status") == "pending"]

        if not pending:
            _scraper_stop.wait(SCRAPER_POLL_INTERVAL)
            continue

        _log("running", f"On-demand scraper: {len(pending)} pending — opening browser...")
        browser_open = False
        page = None

        try:
            for login_attempt in range(3):
                if _scraper_stop.is_set(): break
                success = login_flow()
                if success:
                    page = get_page()
                    if page:
                        apply_zoom(page)
                        page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
                        page.wait_for_timeout(3000)
                        apply_zoom(page)
                        try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=20000)
                        except: pass
                        normalize_dashboard_filters(page)
                        browser_open = True
                        break
                _scraper_stop.wait(10)

            if not browser_open or not page:
                _log("running", "On-demand scraper: login failed, retry in 60s")
                _scraper_stop.wait(60)
                continue

            # Process ALL pending (including new ones that arrive during processing)
            while not _scraper_stop.is_set():
                queue = load_queue()
                pending = [q for q in queue if q.get("status") == "pending"]
                if not pending:
                    break

                item = pending[0]
                oi = item["oi_number"]
                _log("running", f"Scraping {oi} ({len(pending)} remaining)...")
                process_status["current_oi"] = oi

                try:
                    page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
                    page.wait_for_timeout(2000)
                    apply_zoom(page)
                    try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
                    except: pass
                    try: page.locator(".el-table__body").first.wait_for(state="visible", timeout=10000)
                    except: pass

                    success = scrape_one_item(page, item)
                    if item.get("status") not in ["lcl"]:
                        item["status"] = "scraped" if success else "scrape_failed"
                    _log("running", f"{oi}: {item['status'].upper()}")

                    if success and item["status"] not in ["lcl"]:
                        from workers.queue_manager import add_log
                        add_log("SCRAPE", f"{oi} scraped successfully")
                    elif item["status"] == "lcl":
                        from workers.queue_manager import add_log
                        add_log("SCRAPE", f"{oi} is LCL — skipped")

                    try:
                        from services.db import upsert_oi, compute_oi_status
                        from datetime import datetime
                        if item["status"] in ["lcl"]:
                            # Already handled in _mark_as_lcl
                            pass
                        elif success:
                            comp_path = cfg.SHIPMENTS_DIR / oi / "json" / "Comparison_Result.json"
                            comp_data = {}
                            if comp_path.exists():
                                with open(comp_path, "r", encoding="utf-8") as f:
                                    comp_data = json.load(f)
                            
                            new_status = compute_oi_status(comp_data)
                            upsert_oi(oi, status=new_status, scraped_at=datetime.now().isoformat(), has_comparison=1, all_match=(1 if new_status == 'completed' else 0))
                            if new_status == 'completed':
                                upsert_oi(oi, completed_at=datetime.now().isoformat())
                        else:
                            upsert_oi(oi, status="failed")
                    except Exception as e:
                        _log("running", f"DB Update Error for {oi}: {e}")
                except Exception as e:
                    item["status"] = "scrape_failed"
                    _log("running", f"{oi}: Error — {str(e)[:120]}")
                    if "browser has been closed" in str(e):
                        save_queue(queue); break

                save_queue(queue)
                page.wait_for_timeout(1000)

        except Exception as e:
            _log("running", f"On-demand scraper error: {e}")
        finally:
            try: close_browser()
            except: pass
            _log("running", "On-demand scraper: browser closed, back to watching...")

    _scraper_running = False
    _log("done", "On-demand scraper stopped.")


def start_persistent_scraper() -> bool:
    """Start the on-demand scraper thread."""
    global _scraper_running
    if _scraper_running: return False
    from workers.queue_manager import recover_pending_queue
    recover_pending_queue()
    _scraper_stop.clear()
    t = threading.Thread(target=_on_demand_scraper_loop, daemon=True)
    t.start()
    return True


def stop_persistent_scraper():
    """Stop the persistent scraper. Called when worker stops."""
    _scraper_stop.set()
    _log("running", "Persistent scraper stopping...")