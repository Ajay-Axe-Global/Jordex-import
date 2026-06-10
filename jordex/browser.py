"""
jordex/browser.py — Jordex browser navigation and page-level helpers
=====================================================================
Handles zoom, search/open shipments, go_back, save, load type filter,
dismiss popups, and approval flow.

All functions take a Playwright Page as first argument.

Usage:
    from jordex.browser import (
        apply_zoom, search_and_open, go_back, set_load_type_all,
        click_save, click_popup_save, dismiss_all_popups, wait_approve,
    )
"""

import time
import threading

from playwright.sync_api import Page

from config import cfg, get_logger

log = get_logger(__name__)

# ─── Approval events ─────────────────────────────────────────────────

_approve_event = threading.Event()
_skip_event = threading.Event()


def signal_approve():
    _approve_event.set()


def signal_skip():
    _skip_event.set()


# ─── Zoom ─────────────────────────────────────────────────────────────

# def apply_zoom(page):
#     """Apply 0.75x zoom — matches login.py's exact approach."""
#     try:
#         page.evaluate("""() => {
#             const scale = 0.75;
#             const inverseScale = 1 / scale;
#             document.documentElement.style.zoom = scale;
#             document.documentElement.style.width = (inverseScale * 100) + '%';
#             document.documentElement.style.height = (inverseScale * 100) + '%';
#             document.body.style.overflow = 'auto';
#             document.body.style.minHeight = '100vh';
#             const main = document.querySelector('main') || document.querySelector('.main-content');
#             if (main) main.style.paddingBottom = '100px';
#         }""")
#     except Exception:
#         pass


def apply_zoom(page: Page):
    """Enforce 0.75x zoom for stable UI interaction."""
    try:
        page.evaluate("document.body.style.zoom = '0.75'")
    except Exception:
        pass

    
# def apply_zoom(page: Page):
#     """Enforce 0.75x zoom — full documentElement approach matching login.py.
#     Must set on documentElement (not just body) so fixed-position elements
#     (headers, tabs, sidebars) are also zoomed. Width/height compensation
#     prevents clipping after zoom shrinks the viewport."""
#     try:
#         page.evaluate("""() => {
#             const scale = 0.75;
#             const inverseScale = 1 / scale;
#             document.documentElement.style.zoom = scale;
#             document.documentElement.style.width = (inverseScale * 100) + '%';
#             document.documentElement.style.height = (inverseScale * 100) + '%';
#             document.body.style.overflow = 'auto';
#             document.body.style.minHeight = '100vh';
#         }""")
#     except Exception:
#         pass

# ─── Load type filter ─────────────────────────────────────────────────

def set_load_type_all(page: Page):
    """Set Load type filter to 'All' using the arrow icon click approach."""
    try:
        result = page.evaluate("""async () => {
            const wait = ms => new Promise(r => setTimeout(r, ms));
            
            // Clear text search if any
            const closeBtn = document.querySelector('.el-input__icon.el-icon-circle-close');
            if (closeBtn) closeBtn.click();
            await wait(300);

            const wrappers = [...document.querySelectorAll('.filter-select-wrapper')];
            let changed = false;

            // 1. Set Load Type to All
            const loadType = wrappers.find(w => ['FCL', 'LCL', 'All'].some(v => w.innerText.includes(v)));
            if (loadType && !loadType.innerText.includes('All')) {
                const arrow = loadType.querySelector('.el-icon-arrow-right');
                if (arrow) {
                    arrow.click();
                    await wait(800);
                    const opts = [...document.querySelectorAll('.el-select-dropdown__item')].filter(el => el.offsetParent !== null);
                    const allOpt = opts.find(el => el.innerText.trim().toLowerCase() === 'all');
                    if (allOpt) allOpt.click();
                    await wait(800);
                    changed = true;
                }
            }

            // 2. Set Direction to Import
            const dirType = wrappers.find(w => ['Import', 'Export', 'All', 'Cross'].some(v => w.innerText.includes(v)));
            if (dirType && !dirType.innerText.includes('Import')) {
                const arrow = dirType.querySelector('.el-icon-arrow-right');
                if (arrow) {
                    arrow.click();
                    await wait(800);
                    const opts = [...document.querySelectorAll('.el-select-dropdown__item')].filter(el => el.offsetParent !== null);
                    const importOpt = opts.find(el => el.innerText.trim() === 'Import');
                    if (importOpt) importOpt.click();
                    await wait(800);
                    changed = true;
                }
            }
            return changed ? 'selected' : 'no_change';
        }""")

        if result == 'selected':
            page.wait_for_timeout(1000)
            try: page.locator(".el-loading-mask").wait_for(state="visible", timeout=3000)
            except: pass
            try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
            except: pass
            page.wait_for_timeout(2000)
    except Exception as e:
        log.warning("set_load_type_all error: %s", e)


# ─── Search and open shipment ─────────────────────────────────────────

def search_and_open(page: Page, oi_number: str) -> bool:
    """Search for an OI number in Jordex and open it. Returns True on success."""
    try:
        page.locator(".el-table__body").first.wait_for(state="visible", timeout=10000)
    except Exception:
        page.wait_for_timeout(3000)

    # Find and fill search input
    filled = False
    for attempt in range(1, 8):
        try:
            apply_zoom(page)
            
            for sel in [
                "input.el-input__inner[placeholder='Search']",
                "input.el-input__inner[placeholder*='search']",
                "input.el-input__inner[placeholder*='Search']",
                ".mf-search-input input",
            ]:
                try:
                    inp = page.locator(sel).first
                    if inp.is_visible(timeout=3000):
                        inp.click(); page.wait_for_timeout(500)
                        inp.fill(""); inp.fill(oi_number)
                        page.wait_for_timeout(500)
                        inp.press("Enter"); filled = True; break
                except: continue
            if filled: break
        except: pass

        if not filled and attempt == 4:
            try:
                page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load", timeout=30000)
                page.wait_for_timeout(3000); apply_zoom(page)
                try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
                except: pass
                page.wait_for_timeout(3000)
                set_load_type_all(page)
            except: pass

        if not filled and attempt < 7:
            page.wait_for_timeout(5000)

    if not filled:
        # JS fallback
        filled = page.evaluate(f"""() => {{
            const inp = [...document.querySelectorAll('input.el-input__inner')]
                .find(i => (i.placeholder||'').toLowerCase().includes('search') && i.offsetParent);
            if (inp) {{
                inp.focus(); inp.value = '{oi_number}';
                inp.dispatchEvent(new Event('input', {{bubbles:true}}));
                inp.dispatchEvent(new KeyboardEvent('keydown', {{key:'Enter',keyCode:13,bubbles:true}}));
                return true;
            }}
            return false;
        }}""")

    if not filled:
        return False

    # Wait for results
    page.wait_for_timeout(3000)
    try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
    except: pass
    page.wait_for_timeout(3000)

    # Find target row
    target_row = None
    for attempt in range(1, 6):
        for sel in [f"tr.shipment-row:has-text('{oi_number}')",
                    f".mf-table tr:has-text('{oi_number}')",
                    f"tbody tr:has-text('{oi_number}')",
                    f"tr:has-text('{oi_number}')'"]:
            try:
                rows = [r for r in page.locator(sel).all() if r.is_visible()]
                if rows: target_row = rows[0]; break
            except: continue
        if target_row: break
        if attempt < 5: page.wait_for_timeout(5000)

    if not target_row:
        return False

    # Click to open
    try:
        target_row.scroll_into_view_if_needed(timeout=3000)
        target_row.click(timeout=8000)
       
        page.wait_for_load_state("load", timeout=30000)
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except:
        try:
            target_row.evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
            page.wait_for_timeout(3000)
            apply_zoom(page)
        except:
            return False

    apply_zoom(page)
    try: page.wait_for_selector(".el-tabs__item", timeout=15000)
    except: pass
    page.wait_for_timeout(1000)
    return True


# ─── Go back to shipment list ─────────────────────────────────────────

def go_back(page: Page):
    """Return to shipment list, re-apply filters, clear search."""
    # Click Back button
    back_clicked = False
    try:
        clicked = page.evaluate("""() => {
            const btn = [...document.querySelectorAll('button')]
                .find(btn => btn.innerText.includes('Back'));
            if (btn) { btn.click(); return true; }
            return false;
        }""")
        if clicked:
            back_clicked = True
            page.wait_for_timeout(2000)
    except: pass

    if not back_clicked:
        try:
            page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load")
            page.wait_for_timeout(3000)
        except: pass

    # Wait for page to settle
    page.wait_for_timeout(1500)
    for _ in range(10):
        state = page.evaluate("""() => {
            const body = document.body.innerText || '';
            if (body.includes('unknown shipment mode') || body.includes('Unable to load'))
                return 'error';
            const table = document.querySelector('.el-table__body');
            if (table && table.offsetParent !== null) return 'ready';
            const loading = document.querySelector('.el-loading-mask');
            if (loading && loading.offsetParent !== null) return 'loading';
            return 'blank';
        }""")
        if state == 'ready': break
        if state == 'error':
            try: page.goto(cfg.JORDEX_OCEAN_URL, wait_until="load"); page.wait_for_timeout(3000)
            except: pass
            break
        page.wait_for_timeout(1000)

    # Wait for loading
    try: page.locator(".el-loading-mask").wait_for(state="hidden", timeout=15000)
    except: pass
    page.wait_for_timeout(2000)

    # Clear search bar
    try:
        page.evaluate("""() => {
            const inp = [...document.querySelectorAll('input.el-input__inner')]
                .find(i => (i.placeholder||'').toLowerCase().includes('search'));
            if (!inp || !inp.value) return false;
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, '');
            inp.dispatchEvent(new Event('input', {bubbles:true}));
            inp.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',keyCode:13,bubbles:true}));
            return true;
        }""")
        page.wait_for_timeout(2000)
    except: pass

    apply_zoom(page)


# ─── Save buttons ─────────────────────────────────────────────────────

def click_save(page: Page) -> bool:
    """Click main Save button and dismiss OK confirmation."""
    saved = False
    for sel in ["button.save-button.el-button--primary",
                "button.el-button--primary:has-text('Save')",
                "button:has(span:text-is('Save'))"]:
        try:
            btn = page.locator(sel).first
            if btn.is_visible(timeout=2000):
                btn.click(); saved = True; break
        except: continue

    if not saved:
        saved = page.evaluate("""() => {
            const btn = document.querySelector('button.save-button')
                || [...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Save');
            if (btn) { btn.click(); return true; } return false;
        }""")

    page.wait_for_timeout(2500)
    try:
        ok = page.locator("button:has-text('OK'):visible").first
        if ok.is_visible(timeout=2000): ok.click(); page.wait_for_timeout(1000)
    except: pass
    return bool(saved)


def click_popup_save(page: Page) -> bool:
    """Click Save inside a popup/dialog."""
    try:
        btn = page.locator(".mf-form__footer-buttons .el-button--primary").last
        if btn.is_visible(timeout=3000):
            btn.click(); page.wait_for_timeout(2000)
            try:
                ok = page.locator("button:has-text('OK'):visible").first
                if ok.is_visible(timeout=2000): ok.click(); page.wait_for_timeout(1000)
            except: pass
            return True
    except: pass
    return False


# ─── Popup dismissal ──────────────────────────────────────────────────

def dismiss_all_popups(page: Page):
    """Force-close any lingering dialogs with JS + Escape."""
    try:
        page.evaluate("""() => {
            const dialogs = [...document.querySelectorAll('.el-dialog')]
                .filter(d => d.offsetParent !== null);
            for (const d of dialogs) {
                const closeBtn = d.querySelector('.el-dialog__headerbtn')
                    || d.querySelector('button[aria-label="Close"]')
                    || [...d.querySelectorAll('button')].find(b => b.textContent.trim() === 'Close');
                if (closeBtn) closeBtn.click();
            }
        }""")
        page.wait_for_timeout(300)
    except: pass
    try:
        page.keyboard.press("Escape"); page.wait_for_timeout(300)
        page.keyboard.press("Escape"); page.wait_for_timeout(300)
    except: pass


# ─── Approval flow ────────────────────────────────────────────────────

def wait_approve(page: Page, oi: str, label: str, approve_mode: str) -> str:
    """Wait for user approval. Returns 'approved', 'skipped', or 'timeout'."""
    if approve_mode == "auto":
        click_save(page)
        return "approved"

    _approve_event.clear()
    _skip_event.clear()

    deadline = time.time() + 300
    while time.time() < deadline:
        if _approve_event.is_set():
            click_save(page)
            return "approved"
        if _skip_event.is_set():
            return "skipped"
        time.sleep(1)

    return "timeout"