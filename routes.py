"""
routes.py — All Flask API endpoints for Jordex Import Manager
==============================================================
Pure REST endpoints. No business logic here — delegates to services/workers/jordex.

Sections:
  1. Gmail OAuth + Email APIs
  2. Shipments + Files
  3. Worker control
  4. Queue management
  5. Import process (scrape + update)
  6. Dashboard + Logs
  7. Page routes (HTML templates, until React migration)
"""

import json
import threading
from datetime import datetime
from pathlib import Path
from io import BytesIO

from flask import Blueprint, jsonify, request, redirect, session, send_file, render_template
import requests as http_requests

from config import cfg, get_logger

log = get_logger(__name__)

# Single blueprint for all routes
api = Blueprint("api", __name__)


# ══════════════════════════════════════════════════════════════════════
#  1. GMAIL OAUTH + EMAIL APIs
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/gmail/auth")
def gmail_auth():
    """Redirect to Google OAuth consent screen."""
    params = {
        "client_id":     cfg.GMAIL_CLIENT_ID,
        "redirect_uri":  cfg.GMAIL_REDIRECT_URI,
        "response_type": "code",
        "scope":         cfg.GMAIL_SCOPES,
        "access_type":   "offline",
        "prompt":        "consent",
    }
    auth_url = cfg.GMAIL_AUTH_URL + "?" + "&".join(
        f"{k}={http_requests.utils.quote(str(v))}" for k, v in params.items()
    )
    return redirect(auth_url)


@api.route("/api/gmail/oauth/callback")
def gmail_callback():
    """Handle OAuth callback, exchange code for tokens."""
    from services.gmail import save_tokens

    code = request.args.get("code")
    error = request.args.get("error")
    if error:
        return f"OAuth error: {error}", 400
    if not code:
        return "No authorization code received", 400

    resp = http_requests.post(cfg.GMAIL_TOKEN_URL, data={
        "code":          code,
        "client_id":     cfg.GMAIL_CLIENT_ID,
        "client_secret": cfg.GMAIL_CLIENT_SECRET,
        "redirect_uri":  cfg.GMAIL_REDIRECT_URI,
        "grant_type":    "authorization_code",
    })
    if resp.status_code != 200:
        return f"Token exchange failed: {resp.text}", 400

    save_tokens(resp.json(), session)
    return redirect("/")


@api.route("/api/gmail/status")
def auth_status():
    """Check Gmail authentication status."""
    from services.gmail import api_request
    data, err = api_request(f"{cfg.GMAIL_API_BASE}/users/me/profile", session=session)
    if err:
        return jsonify({"authenticated": False, "error": err})
    return jsonify({
        "authenticated": True,
        "email": data.get("emailAddress", ""),
        "messagesTotal": data.get("messagesTotal", 0),
    })


@api.route("/api/labels")
def api_labels():
    """Get all Gmail labels with message counts."""
    from services.gmail import api_request, get_access_token
    from concurrent.futures import ThreadPoolExecutor, as_completed

    data, err = api_request(f"{cfg.GMAIL_API_BASE}/users/me/labels", session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 401 if "auth" in str(err) else 500

    token = get_access_token(session)
    labels = []

    def fetch_label(lid):
        headers = {"Authorization": f"Bearer {token}"}
        r = http_requests.get(f"{cfg.GMAIL_API_BASE}/users/me/labels/{lid}", headers=headers)
        return r.json() if r.status_code == 200 else None

    label_ids = [lbl["id"] for lbl in data.get("labels", [])]
    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = {ex.submit(fetch_label, lid): lid for lid in label_ids}
        for f in as_completed(futures):
            r = f.result()
            if r:
                labels.append({
                    "id": r["id"], "name": r["name"], "type": r.get("type", ""),
                    "messagesTotal": r.get("messagesTotal", 0),
                    "messagesUnread": r.get("messagesUnread", 0),
                    "textColor": r.get("color", {}).get("textColor", ""),
                    "bgColor": r.get("color", {}).get("backgroundColor", ""),
                })

    return jsonify({"ok": True, "labels": labels})


@api.route("/api/emails")
def api_emails():
    """List emails with status filtering and pagination."""
    import html as html_mod
    from services.gmail import (
        api_request, get_access_token, parse_header, parse_sender,
        format_email_date, fetch_messages_parallel, is_new_shipment,
    )
    from workers.queue_manager import load_tracker

    page_token = request.args.get("pageToken", "")
    query = request.args.get("q", "")
    status = request.args.get("status", "all")

    params = {"maxResults": 20}
    if status == "pending":
        params["q"] = "label:IMPORT -is:starred"
    elif status == "done":
        params["q"] = "label:IMPORT is:starred"
    else:
        params["q"] = "label:IMPORT"
    if query:
        params["q"] += " " + query
    if page_token:
        params["pageToken"] = page_token

    data, err = api_request(f"{cfg.GMAIL_API_BASE}/users/me/messages", params, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 401 if "auth" in str(err) else 500

    messages = data.get("messages", [])
    next_page = data.get("nextPageToken", "")
    result_size = data.get("resultSizeEstimate", 0)

    if not messages:
        return jsonify({"ok": True, "emails": [], "nextPageToken": "", "resultSizeEstimate": 0})

    token = get_access_token(session)
    msg_data_map = fetch_messages_parallel([m["id"] for m in messages], token)
    tracker = load_tracker()

    emails = []
    for msg_ref in messages:
        msg_data = msg_data_map.get(msg_ref["id"])
        if not msg_data:
            continue

        hdrs = msg_data.get("payload", {}).get("headers", [])
        labels = msg_data.get("labelIds", [])
        subject = parse_header(hdrs, "Subject") or "(No Subject)"
        from_raw = parse_header(hdrs, "From")
        to_raw = parse_header(hdrs, "To")
        date_raw = parse_header(hdrs, "Date")
        sender_name, sender_email = parse_sender(from_raw)
        if not sender_name or sender_name == sender_email:
            sender_name = sender_email.split("@")[0] if sender_email else "Unknown"

        snippet = html_mod.unescape(msg_data.get("snippet", ""))
        is_unread = "UNREAD" in labels
        is_starred = "STARRED" in labels
        date_display, timestamp = format_email_date(date_raw)

        def has_att(p):
            if p.get("filename"): return True
            return any(has_att(sub) for sub in p.get("parts", []))
        has_attachment = has_att(msg_data.get("payload", {}))

        tracker_entry = tracker.get(msg_ref["id"], {})
        if is_starred:
            shipment_status = "done"
        elif tracker_entry.get("status") == "done":
            shipment_status = "extracted"
        elif tracker_entry.get("status") == "files_saved":
            shipment_status = "files_saved"
        elif is_new_shipment(subject):
            shipment_status = "new_shipment"
        else:
            shipment_status = "pending"

        emails.append({
            "id": msg_ref["id"], "threadId": msg_data.get("threadId", ""),
            "subject": subject, "from_name": sender_name, "from_email": sender_email,
            "to": to_raw, "date": date_display, "timestamp": timestamp,
            "snippet": snippet, "is_unread": is_unread, "is_starred": is_starred,
            "has_attachment": has_attachment, "labels": labels,
            "shipment_status": shipment_status,
        })

    return jsonify({"ok": True, "emails": emails, "nextPageToken": next_page,
                     "resultSizeEstimate": result_size})


@api.route("/api/emails/<msg_id>")
def api_email_detail(msg_id):
    """Get full email content and attachments."""
    from services.gmail import (
        api_request, parse_header, parse_sender, extract_body, get_attachments_info,
    )

    data, err = api_request(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}",
                            {"format": "full"}, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500

    hdrs = data.get("payload", {}).get("headers", [])
    labels = data.get("labelIds", [])
    subject = parse_header(hdrs, "Subject") or "(No Subject)"
    from_raw = parse_header(hdrs, "From")
    sender_name, sender_email = parse_sender(from_raw)
    body_plain, body_html = extract_body(data.get("payload", {}))
    attachments = get_attachments_info(data.get("payload", {}), msg_id)

    from email.utils import parsedate_to_datetime
    date_raw = parse_header(hdrs, "Date")
    try:
        date_display = parsedate_to_datetime(date_raw).strftime("%b %d, %Y, %I:%M %p")
    except:
        date_display = date_raw

    return jsonify({"ok": True, "email": {
        "id": msg_id, "subject": subject,
        "from_name": sender_name, "from_email": sender_email,
        "to": parse_header(hdrs, "To"), "cc": parse_header(hdrs, "Cc"),
        "date": date_display, "date_raw": date_raw,
        "body_plain": body_plain, "body_html": body_html,
        "snippet": data.get("snippet", ""), "labels": labels,
        "is_unread": "UNREAD" in labels, "is_starred": "STARRED" in labels,
        "attachments": [{"name": a["name"], "size": a["size"],
                         "attachmentId": a["attachmentId"], "mimeType": a["mimeType"]}
                        for a in attachments],
    }})


@api.route("/api/emails/<msg_id>/star", methods=["POST"])
def toggle_star(msg_id):
    from services.gmail import api_post
    from workers.queue_manager import add_log
    action = request.json.get("star", True)
    body = {"addLabelIds": ["STARRED"]} if action else {"removeLabelIds": ["STARRED"]}
    _, err = api_post(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/modify", body, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500
    add_log("STAR", f"Email {msg_id[:12]} {'starred' if action else 'unstarred'}")
    return jsonify({"ok": True, "starred": action})


@api.route("/api/emails/<msg_id>/mark-done", methods=["POST"])
def mark_done(msg_id):
    from services.gmail import api_post
    from workers.queue_manager import add_log, update_tracker
    _, err = api_post(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/modify",
                      {"addLabelIds": ["STARRED"]}, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500
    update_tracker(msg_id, status="done", completed_at=datetime.now().isoformat())
    add_log("DONE", f"Shipment marked complete: {msg_id[:12]}")
    return jsonify({"ok": True})


@api.route("/api/emails/<msg_id>/read", methods=["POST"])
def mark_read(msg_id):
    from services.gmail import api_post
    _, err = api_post(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/modify",
                      {"removeLabelIds": ["UNREAD"]}, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500
    return jsonify({"ok": True})


@api.route("/api/emails/<msg_id>/attachments/<attachment_id>")
def download_attachment(msg_id, attachment_id):
    from services.gmail import api_request
    import base64
    data, err = api_request(
        f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/attachments/{attachment_id}",
        session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500
    file_data = base64.urlsafe_b64decode(data.get("data", ""))
    filename = request.args.get("filename", "attachment")
    return send_file(BytesIO(file_data), download_name=filename, as_attachment=True)


@api.route("/api/emails/<msg_id>/process", methods=["POST"])
def process_email(msg_id):
    """Download PDFs from email, save, extract, trigger tracking."""
    import base64
    from services.gmail import (
        api_request, get_access_token, parse_header, parse_sender,
        get_attachments_info, extract_oi_number,
    )
    from workers.queue_manager import load_tracker, save_tracker, add_log
    from workers.email_worker import _extract_all_pdfs_parallel, _process_extraction_results
    from workers.tracking_worker import dispatch_tracking

    # Check if starred
    msg_check, _ = api_request(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}",
                               {"format": "metadata", "metadataHeaders": "Subject"}, session=session)
    if msg_check and "STARRED" in msg_check.get("labelIds", []):
        return jsonify({"ok": False, "error": "Email is starred (done). Unstar to reprocess."}), 400

    data, err = api_request(f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}",
                            {"format": "full"}, session=session)
    if err:
        return jsonify({"ok": False, "error": err}), 500

    hdrs = data.get("payload", {}).get("headers", [])
    subject = parse_header(hdrs, "Subject") or ""
    sender_name, _ = parse_sender(parse_header(hdrs, "From"))
    folder_name = extract_oi_number(subject) or f"MAIL_{msg_id[:12]}"
    if folder_name.startswith("MAIL_"):
        return jsonify({"ok": False, "error": "No OI number found in subject. Documents not extracted."}), 400

    files_path = cfg.SHIPMENTS_DIR / folder_name / "files"

    # Clean existing files if folder already has documents (e.g. reprocessing)
    if files_path.exists() and any(files_path.iterdir()):
        for old_file in files_path.iterdir():
            try:
                old_file.unlink()
            except Exception:
                pass

    files_path.mkdir(parents=True, exist_ok=True)
    (cfg.SHIPMENTS_DIR / folder_name / "json").mkdir(parents=True, exist_ok=True)

    SUPPORTED_EXTS = (".pdf", ".docx", ".doc")
    attachments = get_attachments_info(data.get("payload", {}), msg_id)
    doc_files = [a for a in attachments if a["name"].lower().endswith(SUPPORTED_EXTS)]
    if not doc_files:
        return jsonify({"ok": False, "error": "No supported attachments found"}), 400

    token = get_access_token(session)
    saved = []
    for att in doc_files:
        file_data = None
        if att.get("attachmentId"):
            r = http_requests.get(
                f"{cfg.GMAIL_API_BASE}/users/me/messages/{msg_id}/attachments/{att['attachmentId']}",
                headers={"Authorization": f"Bearer {token}"})
            if r.status_code == 200:
                file_data = base64.urlsafe_b64decode(r.json().get("data", ""))
        elif att.get("data"):
            file_data = base64.urlsafe_b64decode(att["data"])
        if file_data:
            with open(files_path / att["name"], "wb") as f:
                f.write(file_data)
            saved.append(att["name"])

    add_log("FILES", f"{len(saved)} documents saved to {folder_name}")

    converted_paths = []
    for name in saved:
        path = files_path / name
        if path.suffix.lower() in (".docx", ".doc"):
            try:
                from services.extractor import _docx_to_pdf
                pdf_path = Path(_docx_to_pdf(str(path)))
                converted_paths.append(pdf_path)
            except Exception as e:
                converted_paths.append(path)
        else:
            converted_paths.append(path)

    # Parallel extraction
    results = _extract_all_pdfs_parallel(converted_paths)
    processed = _process_extraction_results(folder_name, results)

    # Dispatch tracking
    results_dict = processed.get("results", {})
    valid_result = next((v for v in results_dict.values()
                         if isinstance(v, dict) and not v.get("error") and not v.get("skip")), None)
    if valid_result:
        dispatch_tracking(folder_name, valid_result)

    tracker = load_tracker()
    tracker[msg_id] = {
        "status": "done", "folder": folder_name, "subject": subject,
        "from": sender_name, "files": saved, "timestamp": datetime.now().isoformat(),
        "extracted": bool(valid_result),
    }
    save_tracker(tracker)

    return jsonify({"ok": True, "folder": folder_name, "files": saved,
                     "extraction": processed, "message": f"Processed {len(saved)} PDFs"})


@api.route("/api/extract/<folder_name>", methods=["POST"])
def extract_folder(folder_name):
    """Re-run extraction on a folder."""
    from workers.email_worker import _extract_all_pdfs_parallel, _process_extraction_results
    files_path = cfg.SHIPMENTS_DIR / folder_name / "files"
    if not files_path.exists():
        return jsonify({"ok": False, "error": "Folder not found"}), 404
    pdf_paths = sorted(f for f in files_path.iterdir() if f.suffix.lower() == ".pdf")
    results = _extract_all_pdfs_parallel(pdf_paths)
    processed = _process_extraction_results(folder_name, results)
    return jsonify({"ok": True, **processed})


# ══════════════════════════════════════════════════════════════════════
#  2. SHIPMENTS + FILES
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/shipments")
def api_shipments():
    """List all shipment folders with contents."""
    from services.gmail import format_size
    shipments = []
    if cfg.SHIPMENTS_DIR.exists():
        for folder in sorted(cfg.SHIPMENTS_DIR.iterdir(), reverse=True):
            if not folder.is_dir():
                continue
            files = []
            for sub, ftype_map in [("files", {"pdf": "pdf"}),
                                    ("json", {"json": "json"}),
                                    ("tracking", {"png": "tracking_img", "jpg": "tracking_img",
                                                  "json": "tracking_json"})]:
                sub_path = folder / sub
                if sub_path.exists():
                    for f in sorted(sub_path.iterdir()):
                        if f.is_file():
                            ext = f.suffix.lower().lstrip(".")
                            ftype = ftype_map.get(ext, sub)
                            files.append({
                                "name": f.name, "size": format_size(f.stat().st_size),
                                "type": ftype, "path": f"{folder.name}/{sub}/{f.name}",
                            })

            shipments.append({
                "folder": folder.name,
                "date": datetime.fromtimestamp(folder.stat().st_mtime).strftime('%d %b %Y'),
                "files": files,
                "pdf_count": sum(1 for f in files if f["type"] == "pdf"),
                "json_count": sum(1 for f in files if f["type"] == "json"),
                "has_hbl": any(f["name"].upper().startswith("HBL") and f["name"].endswith(".json") for f in files),
                "has_mbl": any(f["name"].upper().startswith("MBL") and f["name"].endswith(".json") for f in files),
                "has_tracking": any(f["type"].startswith("tracking") for f in files),
            })
    return jsonify({"ok": True, "shipments": shipments})


@api.route("/api/shipments/<folder_name>/<sub_dir>/<filename>")
def get_shipment_file(folder_name, sub_dir, filename):
    file_path = cfg.SHIPMENTS_DIR / folder_name / sub_dir / filename
    if not file_path.exists():
        return jsonify({"ok": False, "error": "File not found"}), 404
    if filename.lower().endswith(".json"):
        with open(file_path, "r", encoding="utf-8") as f:
            return jsonify({"ok": True, "data": json.load(f)})
    return send_file(str(file_path))


@api.route("/api/shipments/<folder_name>/track", methods=["POST"])
def api_shipment_track(folder_name):
    """Manually trigger tracking for a folder."""
    from workers.queue_manager import add_log

    def bg():
        try:
            from tracking.tracking import run_tracking_for_folder
            run_tracking_for_folder(folder_name, str(cfg.SHIPMENTS_DIR), add_log)
            add_log("TRACKING", f"Manual tracking done for {folder_name}")
        except Exception as e:
            add_log("ERROR", f"Manual tracking failed: {e}")

    threading.Thread(target=bg, daemon=True).start()
    return jsonify({"ok": True, "message": "Tracking started"})


# ══════════════════════════════════════════════════════════════════════
#  3. WORKER CONTROL
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/worker/start", methods=["POST"])
def api_worker_start():
    from workers.email_worker import start_worker
    from flask import current_app
    started = start_worker(current_app._get_current_object())
    if not started:
        return jsonify({"ok": False, "message": "Worker already running"})
    return jsonify({"ok": True, "message": "Worker started"})


@api.route("/api/worker/stop", methods=["POST"])
def api_worker_stop():
    from workers.email_worker import stop_worker
    stop_worker()
    return jsonify({"ok": True, "message": "Worker stopping"})


@api.route("/api/worker/mode", methods=["GET", "POST"])
def api_worker_mode():
    from workers.email_worker import set_mode, get_mode
    if request.method == "POST":
        mode = request.json.get("mode", "manual")
        if mode not in ("auto", "manual"):
            return jsonify({"ok": False, "error": "mode must be 'auto' or 'manual'"})
        from flask import current_app
        result = set_mode(mode, current_app._get_current_object())
        return jsonify({"ok": True, "mode": result})
    return jsonify({"ok": True, "mode": get_mode()})


@api.route("/api/worker/status")
def api_worker_status():
    from workers.email_worker import get_status
    return jsonify({"ok": True, **get_status()})


@api.route("/api/worker/tracking-status")
def api_worker_tracking_status():
    from workers.tracking_worker import get_active_tracking
    return jsonify({"ok": True, "active": get_active_tracking()})


@api.route("/api/worker/run-once", methods=["POST"])
def api_worker_run_once():
    from workers.email_worker import run_extraction_cycle
    from flask import current_app
    count = run_extraction_cycle(current_app._get_current_object())
    return jsonify({"ok": True, "processed": count})


# ══════════════════════════════════════════════════════════════════════
#  4. QUEUE MANAGEMENT
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/queue")
def api_queue():
    from workers.queue_manager import load_queue
    return jsonify({"ok": True, "queue": load_queue()})


@api.route("/api/queue/clear", methods=["POST"])
def api_queue_clear():
    from workers.queue_manager import save_queue
    save_queue([])
    return jsonify({"ok": True})


@api.route("/api/queue/remove", methods=["POST"])
def api_queue_remove():
    from workers.queue_manager import remove_from_queue
    oi = (request.json or {}).get("oi_number", "")
    if not oi:
        return jsonify({"ok": False, "error": "No oi_number"})
    remaining = remove_from_queue(oi)
    return jsonify({"ok": True, "remaining": remaining})


# ══════════════════════════════════════════════════════════════════════
#  5. IMPORT PROCESS (scrape + update)
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/import/start", methods=["POST"])
def api_import_start():
    """Start Jordex login + scrape queue."""
    from jordex.login import start_login_and_process
    from workers.queue_manager import add_log
    data = request.json or {}
    approve_mode = data.get("approve_mode", "auto")
    started = start_login_and_process(approve_mode=approve_mode)
    if not started:
        return jsonify({"ok": False, "message": "Already in progress"})
    add_log("IMPORT", f"Started login + scrape (mode: {approve_mode})")
    return jsonify({"ok": True})


@api.route("/api/import/scrape-all", methods=["POST"])
def api_import_scrape_all():
    """Autonomous scrape all pending queue items."""
    from jordex.scraper import start_processing
    from workers.queue_manager import add_log
    started = start_processing(approve_mode="auto")
    if not started:
        return jsonify({"ok": False, "message": "Cannot start"})
    add_log("IMPORT", "Autonomous scrape started")
    return jsonify({"ok": True})


@api.route("/api/import/status")
def api_import_status():
    from jordex.scraper import get_status
    return jsonify({"ok": True, **get_status()})


@api.route("/api/routing/report")
def api_routing_report():
    from jordex.scraper import process_status
    return jsonify({"ok": True, "routing_report": process_status.get("routing_report", [])})


@api.route("/api/import/approve", methods=["POST"])
def api_import_approve():
    from jordex.browser import signal_approve
    signal_approve()
    return jsonify({"ok": True})


@api.route("/api/import/skip", methods=["POST"])
def api_import_skip():
    from jordex.browser import signal_skip
    signal_skip()
    return jsonify({"ok": True})


@api.route("/api/import/settings", methods=["GET", "POST"])
def api_import_settings():
    from workers.queue_manager import load_settings, save_settings
    if request.method == "POST":
        data = request.json or {}
        settings = load_settings()
        if "approve_mode" in data:
            settings["approve_mode"] = data["approve_mode"]
        save_settings(settings)
        return jsonify({"ok": True, **settings})
    return jsonify({"ok": True, **load_settings()})


@api.route("/api/import/comparison/<folder_name>")
def api_import_comparison(folder_name):
    comp_path = cfg.SHIPMENTS_DIR / folder_name / "json" / "Comparison_Result.json"
    if not comp_path.exists():
        return jsonify({"ok": False, "error": "No comparison found"}), 404
    with open(comp_path, "r", encoding="utf-8") as f:
        return jsonify({"ok": True, **json.load(f)})


@api.route("/api/import/system-data/<folder_name>")
def api_import_system_data(folder_name):
    path = cfg.SHIPMENTS_DIR / folder_name / "json" / "system_data.json"
    if not path.exists():
        return jsonify({"ok": False, "error": "No system data found"}), 404
    with open(path, "r", encoding="utf-8") as f:
        return jsonify({"ok": True, **json.load(f)})


@api.route("/api/import/update/<folder_name>", methods=["POST"])
def api_import_update(folder_name):
    """Queue field updates for a specific OI."""
    from jordex.updater import start_update
    from workers.queue_manager import add_log
    import json
    fields = (request.json or {}).get("fields", {})
    if not fields:
        return jsonify({"ok": False, "error": "No fields provided"})
        
    comp_path = cfg.SHIPMENTS_DIR / folder_name / "json" / "Comparison_Result.json"
    if comp_path.exists():
        try:
            with open(comp_path, "r", encoding="utf-8") as f:
                comp_data = json.load(f)
            
            for tab, tab_fields in fields.items():
                if tab in ["Parties", "Carrier", "Compliance"]:
                    if tab in comp_data:
                        for f_obj in comp_data[tab]:
                            if f_obj.get("field") in tab_fields:
                                new_val = tab_fields[f_obj["field"]]
                                f_obj["document_value"] = new_val
                                import re
                                jordex_val = re.sub(r'\s+', ' ', str(f_obj.get("jordex_value") or "")).strip().lower()
                                input_val = re.sub(r'\s+', ' ', str(new_val)).strip().lower()
                                if jordex_val and jordex_val == input_val:
                                    f_obj["status"] = "MATCH"
                                elif f_obj["status"] in ("UPDATED", "MATCH", "MISSING", "EMPTY"):
                                    f_obj["status"] = "MISMATCH"
                elif tab in ["Cargo", "Routing"]:
                    if tab in comp_data:
                        for c in comp_data[tab]:
                            c_no = c.get("container") or c.get("container_no")
                            if c_no in tab_fields and isinstance(tab_fields[c_no], dict):
                                for f_obj in c.get("fields", []):
                                    if f_obj.get("field") in tab_fields[c_no]:
                                        new_val = tab_fields[c_no][f_obj["field"]]
                                        f_obj["document_value"] = new_val
                                        import re
                                        jordex_val = re.sub(r'\s+', ' ', str(f_obj.get("jordex_value") or "")).strip().lower()
                                        input_val = re.sub(r'\s+', ' ', str(new_val)).strip().lower()
                                        if jordex_val and jordex_val == input_val:
                                            f_obj["status"] = "MATCH"
                                        elif f_obj["status"] in ("UPDATED", "MATCH", "MISSING", "EMPTY"):
                                            f_obj["status"] = "MISMATCH"
                    if tab == "Routing" and "__transit_ports" in tab_fields:
                        comp_data["__transit_ports"] = tab_fields["__transit_ports"]
                        if comp_data.get("Routing") and isinstance(comp_data["Routing"], list):
                            first_container = comp_data["Routing"][0]
                            if "fields" not in first_container:
                                first_container["fields"] = []
                            for tp in tab_fields["__transit_ports"]:
                                port = tp.get("harbour", "")
                                if port:
                                    first_container["fields"].append({"field": f"Transshipment_Port ({port})", "jordex_value": "", "document_value": port, "status": "ADDED"})
                                    if tp.get("arrival_date"):
                                        first_container["fields"].append({"field": f"Transshipment_ETA ({port})", "jordex_value": "", "document_value": tp["arrival_date"], "status": "ADDED"})
                                    if tp.get("departure_date"):
                                        first_container["fields"].append({"field": f"Transshipment_ETD ({port})", "jordex_value": "", "document_value": tp["departure_date"], "status": "ADDED"})
                                    if tp.get("voyage"):
                                        first_container["fields"].append({"field": f"Transshipment_Voyage ({port})", "jordex_value": "", "document_value": tp["voyage"], "status": "ADDED"})
            
            with open(comp_path, "w", encoding="utf-8") as f:
                json.dump(comp_data, f, indent=2)
        except Exception as e:
            log.error(f"Failed to update Comparison_Result.json: {e}")

    if request.args.get("local_only") == "true":
        return jsonify({"ok": True})

    start_update(folder_name, fields)
    add_log("IMPORT", f"Update queued for {folder_name}")
    return jsonify({"ok": True})


@api.route("/api/import/update-status/<folder_name>")
def api_import_update_status(folder_name):
    from jordex.update_browser import get_update_status, get_queue_depth
    status = get_update_status(folder_name)
    status["queue_depth"] = get_queue_depth()
    return jsonify({"ok": True, **status})

@api.route("/api/update-browser/close", methods=["POST"])
def api_update_browser_close():
    from jordex.update_browser import close_update_browser
    close_update_browser()
    return jsonify({"ok": True, "message": "Update browser closed"})
    
@api.route("/api/import/complete/<folder_name>", methods=["POST"])
def api_import_complete(folder_name):
    from jordex.updater import start_update
    start_update(folder_name, {"Compliance": {"customs_agent": "JORDEX"}})
    return jsonify({"ok": True})


@api.route("/api/import/queue-add", methods=["POST"])
def api_import_queue_add():
    """Add checked fields to update queue for batch processing."""
    from workers.queue_manager import load_queue, save_queue, add_log
    items = (request.json or {}).get("items", [])
    queue = load_queue()
    for item in items:
        folder = item.get("folder")
        fields = item.get("fields", {})
        found = False
        for q in queue:
            if q.get("folder") == folder or q.get("oi_number") == folder:
                q["update_fields"] = fields
                q["status"] = "queued_update"
                found = True; break
        if not found:
            queue.append({
                "oi_number": folder, "folder": folder,
                "status": "queued_update", "update_fields": fields,
                "queued_at": datetime.now().isoformat(),
            })
    save_queue(queue)
    add_log("IMPORT", f"Queued updates for {len(items)} OI(s)")
    return jsonify({"ok": True, "queue_size": len(queue)})


@api.route("/api/import/run-updates", methods=["POST"])
def api_import_run_updates():
    """Process all queued updates in one browser session."""
    from workers.queue_manager import load_queue, save_queue, add_log
    from jordex.updater import run_import_update
    from jordex.browser import apply_zoom, set_load_type_all

    queue = load_queue()
    to_update = [q for q in queue if q.get("status") == "queued_update"]
    if not to_update:
        return jsonify({"ok": False, "message": "No items queued for update"})

    def _run():
        from jordex.login import login_flow, get_page, close_browser
        from jordex.scraper import _log

        _log("running", "Opening Jordex for updates...")
        try:
            login_flow()
            pg = get_page()
        except Exception as e:
            _log("error", f"Login failed: {e}"); return
        if not pg:
            _log("error", "Could not open Jordex."); return

        try:
            apply_zoom(pg); set_load_type_all(pg)
            for item in to_update:
                folder = item.get("folder") or item.get("oi_number")
                fields = item.get("update_fields", {})
                _log("running", f"Updating {folder}...")
                try:
                    success = run_import_update(pg, folder, fields)
                    item["status"] = "updated" if success else "update_failed"
                except Exception as e:
                    item["status"] = "update_failed"
                    _log("running", f"{folder}: Error - {e}")
                save_queue(queue)
            _log("done", f"All {len(to_update)} updates complete.")
        except Exception as e:
            _log("error", f"Update run failed: {e}")
        finally:
            try: close_browser()
            except: pass

    threading.Thread(target=_run, daemon=True).start()
    add_log("IMPORT", f"Running {len(to_update)} updates")
    return jsonify({"ok": True, "count": len(to_update)})


# ══════════════════════════════════════════════════════════════════════
#  6. JORDEX BROWSER CONTROL
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/jordex/start", methods=["POST"])
def api_jordex_start():
    from jordex.login import start_login_and_process
    from workers.queue_manager import add_log
    data = request.get_json(silent=True) or {}
    approve_mode = data.get("approve_mode", "user")
    started = start_login_and_process(approve_mode=approve_mode)
    if not started:
        return jsonify({"ok": False, "message": "Already in progress"})
    add_log("JORDEX", f"Started (approve: {approve_mode})")
    return jsonify({"ok": True})


@api.route("/api/jordex/status")
def api_jordex_status():
    from jordex.login import get_status
    return jsonify({"ok": True, **get_status()})


@api.route("/api/jordex/close", methods=["POST"])
def api_jordex_close():
    from jordex.login import close_browser
    from workers.queue_manager import add_log
    close_browser()
    add_log("JORDEX", "Browser closed")
    return jsonify({"ok": True})


# ══════════════════════════════════════════════════════════════════════
#  7. DASHBOARD + LOGS + TRACKER
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/dashboard/stats")
def dashboard_stats():
    from workers.queue_manager import load_tracker
    tracker = load_tracker()
    total = len(tracker)
    done = sum(1 for v in tracker.values() if v.get("status") == "done")
    pending = sum(1 for v in tracker.values() if v.get("status") == "files_saved")
    shipment_count = sum(1 for _ in cfg.SHIPMENTS_DIR.iterdir()) if cfg.SHIPMENTS_DIR.exists() else 0
    return jsonify({"ok": True, "stats": {
        "total_processed": total, "extracted": done,
        "pending_extraction": pending, "shipment_folders": shipment_count,
    }})


@api.route("/api/dashboard/logs")
def dashboard_logs():
    from workers.queue_manager import get_logs
    limit = int(request.args.get("limit", 50))
    return jsonify({"ok": True, "logs": get_logs(limit)})


@api.route("/api/tracker")
def api_tracker():
    from workers.queue_manager import load_tracker
    return jsonify({"ok": True, "tracker": load_tracker()})


# ══════════════════════════════════════════════════════════════════════
#  8. PAGE ROUTES (HTML templates — until React migration)
# ══════════════════════════════════════════════════════════════════════

@api.route("/")
def index():
    return render_template("index.html")


@api.route("/page/import")
def page_import():
    return render_template("import.html")


@api.route("/page/mail")
def page_mail():
    return render_template("mail.html")


@api.route("/page/shipments")
def page_shipments():
    return render_template("shipments.html")


@api.route("/static/mfa_screenshot.png")
def mfa_screenshot():
    p = cfg.STATIC_DIR / "mfa_screenshot.png"
    if p.exists():
        return send_file(str(p))
    return "", 404


# ══════════════════════════════════════════════════════════════════════
#  ADD THESE ROUTES TO routes.py (after the existing dashboard routes)
# ══════════════════════════════════════════════════════════════════════


@api.route("/api/dashboard/full-stats")
def dashboard_full_stats():
    """Improved dashboard stats — real pending count, completed count, tracking count."""
    from workers.queue_manager import load_tracker, load_queue

    tracker = load_tracker()
    queue = load_queue()

    # Pending = queue items with status 'pending' (awaiting scrape)
    pending_scrape = sum(1 for q in queue if q.get("status") == "pending")

    # Completed = OI folders that have Comparison_Result.json AND were updated
    completed_count = 0
    compared_count = 0
    if cfg.SHIPMENTS_DIR.exists():
        for folder in cfg.SHIPMENTS_DIR.iterdir():
            if not folder.is_dir():
                continue
            comp_path = folder / "json" / "Comparison_Result.json"
            if comp_path.exists():
                compared_count += 1
                try:
                    with open(comp_path, "r", encoding="utf-8") as f:
                        comp = json.load(f)
                    # Check if any field has status UPDATED
                    has_updated = False
                    for section in ["Parties", "Carrier", "Cargo", "Compliance", "Routing"]:
                        for item in comp.get(section, []):
                            if isinstance(item, dict) and "fields" in item:
                                for fld in item["fields"]:
                                    if fld.get("status") == "UPDATED":
                                        has_updated = True; break
                            elif isinstance(item, dict) and item.get("status") == "UPDATED":
                                has_updated = True
                            if has_updated:
                                break
                        if has_updated:
                            break
                    if has_updated:
                        completed_count += 1
                except Exception:
                    pass

    # Tracking count — real count from tracking/ folders
    tracked_containers = 0
    tracked_oi_count = 0
    if cfg.SHIPMENTS_DIR.exists():
        for folder in cfg.SHIPMENTS_DIR.iterdir():
            if not folder.is_dir():
                continue
            tracking_dir = folder / "tracking"
            if tracking_dir.exists():
                json_files = [f for f in tracking_dir.iterdir()
                              if f.is_file() and f.suffix.lower() == ".json"]
                if json_files:
                    tracked_oi_count += 1
                    for jf in json_files:
                        try:
                            with open(jf, "r", encoding="utf-8") as f:
                                td = json.load(f)
                            if isinstance(td, dict):
                                tracked_containers += len(td)
                        except Exception:
                            pass

    # Emails processed
    total_processed = len(tracker)
    extracted = sum(1 for v in tracker.values()
                    if v.get("status") == "done" and v.get("extracted"))

    shipment_count = sum(1 for _ in cfg.SHIPMENTS_DIR.iterdir()) if cfg.SHIPMENTS_DIR.exists() else 0

    return jsonify({"ok": True, "stats": {
        "total_processed": total_processed,
        "extracted": extracted,
        "pending_scrape": pending_scrape,
        "compared": compared_count,
        "completed": completed_count,
        "shipment_folders": shipment_count,
        "tracked_containers": tracked_containers,
        "tracked_oi_count": tracked_oi_count,
    }})


@api.route("/api/dashboard/llm-usage")
def dashboard_llm_usage():
    """
    Calculate real LLM usage and cost in INR.
    Scans shipment folders to count extraction JSONs, comparison results,
    and tracking results. Estimates cost based on Gemini pricing.
    """
    extraction_calls = 0     # PDF → Gemini extraction
    comparison_calls = 0     # Main comparison (Parties/Carrier/Cargo/Compliance)
    routing_comp_calls = 0   # Routing comparison (per container)
    tracking_calls = 0       # Vision-based tracking
    retry_calls = 0          # Container/MBL retries (estimated)

    if cfg.SHIPMENTS_DIR.exists():
        for folder in cfg.SHIPMENTS_DIR.iterdir():
            if not folder.is_dir():
                continue

            json_dir = folder / "json"
            tracking_dir = folder / "tracking"

            if json_dir.exists():
                # Count extraction JSONs (HBL.json, MBL.json, etc. — not Comparison)
                for jf in json_dir.iterdir():
                    if jf.is_file() and jf.suffix.lower() == ".json":
                        name_upper = jf.stem.upper()
                        if name_upper in ("COMPARISON_RESULT", "SYSTEM_DATA"):
                            continue
                        extraction_calls += 1

                # Comparison exists = 1 main comparison call
                comp_path = json_dir / "Comparison_Result.json"
                if comp_path.exists():
                    comparison_calls += 1
                    try:
                        with open(comp_path, "r", encoding="utf-8") as f:
                            comp = json.load(f)
                        # Count routing containers = routing comparison calls
                        routing_items = comp.get("Routing", [])
                        routing_comp_calls += len(routing_items)
                    except Exception:
                        pass

            # Count tracking calls (each screenshot = 1 vision call)
            if tracking_dir.exists():
                png_count = sum(1 for f in tracking_dir.iterdir()
                                if f.is_file() and f.suffix.lower() in (".png", ".jpg"))
                tracking_calls += png_count

    # ── Gemini 2.0 Flash pricing (June 2025) ──
    # Input: $0.10 / 1M tokens,  Output: $0.40 / 1M tokens
    # USD to INR: ~84
    USD_TO_INR = 84.0

    # Average token estimates per call type
    costs = {
        "extraction": {
            "count": extraction_calls,
            "avg_input_tokens": 6000,   # PDF content
            "avg_output_tokens": 2500,  # JSON result
        },
        "comparison": {
            "count": comparison_calls,
            "avg_input_tokens": 5000,   # System + doc data
            "avg_output_tokens": 3000,  # Comparison JSON
        },
        "routing_comparison": {
            "count": routing_comp_calls,
            "avg_input_tokens": 2500,   # Per container routing
            "avg_output_tokens": 1500,
        },
        "tracking_vision": {
            "count": tracking_calls,
            "avg_input_tokens": 4000,   # Screenshot tokens
            "avg_output_tokens": 1200,
        },
    }

    total_input_tokens = 0
    total_output_tokens = 0
    total_calls = 0
    breakdown = []

    for call_type, info in costs.items():
        input_t = info["count"] * info["avg_input_tokens"]
        output_t = info["count"] * info["avg_output_tokens"]
        cost_usd = (input_t / 1_000_000 * 0.10) + (output_t / 1_000_000 * 0.40)
        cost_inr = cost_usd * USD_TO_INR

        total_input_tokens += input_t
        total_output_tokens += output_t
        total_calls += info["count"]

        breakdown.append({
            "type": call_type,
            "label": call_type.replace("_", " ").title(),
            "count": info["count"],
            "input_tokens": input_t,
            "output_tokens": output_t,
            "cost_usd": round(cost_usd, 4),
            "cost_inr": round(cost_inr, 2),
        })

    total_cost_usd = (total_input_tokens / 1_000_000 * 0.10) + (total_output_tokens / 1_000_000 * 0.40)
    total_cost_inr = total_cost_usd * USD_TO_INR

    return jsonify({
        "ok": True,
        "total_calls": total_calls,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_cost_usd": round(total_cost_usd, 4),
        "total_cost_inr": round(total_cost_inr, 2),
        "breakdown": breakdown,
        "usd_to_inr_rate": USD_TO_INR,
    })


@api.route("/api/dashboard/tracking-stats")
def dashboard_tracking_stats():
    """Real tracking container counts from shipment folders."""
    results = []
    total_containers = 0
    total_screenshots = 0

    if cfg.SHIPMENTS_DIR.exists():
        for folder in sorted(cfg.SHIPMENTS_DIR.iterdir(), reverse=True):
            if not folder.is_dir():
                continue
            tracking_dir = folder / "tracking"
            if not tracking_dir.exists():
                continue

            json_files = [f for f in tracking_dir.iterdir()
                          if f.is_file() and f.suffix.lower() == ".json"]
            img_files = [f for f in tracking_dir.iterdir()
                         if f.is_file() and f.suffix.lower() in (".png", ".jpg")]

            if not json_files and not img_files:
                continue

            container_count = 0
            for jf in json_files:
                try:
                    with open(jf, "r", encoding="utf-8") as f:
                        td = json.load(f)
                    if isinstance(td, dict):
                        container_count += len(td)
                except Exception:
                    pass

            total_containers += container_count
            total_screenshots += len(img_files)
            results.append({
                "folder": folder.name,
                "containers": container_count,
                "screenshots": len(img_files),
            })

    return jsonify({
        "ok": True,
        "total_containers": total_containers,
        "total_screenshots": total_screenshots,
        "total_oi_tracked": len(results),
        "details": results[:20],  # latest 20
    })


@api.route("/api/shipments/<folder_name>/extracted-json/<doc_type>")
def get_extracted_json(folder_name, doc_type):
    """Get extracted JSON for a specific document type (HBL, MBL, etc.)."""
    json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
    if not json_dir.exists():
        return jsonify({"ok": False, "error": "No JSON directory"}), 404

    # Try exact match first, then case-insensitive
    target = doc_type.upper()
    for f in json_dir.iterdir():
        if f.is_file() and f.suffix.lower() == ".json":
            stem_upper = f.stem.upper()
            if stem_upper == target:
                with open(f, "r", encoding="utf-8") as fh:
                    return jsonify({"ok": True, "filename": f.name, "data": json.load(fh)})

    # Fallback: partial match
    for f in json_dir.iterdir():
        if f.is_file() and f.suffix.lower() == ".json":
            if target in f.stem.upper() and f.stem.upper() not in ("COMPARISON_RESULT", "SYSTEM_DATA"):
                with open(f, "r", encoding="utf-8") as fh:
                    return jsonify({"ok": True, "filename": f.name, "data": json.load(fh)})

    return jsonify({"ok": False, "error": f"No JSON found for {doc_type}"}), 404


@api.route("/api/shipments/<folder_name>/json-files")
def list_json_files(folder_name):
    """List all extracted JSON files for a folder (excluding system/comparison)."""
    json_dir = cfg.SHIPMENTS_DIR / folder_name / "json"
    if not json_dir.exists():
        return jsonify({"ok": True, "files": []})

    files = []
    for f in sorted(json_dir.iterdir()):
        if f.is_file() and f.suffix.lower() == ".json":
            stem_upper = f.stem.upper()
            if stem_upper in ("COMPARISON_RESULT", "SYSTEM_DATA"):
                continue
            files.append({"name": f.name, "stem": f.stem})
    return jsonify({"ok": True, "files": files})


@api.route("/api/import/update-queue")
def update_queue_status():
    """Get status of background update queue."""
    try:
        from jordex.update_browser import get_update_status
        # In case it needs an argument, passing None or empty string might be required, but usually get_update_status takes an oi or returns all if empty.
        # Actually, get_update_status in jordex.update_browser takes (oi_number: str)
        # So we should probably just return the global queue status if available, or just a dummy for now.
        from jordex.update_browser import _update_queue, _current_update
        queue_data = [{"folder": oi, "fields": list(f.keys())} for oi, f in _update_queue]
        current = {"folder": _current_update} if _current_update else None
        return jsonify({"ok": True, "queue": queue_data, "current": current})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/dashboard/chart-data")
def dashboard_chart_data():
    """Return live data for dashboard charts. Uses queue.json for status counts."""
    try:
        from workers.queue_manager import load_tracker, load_queue
        tracker = load_tracker()
        queue = load_queue()

        # Email count: total from tracker.json (source of truth for email processing)
        total_emails = len(tracker)

        # Status counts from queue.json
        pending_count   = sum(1 for q in queue if q.get("status") == "pending")
        scraped_count   = sum(1 for q in queue if q.get("status") in ("scraped", "scrape_failed", "compared", "queued_update", "processing_update"))
        completed_count = sum(1 for q in queue if q.get("status") in ("completed", "updated", "done"))

        return jsonify({
            "ok": True,
            "counts": {
                "total":     total_emails,
                "pending":   pending_count,
                "scraped":   scraped_count,
                "completed": completed_count,
            },
            "tracker_size": len(tracker),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/dashboard/completed-by-date")
def dashboard_completed_by_date():
    """Return completed OI counts grouped by date for the line chart.
    Supports ?range=7 (days), 30, 0 (today), or ?from=YYYY-MM-DD&to=YYYY-MM-DD.
    """
    try:
        from workers.queue_manager import load_queue
        from datetime import datetime, timedelta

        queue = load_queue()

        # Parse date range params
        range_days = request.args.get("range", "14")
        from_str   = request.args.get("from", "")
        to_str     = request.args.get("to", "")

        today = datetime.now().date()

        if from_str and to_str:
            try:
                from_date = datetime.strptime(from_str, "%Y-%m-%d").date()
                to_date   = datetime.strptime(to_str,   "%Y-%m-%d").date()
            except ValueError:
                from_date = today - timedelta(days=13)
                to_date   = today
        else:
            days = int(range_days)
            if days == 0:
                from_date = today
                to_date   = today
            else:
                from_date = today - timedelta(days=days - 1)
                to_date   = today

        # Build date → count map
        counts = {}
        d = from_date
        while d <= to_date:
            counts[str(d)] = 0
            d += timedelta(days=1)

        completed_statuses = {"completed", "updated", "done"}
        for item in queue:
            if item.get("status") not in completed_statuses:
                continue
            raw_ts = item.get("queued_at", "")
            if not raw_ts:
                continue
            try:
                item_date = datetime.fromisoformat(raw_ts).date()
            except ValueError:
                continue
            date_str = str(item_date)
            if date_str in counts:
                counts[date_str] += 1

        # Build sorted list for chart
        data = []
        for date_str in sorted(counts.keys()):
            d_obj = datetime.strptime(date_str, "%Y-%m-%d")
            data.append({
                "full_date": date_str,
                "date":  d_obj.strftime("%m-%d"),
                "count": counts[date_str],
            })

        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ══════════════════════════════════════════════════════════════════════
#  AUTH HELPERS
# ══════════════════════════════════════════════════════════════════════

from functools import wraps


def require_auth(f):
    """Decorator: require valid Flask session (user_id set)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    """Decorator: require admin role."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({"ok": False, "error": "Admin required"}), 403
        return f(*args, **kwargs)
    return decorated


# ══════════════════════════════════════════════════════════════════════
#  8. AUTH ROUTES
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/auth/login", methods=["POST"])
def auth_login():
    """Login: {username, password} → set session cookie."""
    try:
        from services.db import verify_user
        data = request.get_json(force=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        if not username or not password:
            return jsonify({"ok": False, "error": "Username and password required"}), 400
        user = verify_user(username, password)
        if not user:
            return jsonify({"ok": False, "error": "Invalid credentials"}), 401
        session["user_id"]      = user["id"]
        session["username"]     = user["username"]
        session["display_name"] = user.get("display_name") or user["username"]
        session["role"]         = user["role"]
        session.permanent       = True
        return jsonify({
            "ok": True,
            "user": {
                "id":           user["id"],
                "username":     user["username"],
                "display_name": user.get("display_name"),
                "role":         user["role"],
            }
        })
    except Exception as e:
        log.error("Login error: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    """Clear session."""
    session.clear()
    return jsonify({"ok": True})


@api.route("/api/auth/me")
def auth_me():
    """Return current session user info or 401."""
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"ok": False, "error": "Not authenticated"}), 401
    return jsonify({
        "ok": True,
        "user": {
            "id":           user_id,
            "username":     session.get("username"),
            "display_name": session.get("display_name"),
            "role":         session.get("role"),
        }
    })


# ══════════════════════════════════════════════════════════════════════
#  9. ANALYTICS — BILLING
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/analytics/billing")
@require_auth
def analytics_billing_summary():
    """Overall billing summary for a date range."""
    try:
        from services.db import get_billing_summary
        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        data = get_billing_summary(from_date, to_date)
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/billing/daily")
@require_auth
def analytics_billing_daily():
    """Day-by-day billing breakdown."""
    try:
        from services.db import get_billing_daily
        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        data = get_billing_daily(from_date, to_date)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/billing/by-model")
@require_auth
def analytics_billing_by_model():
    """Per-model billing breakdown."""
    try:
        from services.db import get_billing_by_model
        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        data = get_billing_by_model(from_date, to_date)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/billing/by-type")
@require_auth
def analytics_billing_by_type():
    """Per call-type billing breakdown."""
    try:
        from services.db import get_billing_by_type
        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        data = get_billing_by_type(from_date, to_date)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/billing/peak-days")
@require_auth
def analytics_billing_peak_days():
    """Top N peak billing days."""
    try:
        from services.db import get_billing_peak_days
        limit = int(request.args.get("limit", 5))
        data = get_billing_peak_days(limit)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/settings", methods=["GET"])
@require_auth
def analytics_settings_get():
    """Get current billing settings (pricing values)."""
    try:
        from services.db import get_setting
        return jsonify({
            "ok": True,
            "usd_to_inr":           get_setting("usd_to_inr", "94.0"),
            "input_price_per_1m":   get_setting("input_price_per_1m", "0.075"),
            "output_price_per_1m":  get_setting("output_price_per_1m", "0.30"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/settings", methods=["POST"])
@require_auth
def analytics_settings_update():
    """Update billing settings — requires billing password in body."""
    try:
        from services.db import set_setting, check_billing_password, update_billing_password
        data = request.get_json(force=True) or {}
        billing_pass = data.get("billing_password") or ""
        if not check_billing_password(billing_pass):
            return jsonify({"ok": False, "error": "Invalid billing password"}), 403

        if "usd_to_inr" in data:
            set_setting("usd_to_inr", str(float(data["usd_to_inr"])))
        if "input_price_per_1m" in data:
            set_setting("input_price_per_1m", str(float(data["input_price_per_1m"])))
        if "output_price_per_1m" in data:
            set_setting("output_price_per_1m", str(float(data["output_price_per_1m"])))
        if "new_billing_password" in data and data["new_billing_password"]:
            update_billing_password(data["new_billing_password"])

        return jsonify({"ok": True, "message": "Settings updated"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/billing/verify-password", methods=["POST"])
@require_auth
def analytics_verify_billing_password():
    """Verify billing 2nd password."""
    try:
        from services.db import check_billing_password
        data = request.get_json(force=True) or {}
        password = data.get("password") or ""
        ok = check_billing_password(password)
        return jsonify({"ok": ok, "error": None if ok else "Wrong password"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ══════════════════════════════════════════════════════════════════════
#  10. ANALYTICS — OI STATUS
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/analytics/oi/summary")
@require_auth
def analytics_oi_summary():
    """SQLite-backed OI counts: pending/scraped/completed/total."""
    try:
        from services.db import get_oi_summary
        data = get_oi_summary()
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/oi/daily")
@require_auth
def analytics_oi_daily():
    """Day-by-day OI activity data."""
    try:
        from services.db import get_oi_daily
        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        data = get_oi_daily(from_date, to_date)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/analytics/oi/peak-days")
@require_auth
def analytics_oi_peak_days():
    """Top N OI peak days."""
    try:
        from services.db import get_oi_peak_days
        limit = int(request.args.get("limit", 5))
        data = get_oi_peak_days(limit)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ══════════════════════════════════════════════════════════════════════
#  11. FEEDBACK
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/feedback")
@require_auth
def feedback_list():
    """List OIs with their feedback (filterable)."""
    try:
        from services.db import get_feedback_list
        from_date  = request.args.get("from")   or None
        to_date    = request.args.get("to")     or None
        oi_filter  = request.args.get("oi")     or ""
        data = get_feedback_list(from_date, to_date, oi_filter)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/feedback/<oi_number>", methods=["POST"])
@require_auth
def feedback_save(oi_number: str):
    """Save/update user feedback for an OI."""
    try:
        from services.db import save_feedback
        data     = request.get_json(force=True) or {}
        user_id  = session.get("user_id")
        username = session.get("username") or session.get("display_name") or "unknown"

        def _to_int_or_none(val):
            if val is None: return None
            try: return int(val)
            except: return None

        save_feedback(
            oi_number=oi_number,
            user_id=user_id,
            username=username,
            parties_ok=  _to_int_or_none(data.get("parties_ok")),
            carrier_ok=  _to_int_or_none(data.get("carrier_ok")),
            cargo_ok=    _to_int_or_none(data.get("cargo_ok")),
            routing_ok=  _to_int_or_none(data.get("routing_ok")),
            documents_ok=_to_int_or_none(data.get("documents_ok")),
            comment=     data.get("comment") or "",
        )
        return jsonify({"ok": True, "message": f"Feedback saved for {oi_number}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/feedback/export")
@require_auth
def feedback_export():
    """Download feedback as Excel file."""
    try:
        from services.db import get_feedback_export_data
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter

        from_date = request.args.get("from") or None
        to_date   = request.args.get("to")   or None
        rows = get_feedback_export_data(from_date, to_date)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "OI Feedback"

        headers = [
            "OI Number", "Status", "Date Scraped",
            "Parties", "Carrier Check", "Cargo", "Routing", "Documents",
            "Comment", "Reviewed By", "Review Date"
        ]
        header_fill  = PatternFill("solid", fgColor="1a1a2e")
        header_font  = Font(bold=True, color="FFFFFF")
        center_align = Alignment(horizontal="center", vertical="center")

        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.fill      = header_fill
            cell.font      = header_font
            cell.alignment = center_align

        def _ok_label(val):
            if val is None: return "Not Reviewed"
            return "Correct" if val == 1 else "Wrong"

        for row in rows:
            ws.append([
                row.get("oi_number"),
                row.get("status"),
                (row.get("scraped_at") or "")[:10],
                _ok_label(row.get("parties_ok")),
                _ok_label(row.get("carrier_ok")),
                _ok_label(row.get("cargo_ok")),
                _ok_label(row.get("routing_ok")),
                _ok_label(row.get("documents_ok")),
                row.get("comment") or "",
                row.get("reviewed_by") or "—",
                (row.get("reviewed_at") or "")[:10],
            ])

        for col in ws.columns:
            max_len = max((len(str(c.value or "")) for c in col), default=10)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 40)

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        fname = f"jordex_feedback_{datetime.now().strftime('%Y%m%d')}.xlsx"
        return send_file(buf, as_attachment=True, download_name=fname,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except Exception as e:
        log.error("Feedback export error: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


# ══════════════════════════════════════════════════════════════════════
#  12. ADMIN — User Management
# ══════════════════════════════════════════════════════════════════════

@api.route("/api/admin/users", methods=["GET"])
@require_auth
@require_admin
def admin_list_users():
    """List all users (admin only)."""
    try:
        from services.db import list_users
        return jsonify({"ok": True, "data": list_users()})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/admin/users", methods=["POST"])
@require_auth
@require_admin
def admin_create_user():
    """Create a new user (admin only)."""
    try:
        from services.db import create_user
        data     = request.get_json(force=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        display  = (data.get("display_name") or username).strip()
        role     = data.get("role", "employer")
        if not username or not password:
            return jsonify({"ok": False, "error": "username + password required"}), 400
        if role not in ("admin", "employer"):
            return jsonify({"ok": False, "error": "Role must be admin or employer"}), 400
        user = create_user(username, display, password, role)
        return jsonify({"ok": True, "user": {k: user[k] for k in ("id","username","display_name","role")}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api.route("/api/admin/users/<int:user_id>", methods=["PUT"])
@require_auth
@require_admin
def admin_update_user(user_id: int):
    """Update user role or active status (admin only)."""
    try:
        from services.db import update_user, change_user_password
        data = request.get_json(force=True) or {}
        fields = {}
        if "role" in data:
            if data["role"] not in ("admin", "employer"):
                return jsonify({"ok": False, "error": "Invalid role"}), 400
            fields["role"] = data["role"]
        if "is_active" in data:
            fields["is_active"] = int(bool(data["is_active"]))
        if "display_name" in data:
            fields["display_name"] = data["display_name"]
        if fields:
            update_user(user_id, **fields)
        if data.get("new_password"):
            change_user_password(user_id, data["new_password"])
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
