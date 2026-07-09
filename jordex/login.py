"""
jordex/login.py — Jordex portal login via Auth0 + Microsoft OAuth + MFA
=========================================================================
Uses persistent browser context (session_import/) so MFA is only needed once.
Flow: Jordex → Auth0 ("Continue with Azure") → Microsoft (email/password) → MFA → Dashboard

Usage:
    from jordex.login import login_flow, get_page, close_browser, start_login_and_process
"""

import os
import sys
import base64
import time
import threading
from pathlib import Path

from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PlaywrightTimeout,
)

from config import cfg, get_logger

log = get_logger(__name__)

# ─── Config ───────────────────────────────────────────────────────────

SESSION_DIR = os.getenv("SESSION_DIR", "./session_import")
MFA_TIMEOUT = int(os.getenv("MFA_TIMEOUT", "120")) * 1000
NAV_TIMEOUT = int(os.getenv("NAVIGATION_TIMEOUT", "30")) * 1000
EL_TIMEOUT  = int(os.getenv("ELEMENT_TIMEOUT", "10")) * 1000
SLOW_MO     = int(os.getenv("SLOW_MO", "0"))

MFA_SCREENSHOT_PATH = Path("static/mfa_screenshot.png")

# ─── Shared state ─────────────────────────────────────────────────────

_active_page = None
_active_context = None
_pw_instance = None

login_status = {
    "state": "idle",
    "message": "",
    "mfa_screenshot": None,
    "mfa_number": None,
    "url": "",
    "error": None,
}


def _set_status(state, message="", **kwargs):
    login_status["state"] = state
    login_status["message"] = message
    for k, v in kwargs.items():
        login_status[k] = v
    log.info("LOGIN: [%s] %s", state, message)


def get_status() -> dict:
    return dict(login_status)


def get_page():
    return _active_page


# ─── Utility helpers ──────────────────────────────────────────────────

def _visible(page, selector, timeout=3000):
    try:
        page.locator(selector).first.wait_for(state="visible", timeout=timeout)
        return True
    except PlaywrightTimeout:
        return False


def _click_if_visible(page, selector, timeout=3000):
    if _visible(page, selector, timeout):
        page.locator(selector).first.click()
        return True
    return False


def _is_on_app(page):
    url = page.url.lower()
    on_jordex = "jit.jordex.com" in url
    on_auth = any(x in url for x in ["auth.myfreight.nl", "login.microsoftonline", "login.live.com"])
    return on_jordex and not on_auth


def _is_on_auth0(page):
    return "auth.myfreight.nl" in page.url.lower()


def _is_on_microsoft(page):
    url = page.url.lower()
    return any(x in url for x in ["login.microsoftonline", "login.live.com"])


def _has_error(page):
    for sel in ['#usernameError', '#passwordError', '#errorText', '.alert-error', '#error_description']:
        if _visible(page, sel, timeout=1500):
            text = page.locator(sel).first.inner_text().strip()
            if text:
                return text
    return None


def _wait_for_dashboard_ready(page, timeout=20000):
    markers = ['text=Shipments', 'th:has-text("Shipment")', 'table', 'nav']
    try:
        page.locator(" , ".join(markers)).first.wait_for(state="visible", timeout=timeout)
        return True
    except PlaywrightTimeout:
        return False


# ─── Auth0 ────────────────────────────────────────────────────────────

def _handle_auth0(page):
    _set_status("auth0", "Handling Auth0 login...")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1000)
    
    _set_status("auth0", "Clicking Continue with Microsoft/Azure...")
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(1000)

    clicked_oauth = False
    for sel in [
        'button:has-text("Continue with Microsoft")', 'a:has-text("Continue with Microsoft")',
        'button:has-text("Continue with Azure")', 'a:has-text("Continue with Azure")',
        '[data-provider="windowslive"]', '[data-provider="waad"]',
        'button:has-text("Azure")', 'a:has-text("Azure")',
    ]:
        if _click_if_visible(page, sel, timeout=1500):
            clicked_oauth = True
            break

    if clicked_oauth:
        try:
            page.wait_for_url(
                lambda url: "login.microsoftonline" in url or "login.live" in url,
                timeout=NAV_TIMEOUT,
            )
        except PlaywrightTimeout:
            pass
        return

    # Fallback: Check if native email/password fields are visible
    email_sel = 'input[type="email"], input[name="username"]'
    pwd_sel = 'input[type="password"], input[name="password"]'
    
    if _visible(page, email_sel, timeout=2000):
        _set_status("auth0", "Entering direct Auth0 credentials...")
        email = getattr(cfg, "JORDEX_EMAIL", "")
        pwd = getattr(cfg, "JORDEX_PASSWORD", "")
        
        page.locator(email_sel).first.fill(email)
        if _visible(page, pwd_sel, timeout=1000):
            page.locator(pwd_sel).first.fill(pwd)
            
        # Click the Continue button
        btn_sel = 'button[type="submit"], button[name="action"], button:has-text("Continue")'
        if _click_if_visible(page, btn_sel):
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except:
                pass


# ─── Microsoft login ─────────────────────────────────────────────────

def _handle_microsoft_login(page):
    _set_status("microsoft", "Microsoft login page...")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(2000)

    EMAIL = cfg.JORDEX_EMAIL
    PASSWORD = cfg.JORDEX_PASSWORD

    # Pick an account
    if _visible(page, 'text="Pick an account"', timeout=5000):
        target = EMAIL.lower()
        body_text = (page.locator("body").inner_text() or "").lower()

        if target in body_text:
            _set_status("microsoft", "Selecting account...")
            for loc in [
                page.get_by_text(target, exact=False),
                page.locator(f'small:has-text("{target}")'),
            ]:
                if loc.count() > 0:
                    try:
                        loc.first.click(timeout=3000)
                        break
                    except:
                        continue
        else:
            _set_status("microsoft", "Using another account...")
            _click_if_visible(page, '#otherTile', timeout=5000) or \
            _click_if_visible(page, 'text="Use another account"', timeout=3000)

        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(2000)

    # Email step
    if _visible(page, 'input[type="email"], input[name="loginfmt"]', timeout=3000):
        _set_status("microsoft", f"Entering email: {EMAIL}")
        email_input = page.locator('input[type="email"], input[name="loginfmt"]').first

        page.evaluate("""() => {
            const el = document.querySelector('input[type="email"], input[name="loginfmt"]');
            if (el) { el.focus(); el.scrollIntoView({block: 'center'}); }
        }""")
        page.wait_for_timeout(300)
        email_input.fill("")
        email_input.fill(EMAIL)
        page.wait_for_timeout(500)

        page.keyboard.press("Enter")
        page.wait_for_timeout(1000)
        try:
            page.evaluate("""() => {
                const btn = document.querySelector('#idSIButton9')
                         || document.querySelector('input[type="submit"]')
                         || document.querySelector('button[type="submit"]');
                if (btn) btn.click();
            }""")
        except Exception:
            pass
        page.wait_for_timeout(2000)
        page.wait_for_load_state("domcontentloaded")

        try:
            page.wait_for_selector(
                'input[type="password"], input[name="passwd"]',
                timeout=8000, state="visible"
            )
        except PlaywrightTimeout:
            pass

    # Password step
    if _visible(page, 'input[type="password"], input[name="passwd"]', timeout=5000):
        _set_status("microsoft", "Entering password...")
        pw_input = page.locator('input[type="password"], input[name="passwd"]').first

        page.evaluate("""() => {
            const pw = document.querySelector('input[type="password"], input[name="passwd"]');
            if (pw) { pw.focus(); pw.scrollIntoView({block: 'center'}); }
        }""")
        page.wait_for_timeout(500)
        pw_input.fill(PASSWORD)
        page.wait_for_timeout(500)

        page.keyboard.press("Enter")
        page.wait_for_timeout(1000)
        try:
            page.evaluate("""() => {
                const btn = document.querySelector('#idSIButton9')
                         || document.querySelector('input[type="submit"]')
                         || document.querySelector('button[type="submit"]');
                if (btn) btn.click();
            }""")
        except Exception:
            pass
        page.wait_for_timeout(3000)

        error = _has_error(page)
        if error:
            _set_status("error", f"Password rejected: {error}", error=error)
            return

    # Stay signed in
    if _visible(page, 'text="Stay signed in?"', timeout=5000):
        try:
            page.evaluate("""() => {
                const btn = document.querySelector('#idSIButton9')
                         || document.querySelector('button[type="submit"]');
                if (btn) btn.click();
            }""")
        except Exception:
            pass
        page.wait_for_timeout(2000)

    # Permissions
    if _visible(page, 'text="Permissions requested"', timeout=3000):
        try:
            page.evaluate("() => { const b = document.querySelector('#idBtn_Accept'); if(b) b.click(); }")
        except Exception:
            pass
        page.wait_for_timeout(2000)

    if _visible(page, '#idBtn_Accept', timeout=2000):
        try:
            page.evaluate("() => { const b = document.querySelector('#idBtn_Accept'); if(b) b.click(); }")
        except Exception:
            pass
        page.wait_for_timeout(2000)

    # MFA
    if not _is_on_app(page):
        _handle_mfa(page)


def _handle_mfa(page):
    """Capture MFA screenshot and wait for approval."""
    if _is_on_app(page):
        return

    _set_status("mfa_required", "MFA required. Approve on your phone.")
    page.wait_for_timeout(2000)

    # Extract MFA number
    mfa_number = None
    for sel in ['#idRichContext_DisplaySign', '.display-sign-container', '[id*="DisplaySign"]']:
        if _visible(page, sel, timeout=2000):
            try:
                mfa_number = page.locator(sel).first.inner_text().strip()
                break
            except:
                pass

    # Screenshot
    MFA_SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    screenshot_bytes = page.screenshot()
    MFA_SCREENSHOT_PATH.write_bytes(screenshot_bytes)
    b64 = base64.b64encode(screenshot_bytes).decode("utf-8")

    _set_status(
        "mfa_required",
        f"Enter {mfa_number} on your Authenticator app" if mfa_number else "Approve on your Authenticator app",
        mfa_screenshot=b64,
        mfa_number=mfa_number,
    )

    # Wait for MFA
    try:
        page.wait_for_url(lambda url: "jit.jordex.com" in url, timeout=MFA_TIMEOUT)
        _set_status("logged_in", "MFA approved. Logged in.", mfa_screenshot=None)
    except PlaywrightTimeout:
        if _is_on_app(page):
            _set_status("logged_in", "Logged in.", mfa_screenshot=None)
        else:
            _set_status("error", "MFA timeout. Try again.", error="mfa_timeout")


# ─── Main login flow ─────────────────────────────────────────────────

def login_flow():
    """Full login flow using persistent context (Auth0 → Microsoft → MFA)."""
    global _active_page, _active_context, _pw_instance

    EMAIL = cfg.JORDEX_EMAIL
    PASSWORD = cfg.JORDEX_PASSWORD

    if not EMAIL or not PASSWORD:
        _set_status("error", "JORDEX_IMPORT_EMAIL and JORDEX_IMPORT_PASSWORD not set", error="no_credentials")
        return False

    _set_status("starting", "Opening browser...")

    session_path = str(Path(SESSION_DIR).resolve())
    Path(session_path).mkdir(parents=True, exist_ok=True)

    pw = sync_playwright().start()
    _pw_instance = pw

    context = pw.chromium.launch_persistent_context(
        user_data_dir=session_path,
        headless=cfg.BROWSER_HEADLESS,
        channel="chrome",
        slow_mo=SLOW_MO,
        viewport=None,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--start-maximized",
           
        ],
        ignore_default_args=["--enable-automation"],
    )
    _active_context = context

    page = context.new_page()
    page.set_default_timeout(NAV_TIMEOUT)
    _active_page = page

    _set_status("starting", f"Navigating to {cfg.JORDEX_BASE_URL}...")
    page.goto(cfg.JORDEX_BASE_URL, wait_until="domcontentloaded", timeout=90000)

    # Apply zoom
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
        page.evaluate(f"""() => {{
            const scale = {cfg.BROWSER_ZOOM};
            const inverseScale = 1 / scale;
            document.documentElement.style.zoom = scale;
            document.documentElement.style.width = (inverseScale * 100) + '%';
            document.documentElement.style.height = (inverseScale * 100) + '%';
            document.body.style.overflow = 'auto';
            document.body.style.minHeight = '100vh';
        }}""")
    except:
        pass

    page.wait_for_timeout(3000)

    # Already logged in?
    if _is_on_app(page):
        if _wait_for_dashboard_ready(page, timeout=8000):
            _set_status("logged_in", "Session reused. Dashboard ready.")
            return True
        else:
            page.reload(wait_until="load", timeout=15000)
            _wait_for_dashboard_ready(page, timeout=10000)
            if _is_on_app(page):
                _set_status("logged_in", "Dashboard ready after refresh.")
                return True

    # Auth0
    if _is_on_auth0(page):
        _handle_auth0(page)

    # Microsoft
    if _is_on_microsoft(page):
        _handle_microsoft_login(page)
    elif _is_on_auth0(page):
        _handle_auth0(page)
        if _is_on_microsoft(page):
            _handle_microsoft_login(page)

    # Final check
    _wait_for_dashboard_ready(page, timeout=15000)
    if not _is_on_app(page):
        page.goto(cfg.JORDEX_BASE_URL, wait_until="load")
        page.wait_for_timeout(3000)

    if _is_on_app(page):
        _set_status("logged_in", "Login complete.", url=page.url)
        return True
    elif login_status["state"] != "error":
        _set_status("error", f"Login may have failed. URL: {page.url}", error="unknown")
        return False

    return False


# ─── Public interface ─────────────────────────────────────────────────

def start_login():
    """Start login only (no processing). Returns immediately."""
    if login_status["state"] in ("starting", "auth0", "microsoft", "mfa_required"):
        return False
    login_status["mfa_screenshot"] = None
    login_status["mfa_number"] = None
    login_status["error"] = None
    t = threading.Thread(target=login_flow, daemon=True)
    t.start()
    return True


def start_login_and_process(approve_mode="auto"):
    """Login then run scrape queue on the SAME page/thread."""
    if login_status["state"] in ("starting", "auth0", "microsoft", "mfa_required"):
        return False
    login_status["mfa_screenshot"] = None
    login_status["mfa_number"] = None
    login_status["error"] = None

    def _combined_flow():
        success = login_flow()
        if success and login_status["state"] == "logged_in" and _active_page:
            _set_status("processing", "Login done. Starting autonomous scrape...")
            try:
                from jordex.scraper import run_scrape_queue
                run_scrape_queue(_active_page)
                _set_status("logged_in", "Scrape complete. Review in Shipments tab.")
            except Exception as e:
                log.error("Scrape error: %s", e)
                _set_status("logged_in", f"Scrape error: {str(e)[:100]}")

    t = threading.Thread(target=_combined_flow, daemon=True)
    t.start()
    return True


def close_browser():
    """Cleanly close browser and reset state."""
    global _active_page, _active_context, _pw_instance
    try:
        if _active_context:
            try: _active_context.close()
            except: pass
        if _pw_instance:
            try: _pw_instance.stop()
            except: pass
    except:
        pass
    _active_page = None
    _active_context = None
    _pw_instance = None
    _set_status("idle", "Browser closed.")