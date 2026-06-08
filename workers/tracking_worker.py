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
    "YANG MING", "HAPAG", "COSCO", "HMM",
}

# Short codes that go to queue WITHOUT tracking
NO_TRACK_TO_QUEUE = {"OOCL", "ZIM"}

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


def _get_carrier_from_folder(folder_name: str) -> str:
    """Read carrier name from MBL.json first, fallback to HBL."""
    try:
        json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
        if not json_dir.exists():
            return ""

        # Check MBL files first
        for name in ["MBL.json", "MBL1.json"]:
            p = json_dir / name
            if p.exists():
                with open(p, "r") as f:
                    data = json.load(f)
                carrier = (
                    data.get("carrier_name")
                    or data.get("carrier_code")
                    or data.get("carrier")
                    or data.get("shipping_line")
                    or ""
                ).strip()
                if carrier:
                    log.info("Carrier from MBL: '%s' (file: %s)", carrier, name)
                    return carrier

        # Fallback to HBL files
        for p in sorted(json_dir.glob("HBL*.json")):
            with open(p, "r") as f:
                data = json.load(f)
            carrier = (
                data.get("carrier_name")
                or data.get("carrier_code")
                or data.get("carrier")
                or data.get("shipping_line")
                or ""
            ).strip()
            if carrier:
                log.info("Carrier from HBL: '%s' (file: %s)", carrier, p.name)
                return carrier

    except Exception as e:
        log.warning("_get_carrier_from_folder error: %s", e)
    return ""


def _save_unsupported_fallback(folder_name: str, carrier_name: str):
    """Save unsupported-carrier OI to a local JSON file for review."""
    from datetime import datetime
    fallback_file = cfg.DATA_DIR / "unsupported_carriers.json"
    try:
        existing = []
        if fallback_file.exists():
            with open(fallback_file, "r") as f:
                existing = json.load(f)

        if not any(e.get("folder") == folder_name for e in existing):
            existing.append({
                "folder":    folder_name,
                "carrier":   carrier_name,
                "timestamp": datetime.now().isoformat(),
            })
            with open(fallback_file, "w") as f:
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

        # Step 1: Resolve carrier name
        carrier_name = _get_carrier_from_folder(folder_name)
        if not carrier_name:
            carrier_name = (
                result.get("carrier_name")
                or result.get("carrier_code")
                or result.get("carrier")
                or result.get("shipping_line")
                or ""
            ).strip()

        # Step 2: Map to short code
        short_code = find_carrier_code(carrier_name) if carrier_name else None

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