"""
jordex/update_browser.py — Persistent browser for Jordex updates
================================================================
Single browser instance shared across all update requests.
Queue-based: multiple Update clicks are processed sequentially.
Browser stays open for 5 minutes after last update, then auto-closes.
"""

import threading
import time
import queue as queue_mod

from config import cfg, get_logger

log = get_logger(__name__)

_browser_lock = threading.Lock()
_update_queue = queue_mod.Queue()
_worker_thread = None
_active_page = None
_active_context = None
_pw_instance = None
_last_activity = 0
_IDLE_TIMEOUT = 300  # 5 minutes


def _get_or_create_browser():
    """Return existing page or create new browser + login."""
    global _active_page, _active_context, _pw_instance, _last_activity

    if _active_page:
        try:
            # Test if page is still alive
            _active_page.evaluate("() => true")
            _last_activity = time.time()
            return _active_page
        except:
            log.warning("Update browser died — recreating")
            _active_page = None
            _active_context = None
            _pw_instance = None

    # Create fresh browser
    from playwright.sync_api import sync_playwright
    from jordex.browser import apply_zoom, set_load_type_all

    log.info("Opening persistent update browser...")
    pw = sync_playwright().start()
    _pw_instance = pw

    session_path = cfg.PROJECT_ROOT / "session_update"
    session_path.mkdir(parents=True, exist_ok=True)

    context = pw.chromium.launch_persistent_context(
        user_data_dir=str(session_path),
        headless=cfg.BROWSER_HEADLESS,
        channel="chrome",
        viewport=None,
        args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
        ignore_default_args=["--enable-automation"],
    )
    _active_context = context

    page = context.new_page()
    page.set_default_timeout(30000)
    _active_page = page

    # Login
    page.goto(cfg.JORDEX_BASE_URL, wait_until="domcontentloaded", timeout=90000)
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
        page.evaluate(f"""() => {{
            const scale = {cfg.BROWSER_ZOOM};
            const inv = 1 / scale;
            document.documentElement.style.zoom = scale;
            document.documentElement.style.width = (inv * 100) + '%';
            document.documentElement.style.height = (inv * 100) + '%';
            document.body.style.overflow = 'auto';
            document.body.style.minHeight = '100vh';
        }}""")
    except:
        pass
    page.wait_for_timeout(3000)

    # Check if already logged in
    if "jit.jordex.com" in page.url.lower():
        on_auth = any(x in page.url.lower() for x in ["auth.myfreight", "login.microsoftonline"])
        if not on_auth:
            log.info("Update browser: session reused, already logged in")
            _last_activity = time.time()
            return page

    # Full login needed
    from jordex.login import _handle_auth0, _handle_microsoft_login, _is_on_auth0, _is_on_microsoft, _is_on_app
    if _is_on_auth0(page):
        _handle_auth0(page)
    if _is_on_microsoft(page):
        _handle_microsoft_login(page)
    elif _is_on_auth0(page):
        _handle_auth0(page)
        if _is_on_microsoft(page):
            _handle_microsoft_login(page)

    page.wait_for_timeout(3000)
    if not _is_on_app(page):
        page.goto(cfg.JORDEX_BASE_URL, wait_until="load")
        page.wait_for_timeout(3000)

    _last_activity = time.time()
    log.info("Update browser: logged in successfully")
    return page


def _close_browser():
    """Close the persistent update browser."""
    global _active_page, _active_context, _pw_instance
    log.info("Closing persistent update browser...")
    try:
        if _active_context:
            try: _active_context.close()
            except: pass
        if _pw_instance:
            try: _pw_instance.stop()
            except: pass
    except: pass
    _active_page = None
    _active_context = None
    _pw_instance = None


def _worker_loop():
    """Process update queue items sequentially, auto-close on idle."""
    global _last_activity

    while True:
        try:
            # Wait for next item with timeout
            try:
                item = _update_queue.get(timeout=30)
            except queue_mod.Empty:
                # Check idle timeout
                if _active_page and (time.time() - _last_activity) > _IDLE_TIMEOUT:
                    log.info("Update browser idle for %ds — closing", _IDLE_TIMEOUT)
                    _close_browser()
                continue

            folder_name = item["folder"]
            fields = item["fields"]
            status_dict = item["status_ref"]

            status_dict["status"] = "running"
            status_dict["message"] = f"Processing {folder_name}..."

            try:
                page = _get_or_create_browser()
                if not page:
                    status_dict["status"] = "failed"
                    status_dict["message"] = "Could not open browser"
                    continue

                from jordex.browser import apply_zoom, set_load_type_all
                from jordex.updater import run_import_update

                apply_zoom(page)
                success = run_import_update(page, folder_name, fields)

                status_dict["status"] = "completed" if success else "failed"
                status_dict["message"] = f"{'Updated' if success else 'Failed'}: {folder_name}"
                _last_activity = time.time()

            except Exception as e:
                err = str(e)
                status_dict["status"] = "failed"
                status_dict["message"] = f"Error: {err[:200]}"
                if "browser has been closed" in err or "Target page" in err:
                    _close_browser()

            _update_queue.task_done()

        except Exception as e:
            log.error("Update worker loop error: %s", e)
            time.sleep(2)


def _ensure_worker():
    """Start the worker thread if not running."""
    global _worker_thread
    if _worker_thread and _worker_thread.is_alive():
        return
    _worker_thread = threading.Thread(target=_worker_loop, daemon=True)
    _worker_thread.start()
    log.info("Update browser worker thread started")


# ── Public status tracking ──
_update_statuses = {}


def queue_update(folder_name: str, fields: dict) -> bool:
    """Add an update to the persistent browser queue. Returns immediately."""
    _ensure_worker()

    status_ref = {
        "status": "queued",
        "message": f"Queued: {folder_name}",
        "queued_at": time.time(),
    }
    _update_statuses[folder_name] = status_ref

    _update_queue.put({
        "folder": folder_name,
        "fields": fields,
        "status_ref": status_ref,
    })

    log.info("Update queued: %s (queue depth: %d)", folder_name, _update_queue.qsize())
    return True


def get_update_status(folder_name: str) -> dict:
    """Get current status for a queued update."""
    return _update_statuses.get(folder_name, {"status": "idle", "message": "No update queued"})


def get_queue_depth() -> int:
    """How many updates are waiting."""
    return _update_queue.qsize()


def close_update_browser():
    """Manually close the persistent update browser."""
    _close_browser()