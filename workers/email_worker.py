"""
workers/email_worker.py — Background email processing worker
=============================================================
Runs in a daemon thread. Every WORKER_INTERVAL seconds:
  1. Fetches unprocessed IMPORT emails from Gmail
  2. Downloads PDF attachments
  3. Extracts ALL PDFs in parallel (up to MAX_EXTRACTION_THREADS)
  4. Renames files to HBL/MBL convention
  5. Dispatches tracking ASYNC (doesn't wait — moves to next email)

Usage:
    from workers.email_worker import start_worker, stop_worker, get_status, run_extraction_cycle
"""

import os
import re
import json
import time
import base64
import threading
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import cfg, get_logger
from workers.queue_manager import (
    load_tracker, save_tracker, update_tracker,
    add_log, load_mode, save_mode,
)
from workers.tracking_worker import dispatch_tracking

log = get_logger(__name__)

# ─── Worker state (shared with Flask via module-level dict) ──────────

_stop_event = threading.Event()

worker_status = {
    "running":         False,
    "last_run":        None,
    "last_result":     None,
    "current_task":    "Idle",
    "processed_count": 0,
    "next_run":        None,
    "mode":            "manual",
}


def get_status() -> dict:
    """Return current worker status for the API."""
    from workers.tracking_worker import get_active_tracking
    s = dict(worker_status)
    disk_mode = load_mode()
    s["mode"] = s["mode"] if s["mode"] in ("stopping", "stopped") else disk_mode
    s["tracking_active"] = get_active_tracking()
    return s


# ══════════════════════════════════════════════════════════════════════
#  PARALLEL PDF EXTRACTION
# ══════════════════════════════════════════════════════════════════════

# Container pattern for validation
_CONTAINER_PATTERN = re.compile(r'[A-Z]{4}\d{7}')


def _extract_single_pdf(pdf_path: Path) -> dict:
    """
    Extract one PDF via Gemini. Returns the extraction result dict.
    Runs inside a thread — must be fully self-contained.
    """
    from services.extractor import extract_document
    try:
        result = extract_document(str(pdf_path))
        return {"file": pdf_path.name, "result": result, "error": None}
    except Exception as e:
        log.error("Extraction failed for %s: %s", pdf_path.name, e)
        return {"file": pdf_path.name, "result": None, "error": str(e)}


def _extract_all_pdfs_parallel(pdf_files: list) -> list:
    """
    Extract multiple PDFs in parallel using ThreadPoolExecutor.
    Max threads = cfg.WORKER_MAX_EXTRACTION_THREADS (default 3).
    Returns list of {file, result, error} dicts in completion order.
    """
    if not pdf_files:
        return []

    max_threads = min(cfg.WORKER_MAX_EXTRACTION_THREADS, len(pdf_files))
    results = []

    log.info("Extracting %d PDF(s) with %d parallel thread(s)", len(pdf_files), max_threads)

    with ThreadPoolExecutor(max_workers=max_threads) as pool:
        futures = {pool.submit(_extract_single_pdf, pdf): pdf for pdf in pdf_files}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                pdf = futures[future]
                results.append({"file": pdf.name, "result": None, "error": str(e)})

    return results


# ══════════════════════════════════════════════════════════════════════
#  FILE RENAMING + CLASSIFICATION
# ══════════════════════════════════════════════════════════════════════

def _process_extraction_results(folder_name: str, extraction_results: list) -> dict:
    """
    Take parallel extraction results, rename files to HBL/MBL convention,
    save JSONs, handle non-BL documents. Returns summary dict.

    This replaces the old extract_folder_logic from mail.py.
    """
    shipment_path = cfg.SHIPMENTS_DIR / folder_name
    files_path    = shipment_path / "files"
    json_path     = shipment_path / "json"
    json_path.mkdir(parents=True, exist_ok=True)

    # Clean old JSON files
    for f in json_path.glob("*.json"):
        try:
            f.unlink()
        except Exception:
            pass

    results  = {}
    skipped  = []
    file_map = {}
    hbl_count = 0
    mbl_count = 0

    for ext_result in extraction_results:
        pdf_name = ext_result["file"]
        result   = ext_result["result"]
        error    = ext_result["error"]
        pdf_file = files_path / pdf_name

        if error or not result:
            add_log("ERROR", f"Extraction failed for {pdf_name}: {error}")
            results[pdf_name] = {"error": error}
            continue

        # ── Non-BL document (skip=true) ──
        if result.get("skip"):
            doc_title = result.get("document_title") or result.get("document_type") or "OTHER_DOCUMENT"
            add_log("DOC", f"{pdf_name} is '{doc_title}' (non-BL)")

            safe_title = re.sub(r'[^A-Z0-9]', '_', doc_title.upper().strip())
            safe_title = re.sub(r'_+', '_', safe_title).strip('_') or "OTHER_DOCUMENT"

            # Deduplicate
            existing_stems = [f.stem.upper() for f in json_path.glob("*.json")]
            base_title = safe_title
            counter = 1
            while safe_title in existing_stems:
                counter += 1
                safe_title = f"{base_title}{counter}"

            doc_json = {
                "document_type":    doc_title,
                "document_title":   doc_title,
                "skip":             True,
                "original_filename": pdf_name,
            }
            with open(json_path / f"{safe_title}.json", "w", encoding="utf-8") as f:
                json.dump(doc_json, f, indent=2)

            # Rename PDF
            new_pdf_name = f"{safe_title}{pdf_file.suffix}"
            if pdf_file.exists() and pdf_name != new_pdf_name:
                try:
                    file_map[new_pdf_name] = {"doc_type": doc_title, "doc_name": pdf_name}
                    pdf_file.rename(files_path / new_pdf_name)
                except Exception:
                    pass

            results[f"{safe_title}.json"] = doc_json
            skipped.append({"file": pdf_name, "document_title": doc_title})
            continue

        # ── BL document ──
        doc_type = (result.get("document_type") or "").upper()

        if "HOUSE" in doc_type:
            hbl_count += 1
            new_base = f"HBL{'' if hbl_count == 1 else hbl_count}"
        elif "MASTER" in doc_type:
            mbl_count += 1
            new_base = f"MBL{'' if mbl_count == 1 else mbl_count}"
        elif "SHIPPING ADVICE" in doc_type:
            new_base = "SHIPPING_ADVICE"
        else:
            # Non-BL that wasn't flagged as skip — save classification anyway
            doc_title = result.get("document_type") or "OTHER_DOCUMENT"
            safe_title = re.sub(r'[^A-Z0-9]', '_', doc_title.upper().strip())
            safe_title = re.sub(r'_+', '_', safe_title).strip('_') or "OTHER_DOCUMENT"

            existing_stems = [f.stem.upper() for f in json_path.glob("*.json")]
            base_title = safe_title
            counter = 1
            while safe_title in existing_stems:
                counter += 1
                safe_title = f"{base_title}{counter}"

            doc_json = {
                "document_type":    doc_title,
                "document_title":   doc_title,
                "skip":             True,
                "original_filename": pdf_name,
            }
            with open(json_path / f"{safe_title}.json", "w", encoding="utf-8") as f:
                json.dump(doc_json, f, indent=2)

            if pdf_file.exists() and pdf_name != f"{safe_title}{pdf_file.suffix}":
                try:
                    file_map[f"{safe_title}{pdf_file.suffix}"] = {"doc_type": doc_title, "doc_name": pdf_name}
                    pdf_file.rename(files_path / f"{safe_title}{pdf_file.suffix}")
                except Exception:
                    pass

            results[f"{safe_title}.json"] = doc_json
            skipped.append({"file": pdf_name, "document_title": doc_title})
            continue

        # Save JSON
        with open(json_path / f"{new_base}.json", "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        results[f"{new_base}.json"] = result
        add_log("EXTRACTED", f"{new_base}.json saved ({doc_type})")

        # Rename PDF
        new_pdf_name = f"{new_base}{pdf_file.suffix}"
        if pdf_file.exists() and pdf_name != new_pdf_name:
            try:
                file_map[new_pdf_name] = {"doc_type": doc_type, "doc_name": pdf_name}
                pdf_file.rename(files_path / new_pdf_name)
            except Exception:
                pass

    # Handle HBL→HBL1 / MBL→MBL1 renaming for multi-BL
    for prefix, count in [("HBL", hbl_count), ("MBL", mbl_count)]:
        if count > 1:
            for ext, directory in [(".json", json_path), (".pdf", files_path)]:
                old = directory / f"{prefix}{ext}"
                new = directory / f"{prefix}1{ext}"
                if old.exists() and not new.exists():
                    try:
                        old.rename(new)
                    except Exception:
                        pass
            if f"{prefix}.json" in results:
                results[f"{prefix}1.json"] = results.pop(f"{prefix}.json")
            if f"{prefix}.pdf" in file_map:
                file_map[f"{prefix}1.pdf"] = file_map.pop(f"{prefix}.pdf")

    # Save file_map.json
    try:
        with open(shipment_path / "file_map.json", "w", encoding="utf-8") as f:
            json.dump(file_map, f, indent=2)
    except Exception:
        pass

    # Save is_direct flag for MBLs if no HBLs exist
    is_direct = (mbl_count > 0 and hbl_count == 0)
    if is_direct:
        for k, v in results.items():
            if k.startswith("MBL") and isinstance(v, dict):
                v["is_direct"] = True

    # Removed MBL to HBL container injection so HBL uses its own extracted containers

    return {"results": results, "skipped": skipped}


# ══════════════════════════════════════════════════════════════════════
#  SINGLE EXTRACTION CYCLE
# ══════════════════════════════════════════════════════════════════════

def run_extraction_cycle(app=None):
    """
    One cycle: fetch unprocessed emails → download PDFs → parallel extract → async track.
    Returns number of emails processed.
    """
    import requests as http_requests

    worker_status["last_run"] = datetime.now().isoformat()
    worker_status["current_task"] = "Fetching emails..."

    # Get valid Gmail token
    from services.gmail import get_valid_token
    token = get_valid_token()
    if not token:
        log.warning("No valid Gmail token, skipping cycle")
        worker_status["last_result"] = "no_token"
        return 0

    tracker = load_tracker()
    processed_ids = set(tracker.keys())
    headers = {"Authorization": f"Bearer {token}"}

    # Fetch unstarred IMPORT emails
    params = {
        "maxResults": 20,
        "q": "label:IMPORT -is:starred",
    }
    resp = http_requests.get(
        f"{cfg.GMAIL_API_BASE}/users/me/messages",
        headers=headers, params=params,
    )
    if resp.status_code != 200:
        log.warning("Gmail API error %d", resp.status_code)
        worker_status["last_result"] = f"gmail_error_{resp.status_code}"
        return 0

    messages = resp.json().get("messages", [])

    # Filter already processed
    unprocessed = [
        m for m in messages
        if m["id"] not in processed_ids
        or tracker.get(m["id"], {}).get("status") not in ("done",)
    ]
    batch = unprocessed[:cfg.WORKER_BATCH_SIZE]

    if not batch:
        log.info("No new unstarred emails to process")
        worker_status["last_result"] = "no_new_emails"
        worker_status["current_task"] = "Idle"
        return 0

    log.info("Processing %d unstarred email(s)", len(batch))
    worker_status["current_task"] = f"Processing {len(batch)} emails..."
    count = 0

    for msg_ref in batch:
        msg_id = msg_ref["id"]
        try:
            # Fetch full message
            msg_resp = http_requests.get(
                f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}",
                headers=headers, params={"format": "full"},
            )
            if msg_resp.status_code != 200:
                continue

            msg_data = msg_resp.json()

            # Skip starred
            if "STARRED" in msg_data.get("labelIds", []):
                continue

            # Parse headers
            from services.gmail import parse_header, parse_sender, extract_oi_number, get_attachments_info
            hdrs = msg_data.get("payload", {}).get("headers", [])
            subject = parse_header(hdrs, "Subject") or ""
            from_raw = parse_header(hdrs, "From")
            sender_name, _ = parse_sender(from_raw)

            folder_name = extract_oi_number(subject) or f"MAIL_{msg_id[:12]}"
            if folder_name.startswith("MAIL_"):
                log.info("Skipping email %s — no OI found in subject", msg_id[:12])
                from workers.queue_manager import update_tracker
                update_tracker(
                    msg_id,
                    status="done",
                    folder=folder_name,
                    subject=subject,
                    **{"from": sender_name},
                    files=[],
                    timestamp=datetime.now().isoformat(),
                    extracted=False,
                    error="No OI in subject"
                )
                continue

            worker_status["current_task"] = f"Processing {folder_name}..."

            # Create directories
            files_path = cfg.SHIPMENTS_DIR / folder_name / "files"
            json_path  = cfg.SHIPMENTS_DIR / folder_name / "json"

            # Clean existing files if folder already has documents (e.g. 2nd email for same OI)
            if files_path.exists() and any(files_path.iterdir()):
                log.info("Folder %s already has files — cleaning before new download", folder_name)
                for old_file in files_path.iterdir():
                    try:
                        old_file.unlink()
                    except Exception:
                        pass

            files_path.mkdir(parents=True, exist_ok=True)
            json_path.mkdir(parents=True, exist_ok=True)


            # Download PDF/DOC/DOCX attachments
            SUPPORTED_EXTS = (".pdf", ".docx", ".doc")
            IMAGE_EXTS = (".jpg", ".jpeg", ".png")
            BL_KEYWORDS = ("HBL", "OHBL", "MBL", "OMBL", "MBOL", "HBOL",
                "BL", "B/L", "WAYBILL", "SWB", "BOL")

            def _is_bl_image(filename):
                """Check if an image file is likely a BL document based on filename."""
                name_upper = filename.upper().rsplit(".", 1)[0]  # strip extension
                return any(kw in name_upper for kw in BL_KEYWORDS)
            
            attachments = get_attachments_info(msg_data.get("payload", {}), msg_id)
            doc_files = [
                a for a in attachments
                if a["name"].lower().endswith(SUPPORTED_EXTS)
                or (a["name"].lower().endswith(IMAGE_EXTS) and _is_bl_image(a["name"]))
            ]

            if not doc_files:
                update_tracker(msg_id, status="no_pdfs", folder=folder_name,
                              subject=subject, **{"from": sender_name},
                              files=[], timestamp=datetime.now().isoformat())
                continue

            saved_files = []
            for att in doc_files:
                file_data = None
                if att.get("attachmentId"):
                    att_resp = http_requests.get(
                        f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/attachments/{att['attachmentId']}",
                        headers=headers,
                    )
                    if att_resp.status_code == 200:
                        file_data = base64.urlsafe_b64decode(att_resp.json().get("data", ""))
                elif att.get("data"):
                    file_data = base64.urlsafe_b64decode(att["data"])

                if file_data:
                    fp = files_path / att["name"]
                    with open(fp, "wb") as f:
                        f.write(file_data)
                    saved_files.append(att["name"])

            if not saved_files:
                continue

            add_log("FILES", f"{len(saved_files)} documents saved to {folder_name}")

            # ── DOCX to PDF Conversion ──
            converted_paths = []
            for name in saved_files:
                path = files_path / name
                if path.suffix.lower() in (".docx", ".doc"):
                    try:
                        from services.extractor import _docx_to_pdf
                        pdf_path = Path(_docx_to_pdf(str(path)))
                        converted_paths.append(pdf_path)
                        log.info("Converted %s → %s", path.name, pdf_path.name)
                    except Exception as e:
                        log.error("DOCX conversion failed for %s: %s", path.name, e)
                        converted_paths.append(path)  # Try raw anyway, will likely fail in extraction
                else:
                    converted_paths.append(path)

            # ── PARALLEL EXTRACTION ──
            worker_status["current_task"] = f"Extracting {folder_name} ({len(converted_paths)} documents)..."
            extraction_results = _extract_all_pdfs_parallel(converted_paths)

            # Process results: rename, classify, save JSONs
            processed = _process_extraction_results(folder_name, extraction_results)
            results_dict = processed.get("results", {})
            has_valid_bl = any(
                (k.startswith(("HBL", "MBL")) or k.startswith("SHIPPING_ADVICE")) and k.endswith(".json") and not v.get("error") and not v.get("skip")
                for k, v in results_dict.items()
                if isinstance(v, dict)
            )

            # Update tracker
            update_tracker(msg_id,
                          status="done" if has_valid_bl else ("files_saved" if results_dict else "no_pdfs"),
                          folder=folder_name, subject=subject,
                          **{"from": sender_name},
                          files=saved_files,
                          timestamp=datetime.now().isoformat(),
                          extracted=has_valid_bl)

            # ── ASYNC TRACKING DISPATCH (fire and forget) ──
            if has_valid_bl:
                valid_result = None
                
                # PREFER MBL OVER HBL for valid_result
                for k in ["MBL.json", "MBL1.json", "SHIPPING_ADVICE.json"]:
                    if k in results_dict:
                        res = results_dict[k]
                        if isinstance(res, dict) and not res.get("error") and not res.get("skip"):
                            valid_result = res
                            break
                
                # Fallback to any valid result if no MBL found
                if not valid_result:
                    for res in results_dict.values():
                        if isinstance(res, dict) and not res.get("error") and not res.get("skip"):
                            valid_result = res
                            break

                if valid_result:
                    dispatch_tracking(folder_name, valid_result)

            add_log("WORKER", f"Processed {folder_name}: {len(saved_files)} PDFs")
            count += 1

        except Exception as e:
            log.error("Error processing email %s: %s", msg_id[:12], e)

    worker_status["processed_count"] += count
    worker_status["last_result"] = f"processed_{count}"
    worker_status["current_task"] = "Idle"
    return count


# ══════════════════════════════════════════════════════════════════════
#  WORKER LOOP + CONTROL
# ══════════════════════════════════════════════════════════════════════

def _worker_loop(app):
    """Continuous loop that runs extraction every WORKER_INTERVAL seconds."""
    log.info("Worker loop started (interval=%ds, batch=%d)",
             cfg.WORKER_INTERVAL, cfg.WORKER_BATCH_SIZE)
    worker_status["running"] = True
    worker_status["mode"] = "auto"

    while not _stop_event.is_set():
        worker_status["next_run"] = datetime.now().isoformat()
        try:
            if app:
                with app.app_context():
                    run_extraction_cycle(app)
            else:
                run_extraction_cycle()
        except Exception as e:
            log.error("Worker cycle error: %s", e)
            worker_status["last_result"] = f"error: {e}"

        _stop_event.wait(cfg.WORKER_INTERVAL)

    worker_status["running"] = False
    worker_status["mode"] = "stopped"
    log.info("Worker loop stopped")


def start_worker(app=None) -> bool:
    if worker_status.get("running"):
        return False
    worker_status["running"] = True
    _stop_event.clear()
    t = threading.Thread(target=_worker_loop, args=(app,), daemon=True)
    t.start()
    add_log("WORKER", "Auto-extraction started")

    return True


def stop_worker():
    _stop_event.set()
    worker_status["mode"] = "stopping"
    add_log("WORKER", "Auto-extraction stopping")

def set_mode(mode: str, app=None) -> str:
    """Switch between 'auto' and 'manual'. Returns the applied mode."""
    save_mode(mode)
    worker_status["mode"] = mode

    if mode == "auto" and not worker_status["running"] and app:
        start_worker(app)
    elif mode == "manual" and worker_status["running"]:
        stop_worker()

    return mode


def get_mode() -> str:
    return load_mode()