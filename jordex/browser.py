"""
jordex/browser.py — Jordex browser navigation and page-level helpers
=====================================================================
Handles zoom, search/open shipments, go_back, save, load type filter,
dismiss popups, and approval flow.

All functions take a Playwright Page as first argument.

Usage:
    from jordex.browser import (
        apply_zoom, search_and_open, go_back, normalize_dashboard_filters,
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

# ─── Filter Normalization ─────────────────────────────────────────────



def _wait_loading(page, timeout=12000):
    """Wait for Jordex loading animation to finish."""
    try:
        # Wait for loading mask/spinner to appear then disappear
        page.locator(".el-loading-mask, ._loading-anim").first.wait_for(
            state="hidden", timeout=timeout
        )
    except Exception:
        pass
    page.wait_for_timeout(800)

def _identify_filters(page):
    """
    Scan all .filter-select-container elements and return a dict
    mapping filter name → 0-based index.
 
    Returns e.g.:
      {"status": 0, "load_type": 1, "direction": 2, "order_by": 3, "from": 4, "to": 5}
    """
    return page.evaluate("""() => {
        const containers = [...document.querySelectorAll('.filter-select-container')];
        const map = {};
        containers.forEach((c, i) => {
            const text = (c.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            const hasLabel = c.querySelector('.filter-select-label');
            const labelText = hasLabel ? hasLabel.innerText.trim().toLowerCase() : '';
 
            if (labelText.includes('load type'))       map['load_type'] = i;
            else if (labelText.includes('order'))      map['order_by'] = i;
            else if (labelText.includes('from'))       map['from'] = i;
            else if (labelText.includes('to'))         map['to'] = i;
            else if (labelText.includes('origin'))     map['origin'] = i;
            else if (text.includes('import') || text.includes('export') || labelText.includes('direction'))
                                                       map['direction'] = i;
            else if (text.includes('active') || text.includes('inactive') || labelText.includes('status'))
                                                       map['status'] = i;
        });
        return map;
    }""")
 
 
def _get_filter_value(page, index):
    """Read the current display value of a filter by its index."""
    return page.evaluate(f"""() => {{
        const c = document.querySelectorAll('.filter-select-container')[{index}];
        if (!c) return '';
        // Get all item texts, excluding the label
        const items = [...c.querySelectorAll('.filter-select-container-item')];
        const texts = items
            .filter(el => !el.classList.contains('filter-select-label'))
            .map(el => el.childNodes[0]?.textContent?.trim() || '')
            .filter(t => t && !t.includes('\\u00a0'));
        return texts[0] || '';
    }}""")
 
def _click_filter_arrow(page, index, timeout=3000):
    """Click the dropdown arrow on a filter container by index."""
    containers = page.locator(".filter-select-container")
    container = containers.nth(index)
    arrow = container.locator(".pointer.el-icon-arrow-right")
    arrow.click(timeout=timeout)
    page.wait_for_timeout(600)
 
 
def _click_filter_clear(page, index, timeout=3000):
    """Click the clear button on a filter container by index, if visible."""
    containers = page.locator(".filter-select-container")
    container = containers.nth(index)
    clear_btn = container.locator(".filter-clear.el-icon-circle-close")
    try:
        if clear_btn.is_visible(timeout=1500):
            clear_btn.click(timeout=timeout)
            page.wait_for_timeout(500)
            _wait_loading(page)
            return True
    except Exception:
        pass
    return False
 
 
_last_filter_time = 0

def _select_dropdown_option(page, option_text, timeout=3000):
    """Select an option from the currently open dropdown if not already selected."""
    try:
        loc = page.get_by_role("main").locator("li").filter(has_text=option_text).first
        classes = loc.get_attribute("class") or ""
        if "selected" not in classes:
            loc.click(timeout=timeout)
    except Exception:
        # Fallback: any visible li
        loc = page.locator("li:visible").filter(has_text=option_text).first
        classes = loc.get_attribute("class") or ""
        if "selected" not in classes:
            loc.click(timeout=timeout)
    page.wait_for_timeout(500)
    _wait_loading(page)
 
 
def normalize_dashboard_filters(page, timeout=3000):
    """
    Normalize Jordex dashboard filters to:
      Status=Active, Load type=All, Direction=Import
    Clear: From date, To date, Order by.
    """
    global _last_filter_time
    import time
    if time.time() - _last_filter_time < 300:
        return
        
    try:
        page.wait_for_timeout(2000)
 
        fmap = _identify_filters(page)
        log.info("Filter map: %s", fmap)
 
        # ═══════════════════════════════════════════════════════
        # 1. STATUS → Active
        # ═══════════════════════════════════════════════════════
        if 'status' in fmap:
            try:
                current_status = _get_filter_value(page, fmap['status']).strip().lower()
                if current_status != 'active':
                    _click_filter_clear(page, fmap['status'], timeout)
                    _click_filter_arrow(page, fmap['status'], timeout)
                    _select_dropdown_option(page, "Active", timeout)
                    log.info("Filter: Status set to Active (was '%s')", current_status)
                else:
                    log.info("Filter: Status already Active — skipping")
            except Exception as e:
                log.warning("Filter: Status set failed: %s", e)
 
        # ═══════════════════════════════════════════════════════
        # 2. LOAD TYPE → All
        # ═══════════════════════════════════════════════════════
        if 'load_type' in fmap:
            try:
                current = _get_filter_value(page, fmap['load_type']).strip().lower()
                if current != 'all':
                    _click_filter_arrow(page, fmap['load_type'], timeout)
                    _select_dropdown_option(page, "All", timeout)
                    log.info("Filter: Load type → All (was '%s')", current)
            except Exception as e:
                log.warning("Filter: Load type set failed: %s", e)
 
        # ═══════════════════════════════════════════════════════
        # 3. DIRECTION → Import
        # ═══════════════════════════════════════════════════════
        if 'direction' in fmap:
            try:
                current = _get_filter_value(page, fmap['direction']).strip().lower()
                if current != 'import':
                    _click_filter_arrow(page, fmap['direction'], timeout)
                    _select_dropdown_option(page, "Import", timeout)
                    log.info("Filter: Direction → Import (was '%s')", current)
            except Exception as e:
                log.warning("Filter: Direction set failed: %s", e)
 
        # ═══════════════════════════════════════════════════════
        # 4. CLEAR "Order by" (if present)
        # ═══════════════════════════════════════════════════════
        if 'order_by' in fmap:
            try:
                _click_filter_clear(page, fmap['order_by'])
            except Exception:
                pass
 
        # ═══════════════════════════════════════════════════════
        # 5. CLEAR "From" date (if present)
        # ═══════════════════════════════════════════════════════
        if 'from' in fmap:
            try:
                _click_filter_clear(page, fmap['from'])
            except Exception:
                pass
 
        # ═══════════════════════════════════════════════════════
        # 6. CLEAR "To" date (if present)
        # ═══════════════════════════════════════════════════════
        if 'to' in fmap:
            try:
                _click_filter_clear(page, fmap['to'])
            except Exception:
                pass
 
        page.wait_for_timeout(1000)
        _last_filter_time = time.time()
        log.info("Dashboard filters normalized")
 
    except Exception as e:
        log.warning("normalize_dashboard_filters error: %s", e)
 
 
def set_load_type_all(page):
    """
    Ensure Load type filter is set to 'All'.
    Called standalone from updater.py before searching for shipments.
    """
    try:
        fmap = _identify_filters(page)
        if 'load_type' not in fmap:
            return
 
        current = _get_filter_value(page, fmap['load_type']).strip().lower()
        if current == 'all':
            return
 
        _click_filter_arrow(page, fmap['load_type'])
        _select_dropdown_option(page, "All")
        log.info("Load type set to All")
 
    except Exception as e:
        log.warning("set_load_type_all failed: %s", e)

        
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
                # Filter normalization is now handled at start of loop, not in search_and_open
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