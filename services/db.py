"""
services/db.py — SQLite database layer for Jordex Import Manager
=================================================================
Provides a single SQLite DB (data/jordex.db) as the authoritative
source for analytics, auth, billing settings, and user feedback.

EXISTING JSON FILES ARE UNTOUCHED — this is purely additive.

Tables:
  1. users            — login credentials + roles
  2. oi_records       — OI lifecycle (pending/scraped/completed)
  3. llm_calls        — every Gemini API call with cost
  4. feedback         — per-OI user feedback
  5. billing_settings — configurable pricing + billing password

Usage:
    from services.db import init_db, log_llm_call, upsert_oi
"""

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from config import cfg, get_logger

log = get_logger(__name__)

# ── Thread-safe connection management ─────────────────────────────────
_db_lock = threading.RLock()
DB_PATH: Path = cfg.DB_FILE


def _get_conn() -> sqlite3.Connection:
    """Return a new connection. Always use _db_lock around calls."""
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # concurrent reads + writes
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ══════════════════════════════════════════════════════════════════════
#  INIT — Create tables and seed defaults
# ══════════════════════════════════════════════════════════════════════

def init_db():
    """Create all tables and seed default billing settings + admin user."""
    cfg.DATA_DIR.mkdir(exist_ok=True)
    with _db_lock:
        conn = _get_conn()
        try:
            cur = conn.cursor()

            # ── 1. users ──────────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    username     TEXT UNIQUE NOT NULL,
                    display_name TEXT,
                    password_hash TEXT NOT NULL,
                    role         TEXT NOT NULL DEFAULT 'employer',
                    created_at   TEXT,
                    last_login   TEXT,
                    is_active    INTEGER DEFAULT 1
                )
            """)

            # ── 2. oi_records ─────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS oi_records (
                    oi_number     TEXT PRIMARY KEY,
                    status        TEXT DEFAULT 'pending',
                    carrier       TEXT,
                    pol           TEXT,
                    pod           TEXT,
                    vessel        TEXT,
                    has_comparison INTEGER DEFAULT 0,
                    all_match     INTEGER DEFAULT 0,
                    queued_at     TEXT,
                    scraped_at    TEXT,
                    completed_at  TEXT,
                    updated_at    TEXT
                )
            """)

            # ── 3. llm_calls ──────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS llm_calls (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    called_at    TEXT NOT NULL,
                    date         TEXT NOT NULL,
                    oi_number    TEXT,
                    model        TEXT,
                    call_type    TEXT,
                    input_tokens  INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    cost_usd     REAL DEFAULT 0.0,
                    is_error     INTEGER DEFAULT 0,
                    error_msg    TEXT
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_llm_date  ON llm_calls(date)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_llm_model ON llm_calls(model)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_llm_oi    ON llm_calls(oi_number)")

            # ── 4. feedback ───────────────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS feedback (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    oi_number    TEXT NOT NULL,
                    user_id      INTEGER NOT NULL,
                    username     TEXT NOT NULL,
                    submitted_at TEXT NOT NULL,
                    updated_at   TEXT,
                    parties_ok   INTEGER,
                    carrier_ok   INTEGER,
                    cargo_ok     INTEGER,
                    routing_ok   INTEGER,
                    documents_ok INTEGER,
                    comment      TEXT,
                    UNIQUE(oi_number, user_id)
                )
            """)

            # ── 5. billing_settings ───────────────────────────────────
            cur.execute("""
                CREATE TABLE IF NOT EXISTS billing_settings (
                    key        TEXT PRIMARY KEY,
                    value      TEXT NOT NULL,
                    updated_at TEXT
                )
            """)

            # ── Seed billing defaults (only if rows don't exist) ──────
            now = datetime.now().isoformat()
            defaults = [
                ("usd_to_inr",           "94.0"),
                ("input_price_per_1m",   "0.075"),
                ("output_price_per_1m",  "0.30"),
            ]
            for key, val in defaults:
                cur.execute(
                    "INSERT OR IGNORE INTO billing_settings(key,value,updated_at) VALUES(?,?,?)",
                    (key, val, now)
                )

            # Billing password default: "billing123"
            # Store bcrypt hash — try bcrypt, fall back to plaintext marker
            try:
                import bcrypt as _bcrypt
                hashed = _bcrypt.hashpw(b"billing123", _bcrypt.gensalt()).decode()
            except ImportError:
                hashed = "plain:billing123"
            cur.execute(
                "INSERT OR IGNORE INTO billing_settings(key,value,updated_at) VALUES(?,?,?)",
                ("billing_password_hash", hashed, now)
            )

            # ── Seed admin user ──────────────
            cur.execute("SELECT COUNT(*) as cnt FROM users WHERE username='admin'")
            if cur.fetchone()["cnt"] == 0:
                try:
                    import bcrypt as _bcrypt
                    admin_hash = _bcrypt.hashpw(b"admin123", _bcrypt.gensalt()).decode()
                except ImportError:
                    admin_hash = "plain:admin123"
                cur.execute("""
                    INSERT INTO users(username,display_name,password_hash,role,created_at)
                    VALUES(?,?,?,?,?)
                """, ("admin", "Administrator", admin_hash, "admin", now))
                log.info("DB: Seeded default admin user (password: admin123)")

            # ── Seed rajesh user ──────────────
            cur.execute("SELECT COUNT(*) as cnt FROM users WHERE username='rajesh'")
            if cur.fetchone()["cnt"] == 0:
                try:
                    import bcrypt as _bcrypt
                    rajesh_hash = _bcrypt.hashpw(b"axe", _bcrypt.gensalt()).decode()
                except ImportError:
                    rajesh_hash = "plain:axe"
                cur.execute("""
                    INSERT INTO users(username,display_name,password_hash,role,created_at)
                    VALUES(?,?,?,?,?)
                """, ("rajesh", "Rajesh", rajesh_hash, "employee", now))
                log.info("DB: Seeded default rajesh user (password: axe)")

            conn.commit()
            log.info("DB: Initialized at %s", DB_PATH)
        finally:
            conn.close()


# ══════════════════════════════════════════════════════════════════════
#  BILLING SETTINGS
# ══════════════════════════════════════════════════════════════════════

def get_setting(key: str, default: str = "") -> str:
    with _db_lock:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM billing_settings WHERE key=?", (key,)
            ).fetchone()
            return row["value"] if row else default
        finally:
            conn.close()


def set_setting(key: str, value: str):
    with _db_lock:
        conn = _get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO billing_settings(key,value,updated_at) VALUES(?,?,?)",
                (key, str(value), datetime.now().isoformat())
            )
            conn.commit()
        finally:
            conn.close()


def get_pricing() -> dict:
    """Return current pricing as floats."""
    return {
        "usd_to_inr":         float(get_setting("usd_to_inr", "94.0")),
        "input_price_per_1m":  float(get_setting("input_price_per_1m",  "0.075")),
        "output_price_per_1m": float(get_setting("output_price_per_1m", "0.30")),
    }


# ══════════════════════════════════════════════════════════════════════
#  AUTH — Users
# ══════════════════════════════════════════════════════════════════════

def _hash_password(password: str) -> str:
    try:
        import bcrypt as _bcrypt
        return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()
    except ImportError:
        return f"plain:{password}"


def _check_password(password: str, hashed: str) -> bool:
    if hashed.startswith("plain:"):
        return password == hashed[6:]
    try:
        import bcrypt as _bcrypt
        return _bcrypt.checkpw(password.encode(), hashed.encode())
    except ImportError:
        return False


def verify_user(username: str, password: str) -> dict | None:
    """Verify credentials. Returns user dict or None."""
    with _db_lock:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE username=? AND is_active=1", (username,)
            ).fetchone()
            if not row:
                return None
            if not _check_password(password, row["password_hash"]):
                return None
            # Update last_login
            conn.execute(
                "UPDATE users SET last_login=? WHERE id=?",
                (datetime.now().isoformat(), row["id"])
            )
            conn.commit()
            return dict(row)
        finally:
            conn.close()


def get_user_by_id(user_id: int) -> dict | None:
    with _db_lock:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT id,username,display_name,role,last_login FROM users WHERE id=? AND is_active=1",
                (user_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def create_user(username: str, display_name: str, password: str, role: str = "employer") -> dict:
    with _db_lock:
        conn = _get_conn()
        try:
            conn.execute("""
                INSERT INTO users(username,display_name,password_hash,role,created_at)
                VALUES(?,?,?,?,?)
            """, (username, display_name, _hash_password(password), role, datetime.now().isoformat()))
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def list_users() -> list:
    with _db_lock:
        conn = _get_conn()
        try:
            rows = conn.execute(
                "SELECT id,username,display_name,role,created_at,last_login,is_active FROM users ORDER BY id"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def update_user(user_id: int, **fields):
    allowed = {"display_name", "role", "is_active"}
    cols = {k: v for k, v in fields.items() if k in allowed}
    if not cols:
        return
    set_clause = ", ".join(f"{k}=?" for k in cols)
    vals = list(cols.values()) + [user_id]
    with _db_lock:
        conn = _get_conn()
        try:
            conn.execute(f"UPDATE users SET {set_clause} WHERE id=?", vals)
            conn.commit()
        finally:
            conn.close()


def change_user_password(user_id: int, new_password: str):
    with _db_lock:
        conn = _get_conn()
        try:
            conn.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (_hash_password(new_password), user_id)
            )
            conn.commit()
        finally:
            conn.close()


def check_billing_password(password: str) -> bool:
    hashed = get_setting("billing_password_hash", "")
    if not hashed:
        return False
    return _check_password(password, hashed)


def update_billing_password(new_password: str):
    set_setting("billing_password_hash", _hash_password(new_password))


# ══════════════════════════════════════════════════════════════════════
#  LLM CALLS — Log every Gemini API call
# ══════════════════════════════════════════════════════════════════════

def log_llm_call(
    oi_number: str = "",
    model: str = "",
    call_type: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    is_error: int = 0,
    error_msg: str = "",
):
    """
    Log one Gemini API call. Cost is computed from current billing_settings.
    Safe to call even if DB is not yet initialized — silently ignores errors.
    """
    try:
        pricing = get_pricing()
        cost_usd = (
            (input_tokens  / 1_000_000) * pricing["input_price_per_1m"] +
            (output_tokens / 1_000_000) * pricing["output_price_per_1m"]
        )
        now = datetime.now()
        with _db_lock:
            conn = _get_conn()
            try:
                conn.execute("""
                    INSERT INTO llm_calls
                        (called_at,date,oi_number,model,call_type,
                         input_tokens,output_tokens,cost_usd,is_error,error_msg)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                """, (
                    now.isoformat(), now.strftime("%Y-%m-%d"),
                    oi_number or "", model or "", call_type or "",
                    int(input_tokens), int(output_tokens),
                    round(cost_usd, 8),
                    int(is_error), error_msg or ""
                ))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        log.debug("log_llm_call failed (non-critical): %s", e)


# ══════════════════════════════════════════════════════════════════════
#  OI RECORDS — Lifecycle tracking
# ══════════════════════════════════════════════════════════════════════

def upsert_oi(oi_number: str, **fields):
    """
    Insert or update an OI record. Safe to call multiple times.
    Known fields: status, carrier, pol, pod, vessel, has_comparison,
                  all_match, queued_at, scraped_at, completed_at
    """
    if not oi_number:
        return
    allowed = {
        "status", "carrier", "pol", "pod", "vessel",
        "has_comparison", "all_match",
        "queued_at", "scraped_at", "completed_at"
    }
    cols = {k: v for k, v in fields.items() if k in allowed and v is not None}
    cols["updated_at"] = datetime.now().isoformat()

    try:
        with _db_lock:
            conn = _get_conn()
            try:
                # Try update first, then insert if not exists
                existing = conn.execute(
                    "SELECT oi_number FROM oi_records WHERE oi_number=?", (oi_number,)
                ).fetchone()

                if existing:
                    if cols:
                        set_clause = ", ".join(f"{k}=?" for k in cols)
                        conn.execute(
                            f"UPDATE oi_records SET {set_clause} WHERE oi_number=?",
                            list(cols.values()) + [oi_number]
                        )
                else:
                    cols["oi_number"] = oi_number
                    keys = ", ".join(cols.keys())
                    placeholders = ", ".join("?" for _ in cols)
                    conn.execute(
                        f"INSERT INTO oi_records({keys}) VALUES({placeholders})",
                        list(cols.values())
                    )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        log.debug("upsert_oi failed (non-critical): %s", e)


def compute_oi_status(comp_data: dict) -> str:
    """
    Compute OI status from comparison result.
    'completed' — all fields are MATCH or UPDATED (no MISMATCH, no ADDED)
    'scraped'   — has comparison but mismatches/additions remain
    """
    if not comp_data:
        return "pending"
    for tab in ["Parties", "Carrier", "Cargo", "Compliance", "Routing"]:
        for item in comp_data.get(tab, []):
            if isinstance(item, dict) and "fields" in item:
                for f in item.get("fields", []):
                    if f.get("status") in ("MISMATCH", "ADDED"):
                        return "scraped"
                # Also check transshipments
                for ts in item.get("transshipments", []):
                    if ts.get("status") in ("MISMATCH", "ADDED"):
                        return "scraped"
            elif isinstance(item, dict):
                if item.get("status") in ("MISMATCH", "ADDED"):
                    return "scraped"
    return "completed"


def get_oi_summary() -> dict:
    """Return counts: pending, scraped, completed, total."""
    with _db_lock:
        conn = _get_conn()
        try:
            rows = conn.execute("""
                SELECT status, COUNT(*) as cnt
                FROM oi_records
                GROUP BY status
            """).fetchall()
            counts = {r["status"]: r["cnt"] for r in rows}
            total = sum(counts.values())
            return {
                "pending":   counts.get("pending", 0),
                "scraped":   counts.get("scraped", 0),
                "completed": counts.get("completed", 0),
                "total":     total,
            }
        finally:
            conn.close()


def get_oi_daily(from_date: str = None, to_date: str = None) -> list:
    """Day-by-day counts of OI scraped + completed."""
    with _db_lock:
        conn = _get_conn()
        try:
            where = []
            params = []
            if from_date:
                where.append("DATE(COALESCE(scraped_at, queued_at)) >= ?")
                params.append(from_date)
            if to_date:
                where.append("DATE(COALESCE(scraped_at, queued_at)) <= ?")
                params.append(to_date)
            where_sql = ("WHERE " + " AND ".join(where)) if where else ""

            rows = conn.execute(f"""
                SELECT
                    DATE(COALESCE(scraped_at, queued_at)) as day,
                    COUNT(*) as total,
                    SUM(CASE WHEN has_comparison=1 THEN 1 ELSE 0 END) as scraped,
                    SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) as completed
                FROM oi_records
                {where_sql}
                GROUP BY day
                ORDER BY day
            """, params).fetchall()
            return [dict(r) for r in rows if r["day"]]
        finally:
            conn.close()


def get_oi_peak_days(limit: int = 5) -> list:
    with _db_lock:
        conn = _get_conn()
        try:
            rows = conn.execute("""
                SELECT DATE(COALESCE(scraped_at, queued_at)) as day, COUNT(*) as total
                FROM oi_records
                WHERE day IS NOT NULL
                GROUP BY day
                ORDER BY total DESC
                LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ══════════════════════════════════════════════════════════════════════
#  LLM ANALYTICS
# ══════════════════════════════════════════════════════════════════════

def get_billing_summary(from_date: str = None, to_date: str = None) -> dict:
    """Overall billing totals for a date range."""
    pricing = get_pricing()
    inr_rate = pricing["usd_to_inr"]

    with _db_lock:
        conn = _get_conn()
        try:
            where, params = _date_where(from_date, to_date)
            row = conn.execute(f"""
                SELECT
                    COUNT(*) as total_calls,
                    SUM(is_error) as total_errors,
                    SUM(input_tokens)  as total_input_tokens,
                    SUM(output_tokens) as total_output_tokens,
                    SUM(cost_usd)      as total_cost_usd
                FROM llm_calls {where}
            """, params).fetchone()

            total_cost_usd = row["total_cost_usd"] or 0.0
            return {
                "total_calls":         row["total_calls"] or 0,
                "total_errors":        row["total_errors"] or 0,
                "total_input_tokens":  row["total_input_tokens"] or 0,
                "total_output_tokens": row["total_output_tokens"] or 0,
                "total_cost_usd":      round(total_cost_usd, 4),
                "total_cost_inr":      round(total_cost_usd * inr_rate, 2),
                "usd_to_inr":          inr_rate,
            }
        finally:
            conn.close()


def get_billing_daily(from_date: str = None, to_date: str = None) -> list:
    """Day-by-day cost and call counts."""
    pricing = get_pricing()
    inr_rate = pricing["usd_to_inr"]

    with _db_lock:
        conn = _get_conn()
        try:
            where, params = _date_where(from_date, to_date)
            rows = conn.execute(f"""
                SELECT
                    date,
                    COUNT(*) as calls,
                    SUM(is_error) as errors,
                    SUM(input_tokens) as input_tokens,
                    SUM(output_tokens) as output_tokens,
                    SUM(cost_usd) as cost_usd
                FROM llm_calls {where}
                GROUP BY date
                ORDER BY date
            """, params).fetchall()
            result = []
            for r in rows:
                cost_usd = r["cost_usd"] or 0.0
                result.append({
                    "date":         r["date"],
                    "calls":        r["calls"],
                    "errors":       r["errors"] or 0,
                    "input_tokens": r["input_tokens"] or 0,
                    "output_tokens":r["output_tokens"] or 0,
                    "cost_usd":     round(cost_usd, 4),
                    "cost_inr":     round(cost_usd * inr_rate, 2),
                })
            return result
        finally:
            conn.close()


def get_billing_by_model(from_date: str = None, to_date: str = None) -> list:
    """Per-model breakdown."""
    pricing = get_pricing()
    inr_rate = pricing["usd_to_inr"]

    with _db_lock:
        conn = _get_conn()
        try:
            where, params = _date_where(from_date, to_date)
            rows = conn.execute(f"""
                SELECT
                    model,
                    COUNT(*) as calls,
                    SUM(is_error) as errors,
                    SUM(input_tokens) as input_tokens,
                    SUM(output_tokens) as output_tokens,
                    SUM(cost_usd) as cost_usd
                FROM llm_calls {where}
                GROUP BY model
                ORDER BY calls DESC
            """, params).fetchall()
            result = []
            for r in rows:
                calls = r["calls"] or 1
                errors = r["errors"] or 0
                cost_usd = r["cost_usd"] or 0.0
                result.append({
                    "model":        r["model"] or "unknown",
                    "calls":        r["calls"],
                    "errors":       errors,
                    "error_pct":    round((errors / calls) * 100, 1),
                    "input_tokens": r["input_tokens"] or 0,
                    "output_tokens":r["output_tokens"] or 0,
                    "cost_usd":     round(cost_usd, 4),
                    "cost_inr":     round(cost_usd * inr_rate, 2),
                })
            return result
        finally:
            conn.close()


def get_billing_by_type(from_date: str = None, to_date: str = None) -> list:
    """Per call_type breakdown."""
    pricing = get_pricing()
    inr_rate = pricing["usd_to_inr"]

    with _db_lock:
        conn = _get_conn()
        try:
            where, params = _date_where(from_date, to_date)
            rows = conn.execute(f"""
                SELECT
                    call_type,
                    COUNT(*) as calls,
                    SUM(is_error) as errors,
                    SUM(input_tokens) as input_tokens,
                    SUM(output_tokens) as output_tokens,
                    SUM(cost_usd) as cost_usd
                FROM llm_calls {where}
                GROUP BY call_type
                ORDER BY calls DESC
            """, params).fetchall()
            result = []
            for r in rows:
                cost_usd = r["cost_usd"] or 0.0
                result.append({
                    "call_type":    r["call_type"] or "unknown",
                    "label":        (r["call_type"] or "unknown").replace("_", " ").title(),
                    "calls":        r["calls"],
                    "errors":       r["errors"] or 0,
                    "input_tokens": r["input_tokens"] or 0,
                    "output_tokens":r["output_tokens"] or 0,
                    "cost_usd":     round(cost_usd, 4),
                    "cost_inr":     round(cost_usd * inr_rate, 2),
                })
            return result
        finally:
            conn.close()


def get_billing_peak_days(limit: int = 5) -> list:
    """Top N days by call volume."""
    pricing = get_pricing()
    inr_rate = pricing["usd_to_inr"]

    with _db_lock:
        conn = _get_conn()
        try:
            rows = conn.execute("""
                SELECT date, COUNT(*) as calls, SUM(cost_usd) as cost_usd
                FROM llm_calls
                GROUP BY date
                ORDER BY calls DESC
                LIMIT ?
            """, (limit,)).fetchall()
            return [{
                "date":     r["date"],
                "calls":    r["calls"],
                "cost_inr": round((r["cost_usd"] or 0.0) * inr_rate, 2),
            } for r in rows]
        finally:
            conn.close()


def _date_where(from_date: str, to_date: str) -> tuple:
    """Build a WHERE clause for date filtering llm_calls."""
    clauses, params = [], []
    if from_date:
        clauses.append("date >= ?")
        params.append(from_date)
    if to_date:
        clauses.append("date <= ?")
        params.append(to_date)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


# ══════════════════════════════════════════════════════════════════════
#  FEEDBACK
# ══════════════════════════════════════════════════════════════════════

def save_feedback(
    oi_number: str,
    user_id: int,
    username: str,
    parties_ok=None,
    carrier_ok=None,
    cargo_ok=None,
    routing_ok=None,
    documents_ok=None,
    comment: str = "",
):
    now = datetime.now().isoformat()
    with _db_lock:
        conn = _get_conn()
        try:
            existing = conn.execute(
                "SELECT id FROM feedback WHERE oi_number=?",
                (oi_number,)
            ).fetchone()

            if existing:
                conn.execute("""
                    UPDATE feedback SET
                        user_id=?, username=?,
                        parties_ok=?, carrier_ok=?, cargo_ok=?,
                        routing_ok=?, documents_ok=?, comment=?,
                        updated_at=?
                    WHERE oi_number=?
                """, (user_id, username, parties_ok, carrier_ok, cargo_ok, routing_ok, documents_ok,
                      comment, now, oi_number))
                
                conn.execute("DELETE FROM feedback WHERE oi_number=? AND id != ?", (oi_number, existing["id"]))
            else:
                conn.execute("""
                    INSERT INTO feedback
                        (oi_number,user_id,username,submitted_at,parties_ok,carrier_ok,
                         cargo_ok,routing_ok,documents_ok,comment)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                """, (oi_number, user_id, username, now,
                      parties_ok, carrier_ok, cargo_ok, routing_ok, documents_ok, comment))
            conn.commit()
        finally:
            conn.close()


def get_feedback_list(from_date: str = None, to_date: str = None, oi_filter: str = "") -> list:
    """
    Return OI records joined with their feedback (if any).
    Returns all OIs that have been scraped or completed.
    """
    with _db_lock:
        conn = _get_conn()
        try:
            clauses, params = ["o.status IN ('scraped','completed')"], []
            if from_date:
                clauses.append("DATE(COALESCE(o.scraped_at, o.queued_at)) >= ?")
                params.append(from_date)
            if to_date:
                clauses.append("DATE(COALESCE(o.scraped_at, o.queued_at)) <= ?")
                params.append(to_date)
            if oi_filter:
                clauses.append("o.oi_number LIKE ?")
                params.append(f"%{oi_filter}%")
            where = "WHERE " + " AND ".join(clauses)

            rows = conn.execute(f"""
                SELECT
                    o.oi_number,
                    o.status,
                    o.carrier,
                    o.pol,
                    o.pod,
                    o.scraped_at,
                    o.completed_at,
                    f.parties_ok,
                    f.carrier_ok,
                    f.cargo_ok,
                    f.routing_ok,
                    f.documents_ok,
                    f.comment,
                    f.username as reviewed_by,
                    f.submitted_at as reviewed_at
                FROM oi_records o
                LEFT JOIN feedback f ON o.oi_number = f.oi_number
                {where}
                GROUP BY o.oi_number
                ORDER BY o.scraped_at DESC
            """, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_feedback_export_data(from_date: str = None, to_date: str = None) -> list:
    """Same as get_feedback_list but for Excel export — all columns."""
    return get_feedback_list(from_date, to_date)
