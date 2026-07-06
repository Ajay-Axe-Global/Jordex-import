"""
services/gmail.py — Gmail API client and email utilities
=========================================================
Handles OAuth token lifecycle, Gmail API requests, and email parsing.

Usage:
    from services.gmail import (
        get_valid_token, api_request, api_post,
        parse_header, parse_sender, extract_body,
        get_attachments_info, extract_oi_number,
    )
"""

import re
import json
import base64
from datetime import datetime
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests as http_requests

from config import cfg, get_logger

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  TOKEN PERSISTENCE
# ══════════════════════════════════════════════════════════════════════

def save_tokens_to_file(token_data: dict):
    cfg.DATA_DIR.mkdir(exist_ok=True)
    with open(cfg.TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(token_data, f)


def load_tokens_from_file() -> dict | None:
    if cfg.TOKEN_FILE.exists():
        try:
            with open(cfg.TOKEN_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return None


def save_tokens(token_data: dict, session=None):
    save_tokens_to_file(token_data)
    if session is not None:
        session["access_token"] = token_data["access_token"]
        if "refresh_token" in token_data:
            session["refresh_token"] = token_data["refresh_token"]


def get_access_token(session=None) -> str | None:
    if session:
        token = session.get("access_token")
        if token:
            return token
    stored = load_tokens_from_file()
    if stored and "access_token" in stored:
        if session is not None:
            session["access_token"] = stored["access_token"]
            if "refresh_token" in stored:
                session["refresh_token"] = stored["refresh_token"]
        return stored["access_token"]
    return None


def refresh_access_token(session=None) -> str | None:
    refresh_token = None
    if session:
        refresh_token = session.get("refresh_token")
    if not refresh_token:
        stored = load_tokens_from_file()
        if stored:
            refresh_token = stored.get("refresh_token")
    if not refresh_token:
        return None

    resp = http_requests.post(cfg.GMAIL_TOKEN_URL, data={
        "client_id":     cfg.GMAIL_CLIENT_ID,
        "client_secret": cfg.GMAIL_CLIENT_SECRET,
        "refresh_token": refresh_token,
        "grant_type":    "refresh_token",
    })
    if resp.status_code == 200:
        data = resp.json()
        data["refresh_token"] = refresh_token
        save_tokens(data, session)
        return data["access_token"]
    return None


def get_valid_token() -> str | None:
    """Get valid token with auto-refresh. For background tasks (no session)."""
    stored = load_tokens_from_file()
    if not stored:
        return None
    token = stored.get("access_token")
    headers = {"Authorization": f"Bearer {token}"}
    resp = http_requests.get(f"{cfg.GMAIL_API_BASE}/users/me/profile", headers=headers)
    if resp.status_code == 200:
        return token

    refresh_token = stored.get("refresh_token")
    if not refresh_token:
        return None
    resp = http_requests.post(cfg.GMAIL_TOKEN_URL, data={
        "client_id":     cfg.GMAIL_CLIENT_ID,
        "client_secret": cfg.GMAIL_CLIENT_SECRET,
        "refresh_token": refresh_token,
        "grant_type":    "refresh_token",
    })
    if resp.status_code == 200:
        data = resp.json()
        data["refresh_token"] = refresh_token
        save_tokens_to_file(data)
        return data["access_token"]
    return None


# ══════════════════════════════════════════════════════════════════════
#  API REQUEST HELPERS
# ══════════════════════════════════════════════════════════════════════

def api_request(url: str, params=None, session=None) -> tuple:
    """GET with auto-refresh. Returns (data, error)."""
    token = get_access_token(session)
    if not token:
        return None, "not_authenticated"
    headers = {"Authorization": f"Bearer {token}"}
    resp = http_requests.get(url, headers=headers, params=params)
    if resp.status_code == 401:
        new_token = refresh_access_token(session)
        if not new_token:
            return None, "token_expired"
        headers = {"Authorization": f"Bearer {new_token}"}
        resp = http_requests.get(url, headers=headers, params=params)
    if resp.status_code == 200:
        return resp.json(), None
    return None, f"API error {resp.status_code}: {resp.text[:200]}"


def api_post(url: str, body=None, session=None) -> tuple:
    """POST with auto-refresh. Returns (data, error)."""
    token = get_access_token(session)
    if not token:
        return None, "not_authenticated"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = http_requests.post(url, headers=headers, json=body)
    if resp.status_code == 401:
        new_token = refresh_access_token(session)
        if not new_token:
            return None, "token_expired"
        headers["Authorization"] = f"Bearer {new_token}"
        resp = http_requests.post(url, headers=headers, json=body)
    if resp.status_code == 200:
        return resp.json(), None
    return None, f"API error {resp.status_code}"


# ══════════════════════════════════════════════════════════════════════
#  EMAIL PARSING HELPERS
# ══════════════════════════════════════════════════════════════════════

def parse_header(headers: list, name: str) -> str:
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def parse_sender(from_str: str) -> tuple:
    if not from_str:
        return "", ""
    match = re.match(r'^"?([^"<]*)"?\s*<([^>]+)>', from_str)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    if "<" in from_str:
        parts = from_str.split("<")
        return parts[0].strip().strip('"'), parts[1].rstrip(">").strip()
    return from_str, from_str


def extract_body(payload: dict) -> tuple:
    body_plain = ""
    body_html = ""
    if "parts" in payload:
        for part in payload["parts"]:
            mime = part.get("mimeType", "")
            if mime == "text/plain" and not body_plain:
                d = part.get("body", {}).get("data", "")
                if d:
                    body_plain = base64.urlsafe_b64decode(d).decode("utf-8", errors="replace")
            elif mime == "text/html" and not body_html:
                d = part.get("body", {}).get("data", "")
                if d:
                    body_html = base64.urlsafe_b64decode(d).decode("utf-8", errors="replace")
            elif "parts" in part:
                p, h = extract_body(part)
                if not body_plain:
                    body_plain = p
                if not body_html:
                    body_html = h
    else:
        mime = payload.get("mimeType", "")
        d = payload.get("body", {}).get("data", "")
        if d:
            decoded = base64.urlsafe_b64decode(d).decode("utf-8", errors="replace")
            if mime == "text/html":
                body_html = decoded
            else:
                body_plain = decoded
    return body_plain, body_html


def get_attachments_info(payload: dict, msg_id: str = None) -> list:
    attachments = []
    def walk(part):
        filename = part.get("filename", "")
        body = part.get("body", {})
        attachment_id = body.get("attachmentId")
        inline_data = body.get("data")
        if filename and (attachment_id or inline_data):
            attachments.append({
                "name":         filename,
                "size":         format_size(body.get("size", 0)),
                "attachmentId": attachment_id,
                "data":         inline_data,
                "mimeType":     part.get("mimeType", ""),
            })
        if "parts" in part:
            for sub in part["parts"]:
                walk(sub)
    walk(payload)
    return attachments


def format_size(size_bytes) -> str:
    size_bytes = int(size_bytes or 0)
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes // 1024} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def format_email_date(date_raw: str) -> tuple:
    try:
        dt = parsedate_to_datetime(date_raw)
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        if dt.date() == now.date():
            return dt.strftime("%I:%M %p").lstrip("0"), int(dt.timestamp())
        elif dt.year == now.year:
            return dt.strftime("%b %d"), int(dt.timestamp())
        else:
            return dt.strftime("%m/%d/%y"), int(dt.timestamp())
    except Exception:
        return date_raw, 0


def extract_oi_number(subject: str) -> str | None:
    subject_upper = subject.upper().strip()
    patterns = [
        r'(OI[\s\-/]*\d+[\w\-]*)',
        r'(IMPORT[\s\-/]*\d+[\w\-]*)',
        r'(SI[\s\-/]*\d+[\w\-]*)',
    ]
    for pat in patterns:
        m = re.search(pat, subject_upper)
        if m:
            return re.sub(r'[\s/]', '-', m.group(1).strip())
    for prefix in ["OI", "IMPORT", "SI"]:
        if subject_upper.startswith(prefix):
            clean = re.sub(r'[^\w\-]', '-', subject_upper[:30]).strip('-')
            return clean if clean else None
    return None


def is_new_shipment(subject: str) -> bool:
    s = subject.upper()
    if "NEW OI" in s:
        return True
    if re.search(r'OI\s*\d+', s):
        return True
    return False


def fetch_messages_parallel(msg_ids: list, token: str, max_workers: int = 10) -> dict:
    """Fetch multiple message metadata in parallel. Returns {msg_id: data}."""
    results = {}
    metadata_params = [
        ("format", "metadata"),
        ("metadataHeaders", "From"),
        ("metadataHeaders", "To"),
        ("metadataHeaders", "Subject"),
        ("metadataHeaders", "Date"),
    ]

    def fetch_one(mid):
        headers = {"Authorization": f"Bearer {token}"}
        url = f"{cfg.GMAIL_API_BASE}/users/me/messages/{mid}"
        resp = http_requests.get(url, headers=headers, params=metadata_params)
        return resp.json() if resp.status_code == 200 else None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(fetch_one, mid): mid for mid in msg_ids}
        for future in as_completed(futures):
            mid = futures[future]
            try:
                result = future.result()
                if result:
                    results[mid] = result
            except Exception:
                pass
    return results