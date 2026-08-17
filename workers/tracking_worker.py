"""
workers/tracking_worker.py — Carrier dispatch and tracking threads
==================================================================
Resolves carrier from extraction data, routes to:
  - Trackable carriers → run tracking → push to queue
  - No-track carriers (OOCL, ZIM, CMA) → push to queue directly
  - Unknown carriers → fallback file + push to queue

Usage:
    from workers.tracking_worker import (
        dispatch_tracking,
        tracking_executor,
        get_active_tracking,
    )
"""

import re
import json
import time
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from config import cfg, get_logger
from workers.queue_manager import push_to_queue, add_log

log = get_logger(__name__)

# ─── Thread pool for concurrent tracking ─────────────────────────────

tracking_executor = ThreadPoolExecutor(max_workers=cfg.WORKER_MAX_TRACKING_THREADS)

_active_folders = set()
_active_lock    = threading.Lock()


def get_active_tracking() -> list:
    """Return list of folders currently being tracked."""
    with _active_lock:
        return list(_active_folders)


# ─── Carrier classification ──────────────────────────────────────────

# Short codes with working tracking navigators
TRACKABLE_CARRIERS = {
    "MSC", "MAERSK", "ONE", "EVERGREEN",
    "YANG MING", "HAPAG", "COSCO", "HMM", "ZIM",
}

# Short codes that go to queue WITHOUT tracking
NO_TRACK_TO_QUEUE = {"OOCL"}

# CMA CGM patterns (not in Tracking.py's CARRIER_MAP)
CMA_PATTERNS = {"CMA", "CMA CGM", "CMACGM", "CMA-CGM"}


def _is_cma_carrier(carrier_name: str) -> bool:
    """Check if carrier is CMA CGM (not in Tracking.py's CARRIER_MAP)."""
    norm = re.sub(r'[^A-Z0-9]', '', carrier_name.upper())
    for pattern in CMA_PATTERNS:
        clean = re.sub(r'[^A-Z0-9]', '', pattern)
        if clean in norm or norm in clean:
            return True
    return False


def _get_carrier_from_folder(folder_name: str) -> tuple:
    """Read carrier info from MBL.json first, fallback to HBL.
    
    Returns (carrier_name, carrier_code, reference_number) tuple.
    carrier_code may differ from carrier_name when the AI identified the
    carrier from the BL ref prefix (e.g. HUNICORN name but HAPAG LLOYD code).
    """
    try:
        json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
        if not json_dir.exists():
            return "", "", ""

        # Check MBL files first
        mbl_found = False
        for name in ["MBL.json", "MBL1.json", "SHIPPING_ADVICE.json"]:
            p = json_dir / name
            if p.exists():
                mbl_found = True
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                carrier_name = (data.get("carrier_name") or "").strip()
                carrier_code = (data.get("carrier_code") or "").strip()
                ref_number   = (data.get("reference_number") or "").strip()
                if carrier_name or carrier_code:
                    log.info("Carrier from MBL: '%s' (code: %s, file: %s)",
                             carrier_name, carrier_code, name)
                    return carrier_name, carrier_code, ref_number

        if mbl_found:
            log.info("MBL found but has no carrier. Skipping HBL fallback.")
            return "", "", ""

        # Fallback to HBL files
        for p in sorted(json_dir.glob("HBL*.json")):
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            carrier_name = (data.get("carrier_name") or "").strip()
            carrier_code = (data.get("carrier_code") or "").strip()
            ref_number   = (data.get("reference_number") or "").strip()
            if carrier_name or carrier_code:
                log.info("Carrier from HBL: '%s' (code: %s, file: %s)",
                         carrier_name, carrier_code, p.name)
                return carrier_name, carrier_code, ref_number

    except Exception as e:
        log.warning("_get_carrier_from_folder error: %s", e)
    return "", "", ""



def _save_unsupported_fallback(folder_name: str, carrier_name: str):
    """Save unsupported-carrier OI to a local JSON file for review."""
    from datetime import datetime
    fallback_file = cfg.DATA_DIR / "unsupported_carriers.json"
    try:
        existing = []
        if fallback_file.exists():
            with open(fallback_file, "r", encoding="utf-8") as f:
                existing = json.load(f)

        if not any(e.get("folder") == folder_name for e in existing):
            existing.append({
                "folder":    folder_name,
                "carrier":   carrier_name,
                "timestamp": datetime.now().isoformat(),
            })
            with open(fallback_file, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)
            log.info("Fallback saved: %s (carrier: %s)", folder_name, carrier_name)
    except Exception as e:
        log.warning("Fallback save error: %s", e)


# ─── Core dispatch logic ─────────────────────────────────────────────

def _run_tracking_and_enqueue(folder_name: str, result: dict):
    """
    Background task: resolve carrier → track → push to queue.
    Runs inside a thread from tracking_executor.

    Uses Tracking.py's find_carrier_code() for reliable alias resolution:
      MEDITERRANEAN SHIPPING COMPANY → MSC → trackable
      HAPAG-LLOYD AKTIENGESELLSCHAFT → HAPAG → trackable
      ORIENT OVERSEAS CONTAINER LINE → OOCL → queue without tracking
    """
    try:
        from tracking.tracking import find_carrier_code, run_tracking_for_folder

        # Step 1: Resolve carrier info from JSON files on disk
        carrier_name, carrier_code_from_file, ref_from_file = _get_carrier_from_folder(folder_name)
        if not carrier_name:
            carrier_name = (
                result.get("carrier_name")
                or result.get("carrier_code")
                or result.get("carrier")
                or result.get("shipping_line")
                or ""
            ).strip()
            carrier_code_from_file = (result.get("carrier_code") or "").strip()
            ref_from_file = (result.get("reference_number") or "").strip()

        # Step 2: Map to short code.
        # Priority: try carrier_name first, then carrier_code from file
        # (carrier_code is set by _fix_carrier_code from BL ref prefix — more reliable on MBLs
        #  where Shipper box may contain NVOCC name instead of actual ocean carrier)
        short_code = find_carrier_code(carrier_name) if carrier_name else None
        if not short_code and carrier_code_from_file:
            short_code = find_carrier_code(carrier_code_from_file)
            if short_code:
                # carrier_code correctly identifies carrier; update carrier_name to match
                log.info(
                    "%s → carrier_name '%s' unresolved, but carrier_code '%s' resolved to '%s'",
                    folder_name, carrier_name, carrier_code_from_file, short_code,
                )
                carrier_name = carrier_code_from_file  # use code as authoritative name

        # Step 2b: BL reference prefix fallback
        # If still no short_code, try resolving from the reference number prefix in the file.
        # Handles cases like HLCUSZX2605ATUIO → HLC → HAPAG without needing parallel tracking.
        if not short_code:
            ref_upper = (ref_from_file or result.get("reference_number") or "").upper().strip()
            # Import the same prefix table used by the extractor
            from services.extractor import REF_PREFIX_TO_CARRIER
            for prefix, (resolved_name, resolved_code) in REF_PREFIX_TO_CARRIER.items():
                if ref_upper.startswith(prefix):
                    short_code = find_carrier_code(resolved_name)
                    if short_code:
                        log.info(
                            "%s → Resolved carrier from ref prefix '%s': name='%s' code='%s'",
                            folder_name, prefix, resolved_name, short_code,
                        )
                        carrier_name = resolved_name
                        # Patch MBL.json on disk so it shows the correct carrier
                        json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
                        for mname in ["MBL.json", "MBL1.json"]:
                            mp = json_dir / mname
                            if mp.exists():
                                try:
                                    with open(mp, "r", encoding="utf-8") as f: m_data = json.load(f)
                                    if m_data.get("carrier_name") != resolved_name:
                                        m_data["carrier_name"] = resolved_name
                                        m_data["carrier_code"] = resolved_code
                                        with open(mp, "w", encoding="utf-8") as f: json.dump(m_data, f, indent=2)
                                        log.info("Patched %s carrier: '%s' → '%s'",
                                                 mname, carrier_code_from_file or carrier_name, resolved_name)
                                except Exception as ep:
                                    log.warning("Could not patch %s: %s", mname, ep)
                    break


        reference_number = (ref_from_file or result.get("reference_number", "") or "").strip()

        if not short_code and reference_number.upper().startswith("N") and reference_number[1:].isdigit() and len(reference_number) >= 8:
            short_code = "YANG MING"
            carrier_name = "YANG MING"
            result["carrier_name"] = carrier_name
            result["carrier_code"] = "YMJA"
            result["reference_number"] = "YMLU" + reference_number
            reference_number = result["reference_number"]
            json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
            for mname in ["MBL.json", "MBL1.json"]:
                mp = json_dir / mname
                if mp.exists():
                    try:
                        with open(mp, "r", encoding="utf-8") as f: m_data = json.load(f)
                        m_data["carrier_name"] = carrier_name
                        m_data["carrier_code"] = "YMJA"
                        m_data["reference_number"] = reference_number
                        with open(mp, "w", encoding="utf-8") as f: json.dump(m_data, f, indent=2)
                        log.info("Patched %s carrier for Yang Ming 'N' prefix", mname)
                    except Exception as ep:
                        log.warning("Could not patch %s: %s", mname, ep)
        if not short_code and reference_number.startswith("2") and reference_number.isdigit():
            log.info("%s → Unknown carrier with '2' prefix, attempting parallel tracking HAPAG vs MAERSK", folder_name)
            from tracking.tracking import track_shipment_thread_safe
            from concurrent.futures import ThreadPoolExecutor as TPE
            import shutil
            import tempfile as _tmpmod

            containers = []
            for c in result.get("containers", []):
                cno = (c.get("container_no") or "").strip().upper()
                if cno and re.match(r'^[A-Z]{4}\d{6,7}$', cno):
                    containers.append(cno)

            winner = None
            carrier_name_parallel = None

            if containers:
                primary = containers[0]
                final_tracking_path = cfg.SHIPMENTS_DIR / folder_name / "tracking"
                final_tracking_path.mkdir(parents=True, exist_ok=True)

                # Each carrier writes to its own temp dir to avoid file-write collisions
                with _tmpmod.TemporaryDirectory() as _tmpdir:
                    hapag_dir  = Path(_tmpdir) / "hapag"
                    maersk_dir = Path(_tmpdir) / "maersk"
                    hapag_dir.mkdir(); maersk_dir.mkdir()

                    # Run both in parallel; wait for BOTH to finish before deciding
                    with TPE(max_workers=2) as temp_ex:
                        f_hapag  = temp_ex.submit(track_shipment_thread_safe, "HAPAG",  primary, str(hapag_dir),  None)
                        f_maersk = temp_ex.submit(track_shipment_thread_safe, "MAERSK", primary, str(maersk_dir), None)

                        hapag_res  = None
                        maersk_res = None
                        try:
                            hapag_res = f_hapag.result()
                        except Exception as e:
                            log.warning("%s → HAPAG future error: %s", folder_name, e)
                        try:
                            maersk_res = f_maersk.result()
                        except Exception as e:
                            log.warning("%s → MAERSK future error: %s", folder_name, e)

                    def _has_result(r):
                        return bool(r and "error" not in r and r.get("all_events"))

                    # Prefer MAERSK; only fall back to HAPAG if MAERSK has no events
                    winner_dir = None
                    if _has_result(maersk_res):
                        winner = "MAERSK"; winner_dir = maersk_dir
                        log.info("%s → Parallel tracking won by MAERSK (events=%d)",
                                 folder_name, len(maersk_res.get("all_events", [])))
                    elif _has_result(hapag_res):
                        winner = "HAPAG"; winner_dir = hapag_dir
                        log.info("%s → Parallel tracking won by HAPAG (events=%d)",
                                 folder_name, len(hapag_res.get("all_events", [])))
                    else:
                        log.warning("%s → Parallel tracking: neither HAPAG nor MAERSK returned events", folder_name)

                    # Copy winner's result files into the real tracking folder
                    if winner and winner_dir and winner_dir.exists():
                        for src_file in winner_dir.iterdir():
                            try:
                                shutil.copy2(src_file, final_tracking_path / src_file.name)
                            except Exception as e:
                                log.warning("%s → copy tracking file failed: %s", folder_name, e)

            if winner:
                carrier_name_parallel = "HAPAG LLOYD" if winner == "HAPAG" else "MAERSK"
                short_code   = winner
                carrier_name = carrier_name_parallel
                result["carrier_name"] = carrier_name
                result["carrier_code"] = winner
                if reference_number.startswith("2"):
                    prefix = "MAEU" if winner == "MAERSK" else "HLCU"
                    result["reference_number"] = prefix + reference_number

                # Update MBL files on disk
                json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
                for mname in ["MBL.json", "MBL1.json"]:
                    mp = json_dir / mname
                    if mp.exists():
                        try:
                            with open(mp, "r", encoding="utf-8") as f: m_data = json.load(f)
                            m_data["carrier_name"] = carrier_name
                            m_data["carrier_code"] = winner
                            ref = (m_data.get("reference_number") or "").strip()
                            if ref and ref.isdigit() and ref.startswith("2"):
                                prefix = "MAEU" if winner == "MAERSK" else "HLCU"
                                m_data["reference_number"] = prefix + ref
                            with open(mp, "w", encoding="utf-8") as f: json.dump(m_data, f, indent=2)
                            log.info("Updated %s with successful parallel carrier %s and prefix", mname, winner)
                        except Exception as e:
                            log.error("Failed to update %s: %s", mname, e)

                push_to_queue(folder_name, folder_name, result)
                add_log("WORKER", f"{folder_name}: parallel tracking succeeded ({carrier_name}) — queued")
                with _active_lock:
                    _active_folders.discard(folder_name)
                return

        log.info("Dispatch: folder=%s, carrier='%s', code=%s, trackable=%s",
                 folder_name, carrier_name, short_code,
                 short_code in TRACKABLE_CARRIERS if short_code else False)

        # Step 3: Route based on carrier
        if short_code and short_code in TRACKABLE_CARRIERS:
            # ── SUPPORTED: track then queue ──
            log.info("%s → tracking + queue (carrier: %s)", folder_name, short_code)
            add_log("TRACKING", f"{folder_name}: starting tracking ({carrier_name})")

            for attempt in range(1, 3):
                try:
                    run_tracking_for_folder(folder_name, str(cfg.SHIPMENTS_DIR), add_log)
                    break
                except Exception as e:
                    log.error("Tracking attempt %d failed for %s: %s", attempt, folder_name, e)
                    if attempt < 2:
                        time.sleep(2)

            push_to_queue(folder_name, folder_name, result)

        elif (short_code and short_code in NO_TRACK_TO_QUEUE) or _is_cma_carrier(carrier_name):
            # ── OOCL / CMA / ZIM: queue WITHOUT tracking ──
            log.info("%s → queue only, no tracking (carrier: %s)", folder_name, carrier_name)
            push_to_queue(folder_name, folder_name, result)
            add_log("WORKER", f"{folder_name}: queued without tracking ({carrier_name})")

        else:
            # ── UNKNOWN: fallback + queue ──
            log.info("%s → unsupported carrier '%s', fallback + queue", folder_name, carrier_name)
            _save_unsupported_fallback(folder_name, carrier_name)
            push_to_queue(folder_name, folder_name, result)
            add_log("WORKER", f"{folder_name}: unsupported carrier '{carrier_name}' — queued")

    except Exception as e:
        log.error("Tracking dispatch failed for %s: %s", folder_name, e)
        # Still push to queue so it's not lost
        try:
            push_to_queue(folder_name, folder_name, result)
        except Exception:
            pass
    finally:
        with _active_lock:
            _active_folders.discard(folder_name)


def dispatch_tracking(folder_name: str, extraction_result: dict):
    """
    Fire-and-forget: submit tracking to thread pool.
    Returns immediately — does NOT block the caller.

    Call this after PDF extraction completes for a folder.
    The thread will: resolve carrier → track → push to queue.
    """
    with _active_lock:
        if folder_name in _active_folders:
            log.info("Tracking already active for %s, skipping", folder_name)
            return False
        _active_folders.add(folder_name)

    tracking_executor.submit(_run_tracking_and_enqueue, folder_name, extraction_result)
    log.info("Tracking dispatched for %s (async)", folder_name)
    return True