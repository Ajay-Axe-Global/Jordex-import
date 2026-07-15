"""
workers/queue_manager.py — Runtime state persistence
=====================================================
Manages all JSON data files: queue, tracker, activity log, worker mode.
Thread-safe with dedicated locks per resource.

Usage:
    from workers.queue_manager import (
        load_queue, save_queue, push_to_queue,
        load_tracker, save_tracker,
        add_log, get_logs,
        load_mode, save_mode,
    )
"""

import json
import threading
from datetime import datetime

from config import cfg, get_logger

log = get_logger(__name__)

# ─── Thread locks (one per resource) ─────────────────────────────────

_queue_lock   = threading.RLock()
_tracker_lock = threading.RLock()
_log_lock     = threading.RLock()
_mode_lock    = threading.RLock()


# ══════════════════════════════════════════════════════════════════════
#  QUEUE — Processing queue for Jordex import
# ══════════════════════════════════════════════════════════════════════

def load_queue() -> list:
    """Load the processing queue from disk. Returns [] on any error."""
    with _queue_lock:
        if cfg.QUEUE_FILE.exists():
            try:
                with open(cfg.QUEUE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                import shutil
                corrupt_path = cfg.QUEUE_FILE.with_suffix('.json.corrupted')
                try:
                    shutil.copy(cfg.QUEUE_FILE, corrupt_path)
                except Exception:
                    pass
                log.warning("Queue file corrupted, backed up to %s. Returning empty list", corrupt_path)
                return []
        return []


def save_queue(data: list):
    """Persist the processing queue to disk."""
    with _queue_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.QUEUE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def push_to_queue(oi_number: str, folder: str, extraction_data: dict):
    """
    Add an extracted shipment to the processing queue.
    Skips if oi_number is already present (idempotent).
    """
    with _queue_lock:
        queue = load_queue()

        if any(item["oi_number"] == oi_number for item in queue):
            log.info("Queue: %s already queued, skipping", oi_number)
            return False

        queue.append({
            "oi_number":  oi_number,
            "folder":     folder,
            "status":     "pending",
            "queued_at":  datetime.now().isoformat(),
            "extraction_summary": {
                "document_type":    extraction_data.get("document_type"),
                "bl_type":          extraction_data.get("bl_type"),
                "reference_number": extraction_data.get("reference_number"),
                "vessel":           extraction_data.get("vessel"),
                "port_of_loading":  extraction_data.get("port_of_loading"),
                "port_of_discharge":extraction_data.get("port_of_discharge"),
                "consignee":        extraction_data.get("consignee"),
                "containers":       len(extraction_data.get("containers", [])),
            },
        })
        save_queue(queue)
        log.info("Queue: pushed %s", oi_number)

        # ── Track in SQLite (non-critical) ────────────────────────
        try:
            from services.db import upsert_oi
            upsert_oi(
                oi_number,
                status='pending',
                carrier=extraction_data.get('carrier_code') or extraction_data.get('carrier_name') or '',
                pol=extraction_data.get('port_of_loading') or '',
                pod=extraction_data.get('port_of_discharge') or '',
                vessel=extraction_data.get('vessel') or '',
                queued_at=datetime.now().isoformat(),
            )
        except Exception as _e:
            log.debug("upsert_oi pending failed (non-critical): %s", _e)

        return True


def remove_from_queue(oi_number: str) -> int:
    """Remove an item by oi_number. Returns remaining count."""
    with _queue_lock:
        queue = load_queue()
        queue = [q for q in queue if q.get("oi_number") != oi_number and q.get("folder") != oi_number]
        save_queue(queue)
        return len(queue)
    return len(queue)


def get_pending_items() -> list:
    """Return only items with status='pending'."""
    return [q for q in load_queue() if q.get("status") == "pending"]


def recover_pending_queue():
    """
    Scan Shipments directory for folders that have been extracted (e.g. have HBL/MBL JSONs)
    but lack Comparison_Result.json. Ensure they are in the queue with status 'pending'.
    This prevents items from getting lost if queue.json is corrupted or the server restarts.
    """
    with _queue_lock:
        queue = load_queue()
        changed = False
    
    if not cfg.SHIPMENTS_DIR.exists():
        return
        
    for folder in cfg.SHIPMENTS_DIR.iterdir():
        if not folder.is_dir():
            continue
            
        json_dir = folder / "json"
        if not json_dir.exists():
            continue
            
        has_extraction = any(
            f.is_file() and (f.name.upper().startswith("HBL") or f.name.upper().startswith("MBL"))
            for f in json_dir.iterdir()
        )
        
        has_comparison = (json_dir / "Comparison_Result.json").exists()
        oi_number = folder.name
        
        # Check if it's already in the queue
        queue_item = None
        for item in queue:
            if item.get("folder") == oi_number or item.get("oi_number") == oi_number:
                queue_item = item
                break
                
        if has_extraction and not has_comparison:
            if queue_item:
                # If it's marked anything other than pending/queued_update/lcl/not_found, reset to pending
                if queue_item.get("status") not in ["pending", "queued_update", "lcl", "not_found"]:
                    queue_item["status"] = "pending"
                    changed = True
            else:
                queue.append({
                    "oi_number": oi_number,
                    "folder": oi_number,
                    "status": "pending",
                    "queued_at": datetime.now().isoformat(),
                    "extraction_summary": {}
                })
                changed = True
                log.info("Queue Recovery: Re-queued orphaned shipment %s", oi_number)
                try:
                    from services.db import upsert_oi
                    upsert_oi(oi_number, status='pending', queued_at=datetime.now().isoformat())
                except Exception: pass
        elif has_comparison:
            # If it has comparison but is stuck in pending or queued_update
            if queue_item and queue_item.get("status") in ["pending", "queued_update"]:
                queue_item["status"] = "scraped"
                changed = True
            
            # Revert any stuck "UPDATING" statuses inside Comparison_Result.json
            comp_path = json_dir / "Comparison_Result.json"
            try:
                import json
                with open(comp_path, "r", encoding="utf-8") as f:
                    comp_data = json.load(f)
                
                comp_changed = False
                for tab in ["Parties", "Carrier", "Compliance", "Cargo", "Routing"]:
                    if tab not in comp_data: continue
                    if tab in ["Parties", "Carrier", "Compliance"]:
                        for f_obj in comp_data[tab]:
                            if f_obj.get("status") == "UPDATING":
                                f_obj["status"] = "MISMATCH"
                                comp_changed = True
                    else:
                        for c in comp_data[tab]:
                            for f_obj in c.get("fields", []):
                                if f_obj.get("status") == "UPDATING":
                                    f_obj["status"] = "MISMATCH"
                                    comp_changed = True
                
                if comp_changed:
                    with open(comp_path, "w", encoding="utf-8") as f:
                        json.dump(comp_data, f, indent=2)
                    log.info("Queue Recovery: Reverted stuck UPDATING status in %s", oi_number)
            except Exception as e:
                pass

    if changed:
        save_queue(queue)
        log.info("Queue Recovery: Successfully synced pending queue with filesystem")


def get_update_items() -> list:
    """Return only items with status='queued_update'."""
    return [q for q in load_queue() if q.get("status") == "queued_update"]


def update_item_status(oi_number: str, status: str, **extra):
    """Update status of a queue item and save."""
    with _queue_lock:
        queue = load_queue()
        for item in queue:
            if item.get("oi_number") == oi_number or item.get("folder") == oi_number:
                item["status"] = status
                for k, v in extra.items():
                    item[k] = v
                break
        save_queue(queue)


# ══════════════════════════════════════════════════════════════════════
#  TRACKER — Tracks which Gmail messages have been processed
# ══════════════════════════════════════════════════════════════════════

def load_tracker() -> dict:
    """Load email processing tracker. Returns {} on any error."""
    with _tracker_lock:
        if cfg.TRACKER_FILE.exists():
            try:
                with open(cfg.TRACKER_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                log.warning("Tracker file corrupted, returning empty dict")
                return {}
        return {}


def save_tracker(data: dict):
    """Persist the tracker to disk."""
    with _tracker_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.TRACKER_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def update_tracker(msg_id: str, **fields):
    """Update a single tracker entry and save."""
    with _tracker_lock:
        tracker = load_tracker()
        if msg_id not in tracker:
            tracker[msg_id] = {}
        tracker[msg_id].update(fields)
        save_tracker(tracker)


# ══════════════════════════════════════════════════════════════════════
#  ACTIVITY LOG — Append-only log visible in dashboard
# ══════════════════════════════════════════════════════════════════════

def add_log(action: str, detail: str = ""):
    """Add an entry to the activity log (newest first)."""
    with _log_lock:
        logs = []
        try:
            if cfg.LOG_FILE.exists():
                with open(cfg.LOG_FILE, "r", encoding="utf-8") as f:
                    logs = json.load(f)
        except (json.JSONDecodeError, ValueError, IOError):
            logs = []

        logs.insert(0, {
            "timestamp": datetime.now().isoformat(),
            "action":    action,
            "detail":    detail,
        })
        logs = logs[:cfg.LOG_MAX_LINES]

        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(logs, f, indent=2)

    log.info("[%s] %s", action, detail)


def get_logs(limit: int = 50) -> list:
    """Read the most recent activity log entries."""
    with _log_lock:
        if cfg.LOG_FILE.exists():
            try:
                with open(cfg.LOG_FILE, "r", encoding="utf-8") as f:
                    logs = json.load(f)
                    return logs[:limit]
            except (json.JSONDecodeError, ValueError, IOError):
                return [{"timestamp": datetime.now().isoformat(),
                         "action": "ERROR", "detail": "Log file corrupted"}]
        return []


# ══════════════════════════════════════════════════════════════════════
#  WORKER MODE — Persist auto/manual mode across restarts
# ══════════════════════════════════════════════════════════════════════

def load_mode() -> str:
    """Load persisted worker mode. Returns 'manual' or 'auto'."""
    with _mode_lock:
        if cfg.WORKER_MODE_FILE.exists():
            try:
                with open(cfg.WORKER_MODE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data.get("mode", "manual")
            except (json.JSONDecodeError, IOError):
                pass
        return "manual"


def save_mode(mode: str):
    """Persist worker mode to disk."""
    with _mode_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.WORKER_MODE_FILE, "w", encoding="utf-8") as f:
            json.dump({"mode": mode, "updated": datetime.now().isoformat()}, f)


# ══════════════════════════════════════════════════════════════════════
#  IMPORT SETTINGS — Approve mode etc.
# ══════════════════════════════════════════════════════════════════════

def load_settings() -> dict:
    """Load import process settings."""
    if cfg.SETTINGS_FILE.exists():
        try:
            with open(cfg.SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return {"approve_mode": "user"}


def save_settings(data: dict):
    """Persist import process settings."""
    cfg.DATA_DIR.mkdir(exist_ok=True)
    with open(cfg.SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)