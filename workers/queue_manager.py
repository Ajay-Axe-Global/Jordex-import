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

_queue_lock   = threading.Lock()
_tracker_lock = threading.Lock()
_log_lock     = threading.Lock()
_mode_lock    = threading.Lock()


# ══════════════════════════════════════════════════════════════════════
#  QUEUE — Processing queue for Jordex import
# ══════════════════════════════════════════════════════════════════════

def load_queue() -> list:
    """Load the processing queue from disk. Returns [] on any error."""
    with _queue_lock:
        if cfg.QUEUE_FILE.exists():
            try:
                with open(cfg.QUEUE_FILE, "r") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                log.warning("Queue file corrupted, returning empty list")
                return []
        return []


def save_queue(data: list):
    """Persist the processing queue to disk."""
    with _queue_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.QUEUE_FILE, "w") as f:
            json.dump(data, f, indent=2)


def push_to_queue(oi_number: str, folder: str, extraction_data: dict):
    """
    Add an extracted shipment to the processing queue.
    Skips if oi_number is already present (idempotent).
    """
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
    return True


def remove_from_queue(oi_number: str) -> int:
    """Remove an item by oi_number. Returns remaining count."""
    queue = load_queue()
    queue = [q for q in queue if q.get("oi_number") != oi_number and q.get("folder") != oi_number]
    save_queue(queue)
    return len(queue)


def get_pending_items() -> list:
    """Return only items with status='pending'."""
    return [q for q in load_queue() if q.get("status") == "pending"]


def get_update_items() -> list:
    """Return only items with status='queued_update'."""
    return [q for q in load_queue() if q.get("status") == "queued_update"]


def update_item_status(oi_number: str, status: str, **extra):
    """Update status of a queue item and save."""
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
                with open(cfg.TRACKER_FILE, "r") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                log.warning("Tracker file corrupted, returning empty dict")
                return {}
        return {}


def save_tracker(data: dict):
    """Persist the tracker to disk."""
    with _tracker_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.TRACKER_FILE, "w") as f:
            json.dump(data, f, indent=2)


def update_tracker(msg_id: str, **fields):
    """Update a single tracker entry and save."""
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
                with open(cfg.LOG_FILE, "r") as f:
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
        with open(cfg.LOG_FILE, "w") as f:
            json.dump(logs, f, indent=2)

    log.info("[%s] %s", action, detail)


def get_logs(limit: int = 50) -> list:
    """Read the most recent activity log entries."""
    with _log_lock:
        if cfg.LOG_FILE.exists():
            try:
                with open(cfg.LOG_FILE, "r") as f:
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
                with open(cfg.WORKER_MODE_FILE, "r") as f:
                    data = json.load(f)
                    return data.get("mode", "manual")
            except (json.JSONDecodeError, IOError):
                pass
        return "manual"


def save_mode(mode: str):
    """Persist worker mode to disk."""
    with _mode_lock:
        cfg.DATA_DIR.mkdir(exist_ok=True)
        with open(cfg.WORKER_MODE_FILE, "w") as f:
            json.dump({"mode": mode, "updated": datetime.now().isoformat()}, f)


# ══════════════════════════════════════════════════════════════════════
#  IMPORT SETTINGS — Approve mode etc.
# ══════════════════════════════════════════════════════════════════════

def load_settings() -> dict:
    """Load import process settings."""
    if cfg.SETTINGS_FILE.exists():
        try:
            with open(cfg.SETTINGS_FILE, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return {"approve_mode": "user"}


def save_settings(data: dict):
    """Persist import process settings."""
    cfg.DATA_DIR.mkdir(exist_ok=True)
    with open(cfg.SETTINGS_FILE, "w") as f:
        json.dump(data, f, indent=2)