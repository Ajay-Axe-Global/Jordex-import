"""
jordex/tabs/routing.py — Routing: scrape, fill dates/ports/transit, update
===========================================================================
Includes Bug 5 fix: when port field has existing value, picks 2nd dropdown option.
Includes scrape fix: correct positional port reading + transit row scraping.
"""

from playwright.sync_api import Page
import re

from config import cfg, get_logger
from jordex.helpers import is_empty_value
from jordex.browser import click_save, apply_zoom

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  ROUTING FIELD HELPERS
# ══════════════════════════════════════════════════════════════════════

def _fill_routing_date(page: Page, locator, date_value: str) -> bool:
    """Click routing date field → fill via JS → click OK."""
    if is_empty_value(date_value): return False
    try:
        locator.wait_for(state="visible", timeout=5000)
        locator.click(timeout=5000); page.wait_for_timeout(800)

        filled = page.evaluate("""(dateVal) => {
            const inputs = [...document.querySelectorAll('input.el-input__inner')]
                .filter(i => i.placeholder === 'Select date' && i.offsetParent !== null);
            if (!inputs.length) return false;
            const inp = inputs[inputs.length - 1];
            inp.focus(); inp.click();
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, dateVal);
            inp.dispatchEvent(new Event('input', {bubbles:true}));
            inp.dispatchEvent(new Event('change', {bubbles:true}));
            return true;
        }""", date_value)
        if not filled: return False

        page.wait_for_timeout(400)
        page.evaluate("""() => {
            const buttons = [...document.querySelectorAll('button')]
                .filter(b => b.textContent.trim() === 'OK' && b.offsetParent !== null);
            if (buttons.length > 0) buttons[buttons.length - 1].click();
        }""")
        page.wait_for_timeout(600)
        return True
    except Exception as e:
        log.warning("_fill_routing_date failed: %s", str(e)[:120])
    return False


def _fill_routing_port(page: Page, locator, port_value: str) -> bool:
    """
    Click routing port → type → pick autocomplete.
    Bug 5 fix: if field has existing value, SKIP 1st dropdown option (old value)
    and click 2nd option (new search result).
    """
    if is_empty_value(port_value): return False
    try:
        locator.wait_for(state="visible", timeout=5000)

        existing_value = ""
        try: existing_value = (locator.input_value(timeout=2000) or "").strip()
        except: pass
        has_existing = bool(existing_value and existing_value not in ("", "--", "-"))

        log.info("_fill_routing_port: existing='%s', new='%s'", existing_value, port_value)

        locator.click(timeout=5000); page.wait_for_timeout(500)
        try: locator.fill("", timeout=5000)
        except:
            page.keyboard.press("Control+A"); page.keyboard.press("Delete")
        page.wait_for_timeout(300)

        search = port_value.split("(")[0].strip()
        locator.type(search, delay=50, timeout=5000)
        page.wait_for_timeout(2000)

        search_upper = search.upper()
        picked = page.evaluate("""([searchUpper, hasExisting]) => {
            const items = [...document.querySelectorAll(
                '.el-autocomplete-suggestion li, .el-select-dropdown__item'
            )].filter(i => i.offsetParent !== null);
            if (!items.length) return 'no_items';
            if (hasExisting && items.length >= 2) {
                items[1].click();
                return 'picked_2nd_skip_existing';
            }
            const match = items.find(i => i.textContent.trim().toUpperCase().includes(searchUpper));
            if (match) { match.click(); return 'picked_match'; }
            items[0].click();
            return 'picked_first';
        }""", [search_upper, has_existing])

        log.info("_fill_routing_port: result = %s", picked)
        if picked == 'no_items': page.keyboard.press("Enter")
        page.wait_for_timeout(600)
        return True
    except Exception as e:
        log.warning("_fill_routing_port failed: %s", str(e)[:120])
    return False


def _fill_routing_text(page: Page, locator, value: str) -> bool:
    if is_empty_value(value): return False
    try:
        locator.click(); page.wait_for_timeout(300)
        locator.fill(""); locator.fill(value); page.wait_for_timeout(300)
        return True
    except Exception as e:
        log.warning("_fill_routing_text failed: %s", e)
    return False


def _go_back_from_routing(page: Page, oi: str):
    """Navigate back from View Routing page to OI detail."""
    apply_zoom(page)

    back_ok = False
    try:
        back_ok = page.evaluate("""() => {
            const hdr = document.querySelector('.el-page-header__left');
            if (hdr) { hdr.click(); return true; }
            const icon = document.querySelector('.el-icon-back');
            if (icon) {
                const btn = icon.closest('button') || icon.closest('[role="button"]');
                if (btn) { btn.click(); return true; }
                icon.click(); return true;
            }
            const els = [...document.querySelectorAll('button, span, a')];
            const b = els.find(e => (e.innerText||'').trim() === 'Back');
            if (b) { b.click(); return true; }
            return false;
        }""")
        if back_ok: page.wait_for_timeout(3000)
    except: pass

    if not back_ok:
        try: page.go_back(timeout=10000); page.wait_for_timeout(3000)
        except: pass

    for v in range(5):
        on_detail = page.evaluate("""() => {
            const tabs = document.querySelectorAll('.el-tabs__item');
            for (const t of tabs) { if (t.textContent.trim() === 'Parties') return true; }
            return false;
        }""")
        if on_detail: break
        if v < 4:
            page.wait_for_timeout(1500)
            if v == 2:
                try: page.go_back(timeout=5000); page.wait_for_timeout(2000)
                except: pass


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

# def scrape_routing_data(page: Page, oi: str) -> dict:
#     """Read-only scrape of View Routing page. Returns to OI detail when done."""
#     routing_data = {"containers": []}

#     try:
#         page.wait_for_timeout(2000) # Wait for React to settle
#         clicked = page.evaluate("""() => {
#             const el = document.querySelector('.routing-sidebar__routing-label');
#             if (el) { el.click(); return true; }
#             const all = [...document.querySelectorAll('*')];
#             const vr = all.find(e => e.childElementCount === 0 && e.innerText?.trim() === 'View routing');
#             if (vr) { vr.click(); return true; }
#             return false;
#         }""")
#         if not clicked: 
#             log.warning(f"OI {oi}: Could not find 'View routing' button!")
#             return routing_data
#         try: page.wait_for_load_state("networkidle", timeout=30000)
#         except: pass
#         page.wait_for_timeout(3000)
#     except Exception as e:
#         log.warning(f"OI {oi}: Failed to click 'View routing': {e}")
#         return routing_data

#     try:
#         page.evaluate("""() => {
#             let style = document.getElementById('jordex-zoom-style');
#             if (!style) {
#                 style = document.createElement('style');
#                 style.id = 'jordex-zoom-style';
#                 document.head.appendChild(style);
#             }
#             style.innerHTML = 'body { zoom: 1.0 !important; }';
#         }""")
#         page.wait_for_timeout(1000)
#     except: pass

#     try: page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
#     except: pass

#     sidebar_count = page.evaluate("""() => {
#         const c = document.querySelector('.cargo-tab__content');
#         return c ? c.querySelectorAll('.cargo-tab__block').length
#                  : document.querySelectorAll('.cargo-tab__block').length;
#     }""") or 0

#     for idx in range(sidebar_count):
#         try:
#             if idx > 0:
#                 page.evaluate(f"""() => {{
#                     const c = document.querySelector('.cargo-tab__content');
#                     const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                      : document.querySelectorAll('.cargo-tab__block');
#                     if (blocks[{idx}]) blocks[{idx}].click();
#                 }}""")
#                 page.wait_for_timeout(2000)

#             lane_clicked = False
#             try:
#                 lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
#                 if lane_tab.is_visible(timeout=3000):
#                     lane_tab.click()
#                     page.wait_for_timeout(2000)
#                     lane_clicked = True
#             except Exception as e:
#                 log.warning("OI %s block %d: Lane tab click failed: %s", oi, idx + 1, e)

#             if not lane_clicked:
#                 log.warning("OI %s block %d: Lane tab not visible — dates may be empty", oi, idx + 1)

#             # ── Read fixed ID fields (departure/arrival/voyage) ──
#             # ── Read fixed ID fields (departure/arrival/voyage) ──
#             def get_val(sel, retries=6, interval=800):
#                 """
#                 Poll for a non-empty value — Vue populates date inputs async
#                 after the element becomes visible, so we must wait for actual data.
#                 """
#                 for attempt in range(retries):
#                     try:
#                         el = page.locator(sel).first
#                         if el.is_visible(timeout=3000):
#                             val = (el.input_value(timeout=3000) or "").strip()
#                             if val:
#                                 log.debug("get_val(%s) = '%s' (attempt %d)", sel, val, attempt + 1)
#                                 return val
#                     except Exception:
#                         pass
#                     if attempt < retries - 1:
#                         page.wait_for_timeout(interval)
#                 log.debug("get_val(%s) = '' after %d attempts", sel, retries)
#                 return ""

#             # Wait for at least one date input to be non-empty before reading all
#             # This single poll ensures Vue has finished its data hydration cycle
#             for _wait in range(8):
#                 probe = page.evaluate("""() => {
#                     const ids = ['#departure-start', '#departure-end', '#arrival-start', '#arrival-end'];
#                     for (const id of ids) {
#                         const el = document.querySelector(id);
#                         if (el && el.value && el.value.trim()) return el.value.trim();
#                     }
#                     return '';
#                 }""")
#                 if probe:
#                     log.debug("OI %s: date fields ready after %d waits (probe='%s')", oi, _wait, probe)
#                     break
#                 page.wait_for_timeout(600)
#             else:
#                 log.warning("OI %s block %d: date fields still empty after 4.8s — reading anyway", oi, idx + 1)

#             lane = {
#                 "departure_original": get_val("#departure-start"),
#                 "departure_update":   get_val("#departure-end"),
#                 "arrival_original":   get_val("#arrival-start"),
#                 "arrival_update":     get_val("#arrival-end"),
#                 "port_of_loading":    get_val("#portOfLoading"),
#                 "port_of_discharge":  "",
#                 "voyage":             get_val("#voyage"),
#                 "destination_terminal": "",
#             }

#             log.info("OI %s block %d dates: dep_orig='%s' dep_upd='%s' arr_orig='%s' arr_upd='%s' voyage='%s'",
#                      oi, idx + 1,
#                      lane["departure_original"], lane["departure_update"],
#                      lane["arrival_original"],   lane["arrival_update"],
#                      lane["voyage"])

#             # In transshipments, there is often a second voyage field (for the arrival ocean vessel).
#             lane["arrival_voyage"] = page.evaluate("""() => {
#                 const allVoyageInputs = [...document.querySelectorAll('#voyage, input[placeholder*="Voyage"]')]
#                     .filter(i => i.offsetParent !== null);
#                 return allVoyageInputs.length > 1 ? (allVoyageInputs[1].value || '').trim() : '';
#             }""") or ""

#             # ── Scrape Pre-carriage (if section exists) ──
#             pre_carriage = {"date": "", "place": ""}
#             try:
#                 pc_exists = page.evaluate("""() => {
#                     const labels = [...document.querySelectorAll('*')]
#                         .filter(el => el.childElementCount === 0 &&
#                                       (el.innerText || '').trim() === 'Place of receipt');
#                     return labels.length > 0;
#                 }""")
#                 if pc_exists:
#                     # TBD[0]=Cut-off, TBD[1]=Docs closing, TBD[2]=Pre-carriage date
#                     pc_date = page.evaluate("""() => {
#                         const tbds = [...document.querySelectorAll('input[placeholder="TBD"]')]
#                             .filter(i => i.offsetParent !== null);
#                         return tbds.length > 2 ? (tbds[2].value || '').trim() : '';
#                     }""") or ""
#                     # Place of receipt = first visible 'search port' input
#                     pc_place = page.evaluate("""() => {
#                         const ports = [...document.querySelectorAll('input[placeholder*="search port"]')]
#                             .filter(i => i.offsetParent !== null);
#                         return ports.length > 0 ? (ports[0].value || '').trim() : '';
#                     }""") or ""
#                     pre_carriage = {"date": pc_date, "place": pc_place}
#                     log.info("%s block %d: Pre-carriage date='%s' place='%s'",
#                              oi, idx + 1, pc_date, pc_place)
#                 else:
#                     log.info("%s block %d: No pre-carriage section", oi, idx + 1)
#             except Exception as e:
#                 log.warning("%s: Pre-carriage scrape error: %s", oi, e)
#             lane["pre_carriage"] = pre_carriage
#             # ── Count transit rows to determine correct positional index for POD ──
#             # Layout of "Type to search port" inputs on the page:
#             #   index 0      = POL  (but POL also has #portOfLoading ID, used above)
#             #   index 1..N-1 = one per transit harbour row
#             #   index N      = POD  (always the LAST "search port" input)
#             #
#             # NOTE: #portOfLoading is the POL input — it also appears in the
#             # "Type to search port" NodeList, so we count ALL of them and take the last.

#             transit_rows_data = []

#             routing_snapshot = page.evaluate("""() => {
#                 // Collect ALL visible "Type to search port" inputs in DOM order
#                 const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
#                     .filter(i => i.offsetParent !== null);

#                 // Collect transit row blocks: look for TRANSIT-PORT section containers
#                 // Each transit row has its own set of TBD date inputs + one harbour input
#                 const transitBlocks = [];
#                 const allText = document.body.innerText || '';
#                 const hasTransit = allText.includes('TRANSIT-PORT');

#                 if (hasTransit) {
#                     // Find transit row containers by looking for the section label text
#                     const allEls = [...document.querySelectorAll('*')];
#                     const transitLabels = allEls.filter(el =>
#                         el.childElementCount === 0 &&
#                         (el.innerText?.trim() === 'TRANSIT-PORT' ||
#                          el.innerText?.trim().toUpperCase().includes('TRANSIT'))
#                     );

#                     for (const label of transitLabels) {
#                         // Walk up to find the transit row container
#                         let container = label.parentElement;
#                         for (let i = 0; i < 6; i++) {
#                             if (!container) break;
#                             const tbdInputs = [...container.querySelectorAll('input')]
#                                 .filter(i => (i.placeholder || '').includes('TBD') && i.offsetParent !== null);
#                             const harbourInputs = [...container.querySelectorAll('input')]
#                                 .filter(i => (i.placeholder || '').includes('search port') && i.offsetParent !== null);
#                             if (tbdInputs.length >= 2 && harbourInputs.length >= 1) {
#                                 transitBlocks.push({
#                                     eta:     (tbdInputs[0].value || '').trim(),
#                                     harbour: (harbourInputs[0].value || '').trim(),
#                                     etd:     (tbdInputs[1].value || '').trim(),
#                                 });
#                                 break;
#                             }
#                             container = container.parentElement;
#                         }
#                     }
#                 }

#                 // POD = value of the LAST "search port" input
#                 // POL = value of the FIRST "search port" input (or #portOfLoading)
#                 const pod = portInputs.length > 0
#                     ? (portInputs[portInputs.length - 1].value || '').trim()
#                     : '';
#                 const pol = portInputs.length > 0
#                     ? (portInputs[0].value || '').trim()
#                     : '';

#                 return {
#                     pol: pol,
#                     pod: pod,
#                     transit_count: transitBlocks.length,
#                     transit_rows: transitBlocks,
#                     total_port_inputs: portInputs.length,
#                 };
#             }""") or {}

#             log.info("%s: Routing block %d — port_inputs=%s pol='%s' pod='%s' transit=%s",
#                      oi, idx + 1,
#                      routing_snapshot.get("total_port_inputs"),
#                      routing_snapshot.get("pol"),
#                      routing_snapshot.get("pod"),
#                      routing_snapshot.get("transit_rows"))

#             # Override port_of_loading from snapshot if ID read was empty
#             if not lane["port_of_loading"] and routing_snapshot.get("pol"):
#                 lane["port_of_loading"] = routing_snapshot["pol"]

#             # Always set POD from snapshot (last port input = POD, never transit)
#             lane["port_of_discharge"] = routing_snapshot.get("pod", "")

#             # Scrape Destination Terminal from Destination block
#             # ── Scrape Destination Terminal ──
#            # ── Scrape Destination Terminal ──
#             destination_terminal = ""
#             try:
#                 page.locator("#tab-destination").click()
#                 page.wait_for_timeout(800)

#                 # Poll for .full-address-name to have text (renders async)
#                 for _dt in range(8):
#                     try:
#                         el = page.locator(".full-address-name").first
#                         if el.is_visible(timeout=1500):
#                             txt = el.inner_text(timeout=1500).strip()
#                             if txt:
#                                 destination_terminal = txt
#                                 break
#                     except Exception:
#                         pass
#                     page.wait_for_timeout(500)

#                 if destination_terminal:
#                     log.info("%s block %d: Destination terminal = '%s'", oi, idx + 1, destination_terminal[:60])
#                 else:
#                     log.warning("%s block %d: Destination terminal still empty after polling", oi, idx + 1)

#                 try:
#                     lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
#                     if lane_tab.is_visible(timeout=2000):
#                         lane_tab.click()
#                         page.wait_for_timeout(600)
#                 except Exception:
#                     pass
#             except Exception as e:
#                 log.warning("%s: Destination terminal scrape error: %s", oi, e)
#             lane["destination_terminal"] = destination_terminal

#             # Attach transit rows to lane
#             transit_rows = routing_snapshot.get("transit_rows", [])
#             if transit_rows:
#                 lane["transshipments"] = transit_rows

#             # Parse sidebar block text for container number / type
#             block_text = page.evaluate(f"""() => {{
#                 const c = document.querySelector('.cargo-tab__content');
#                 const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                  : document.querySelectorAll('.cargo-tab__block');
#                 return blocks[{idx}] ? blocks[{idx}].innerText.trim() : '';
#             }}""") or ""

#             parsed_cno = ""
#             parsed_ctype = ""
#             for line in block_text.split("\n"):
#                 line = line.strip()
#                 if not line: continue
#                 if re.match(r'^[A-Z]{4}\d{7}$', line): parsed_cno = line
#                 elif ("'" in line or "high" in line.lower() or "general" in line.lower()):
#                     if not parsed_ctype: parsed_ctype = line

#             routing_data["containers"].append({
#                 "container_index": idx,
#                 "sidebar_text":    block_text,
#                 "container_no":    parsed_cno,
#                 "container_type":  parsed_ctype,
#                 "lane":            lane,
#             })

#         except Exception as e:
#             log.warning("%s: Routing block %d error: %s", oi, idx + 1, e)

#     # Restore zoom and go back
#     apply_zoom(page)
#     _go_back_from_routing(page, oi)

#     return routing_data
def scrape_routing_data(page: Page, oi: str) -> dict:
    """Read-only scrape of View Routing page. Returns to OI detail when done.
 
    FIX vs old code:
      - Reads dates via JS document.querySelector (not Playwright .is_visible)
      - Polls for Vue async hydration with clear logging
      - Transit rows scraped via DOM index offset from port input
      - Lane tab failure is logged, not silently swallowed
    """
    routing_data = {"containers": []}
 
    # ── Navigate to View Routing ──
    try:
        page.wait_for_timeout(2000)
        clicked = page.evaluate("""() => {
            const el = document.querySelector('.routing-sidebar__routing-label');
            if (el) { el.click(); return true; }
            const all = [...document.querySelectorAll('*')];
            const vr = all.find(e => e.childElementCount === 0 && e.innerText?.trim() === 'View routing');
            if (vr) { vr.click(); return true; }
            return false;
        }""")
        if not clicked:
            log.warning(f"OI {oi}: Could not find 'View routing' button!")
            return routing_data
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except:
            pass
        page.wait_for_timeout(3000)
    except Exception as e:
        log.warning(f"OI {oi}: Failed to click 'View routing': {e}")
        return routing_data
 
    # ── Set zoom to 1.0 for routing page ──
    try:
        page.evaluate("""() => {
            let style = document.getElementById('jordex-zoom-style');
            if (!style) {
                style = document.createElement('style');
                style.id = 'jordex-zoom-style';
                document.head.appendChild(style);
            }
            style.innerHTML = 'body { zoom: 1.0 !important; }';
        }""")
        page.wait_for_timeout(1000)
    except:
        pass
 
    # ── Wait for sidebar ──
    try:
        page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
    except:
        pass
 
    sidebar_count = page.evaluate("""() => {
        const c = document.querySelector('.cargo-tab__content');
        return c ? c.querySelectorAll('.cargo-tab__block').length
                 : document.querySelectorAll('.cargo-tab__block').length;
    }""") or 0
 
    log.info("OI %s: Routing sidebar has %d container block(s)", oi, sidebar_count)
 
    # ══════════════════════════════════════════════════════════════
    #  LOOP: one iteration per container sidebar block
    # ══════════════════════════════════════════════════════════════
    for idx in range(sidebar_count):
        try:
            # ── Click sidebar block (2nd+ containers) ──
            if idx > 0:
                page.evaluate(f"""() => {{
                    const c = document.querySelector('.cargo-tab__content');
                    const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                     : document.querySelectorAll('.cargo-tab__block');
                    if (blocks[{idx}]) blocks[{idx}].click();
                }}""")
                page.wait_for_timeout(2000)
 
            # ── FIX 1: Click Lane tab with LOGGING (not silent pass) ──
            lane_clicked = False
            try:
                lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                if lane_tab.is_visible(timeout=3000):
                    lane_tab.click()
                    page.wait_for_timeout(2000)
                    lane_clicked = True
                    log.info("OI %s block %d: Lane tab clicked OK", oi, idx + 1)
                else:
                    log.warning("OI %s block %d: Lane tab NOT visible", oi, idx + 1)
            except Exception as e:
                log.warning("OI %s block %d: Lane tab click failed: %s", oi, idx + 1, e)
 
            if not lane_clicked:
                log.warning("OI %s block %d: Lane tab not active — dates may be empty", oi, idx + 1)
 
            # ══════════════════════════════════════════════════════
            #  FIX 2: Read ALL lane fields via SINGLE JS eval
            #  Bypasses Playwright .is_visible() which can fail
            #  when zoom/CSS causes false "not visible" results.
            #  Uses document.querySelector().value directly.
            # ══════════════════════════════════════════════════════
            lane_data = page.evaluate("""() => {
                function rv(sel) {
                    const el = document.querySelector(sel);
                    return el ? (el.value || '').trim() : '';
                }
                return {
                    departure_original: rv('#departure-start'),
                    departure_update:   rv('#departure-end'),
                    arrival_original:   rv('#arrival-start'),
                    arrival_update:     rv('#arrival-end'),
                    port_of_loading:    rv('#portOfLoading'),
                    voyage:             rv('#voyage'),
                };
            }""") or {}
 
            # ── Poll for Vue async hydration if dates are empty ──
            has_any_date = any(lane_data.get(k) for k in [
                'departure_original', 'departure_update',
                'arrival_original', 'arrival_update',
            ])
 
            if not has_any_date:
                log.info("OI %s block %d: All dates empty — polling for Vue hydration...",
                         oi, idx + 1)
                for _wait in range(12):
                    page.wait_for_timeout(600)
                    lane_data = page.evaluate("""() => {
                        function rv(sel) {
                            const el = document.querySelector(sel);
                            return el ? (el.value || '').trim() : '';
                        }
                        return {
                            departure_original: rv('#departure-start'),
                            departure_update:   rv('#departure-end'),
                            arrival_original:   rv('#arrival-start'),
                            arrival_update:     rv('#arrival-end'),
                            port_of_loading:    rv('#portOfLoading'),
                            voyage:             rv('#voyage'),
                        };
                    }""") or {}
                    has_any_date = any(lane_data.get(k) for k in [
                        'departure_original', 'departure_update',
                        'arrival_original', 'arrival_update',
                    ])
                    if has_any_date:
                        log.info("OI %s block %d: Dates populated after %d polls",
                                 oi, idx + 1, _wait + 1)
                        break
                else:
                    log.warning("OI %s block %d: Dates STILL empty after %.1fs polling",
                                oi, idx + 1, 12 * 0.6)
 
            # ── Build lane dict ──
            lane = {
                "departure_original": lane_data.get("departure_original", ""),
                "departure_update":   lane_data.get("departure_update", ""),
                "arrival_original":   lane_data.get("arrival_original", ""),
                "arrival_update":     lane_data.get("arrival_update", ""),
                "port_of_loading":    lane_data.get("port_of_loading", ""),
                "port_of_discharge":  "",
                "voyage":             lane_data.get("voyage", ""),
                "destination_terminal": "",
            }
 
            log.info(
                "OI %s block %d: dep_orig='%s' dep_upd='%s' arr_orig='%s' "
                "arr_upd='%s' pol='%s' voy='%s'",
                oi, idx + 1,
                lane["departure_original"], lane["departure_update"],
                lane["arrival_original"],   lane["arrival_update"],
                lane["port_of_loading"],    lane["voyage"],
            )
 
            # ── Arrival voyage (2nd voyage input if transshipment exists) ──
            lane["arrival_voyage"] = page.evaluate("""() => {
                const allVoyage = [...document.querySelectorAll(
                    '#voyage, input[placeholder*="Voyage"]'
                )].filter(i => i.offsetParent !== null);
                return allVoyage.length > 1 ? (allVoyage[1].value || '').trim() : '';
            }""") or ""
 
            # ══════════════════════════════════════════════════════
            #  Pre-carriage (unchanged from current code)
            # ══════════════════════════════════════════════════════
            pre_carriage = {"date": "", "place": ""}
            try:
                pc_exists = page.evaluate("""() => {
                    const labels = [...document.querySelectorAll('*')]
                        .filter(el => el.childElementCount === 0 &&
                                      (el.innerText || '').trim() === 'Place of receipt');
                    return labels.length > 0;
                }""")
                if pc_exists:
                    pc_date = page.evaluate("""() => {
                        const tbds = [...document.querySelectorAll('input[placeholder="TBD"]')]
                            .filter(i => i.offsetParent !== null);
                        return tbds.length > 2 ? (tbds[2].value || '').trim() : '';
                    }""") or ""
                    pc_place = page.evaluate("""() => {
                        const ports = [...document.querySelectorAll('input[placeholder*="search port"]')]
                            .filter(i => i.offsetParent !== null);
                        return ports.length > 0 ? (ports[0].value || '').trim() : '';
                    }""") or ""
                    pre_carriage = {"date": pc_date, "place": pc_place}
                    log.info("%s block %d: Pre-carriage date='%s' place='%s'",
                             oi, idx + 1, pc_date, pc_place)
                else:
                    log.info("%s block %d: No pre-carriage section", oi, idx + 1)
            except Exception as e:
                log.warning("%s: Pre-carriage scrape error: %s", oi, e)
            lane["pre_carriage"] = pre_carriage
 
            # ══════════════════════════════════════════════════════
            #  FIX 3: Transit scrape via DOM index offset
            #
            #  Layout of visible "search port" inputs:
            #    index 0      = POL (or pre-carriage place of receipt)
            #    index 1..N-1 = transit harbour(s)
            #    index N      = POD (always last)
            #
            #  Transit row input layout (from console_transit_simple.js):
            #    [ETA date] [Harbour port] [ETD date] [Voyage text]
            #
            #  Strategy: find each transit port input, then use
            #  allInputs index to offset -1 for ETA, +1 for ETD.
            # ══════════════════════════════════════════════════════
            # ══════════════════════════════════════════════════════
            #  FIX: Detect sections to get correct POL/POD indices
            #
            #  "search port" input order in DOM:
            #    [pre-carriage place]  ← only if pre-carriage section exists
            #    POL                   ← always (also has #portOfLoading ID)
            #    transit harbour(s)    ← 0 or more
            #    POD                   ← always
            #    [on-carriage place]   ← only if on-carriage section exists
            #
            #  Without sections: POL=0, POD=last
            #  With on-carriage: POL=0, POD=last-1, on-carriage=last
            #  With pre-carriage: POL=1, POD=last, pre-carriage=0
            #  With both: POL=1, POD=last-1
            # ══════════════════════════════════════════════════════
            transit_and_ports = page.evaluate("""() => {
                const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                    .filter(i => i.offsetParent !== null);
                const allInputs = [...document.querySelectorAll('input.el-input__inner')]
                    .filter(i => i.offsetParent !== null);

                // Detect sections by their label text
                const bodyText = document.body.innerText || '';
                const hasOnCarriage = bodyText.includes('CARRIER ON-CARRIAGE');
                const hasPreCarriage = bodyText.includes('Place of receipt');

                // Determine POL and POD indices in the portInputs array
                const polIdx = hasPreCarriage ? 1 : 0;
                const podIdx = hasOnCarriage
                    ? portInputs.length - 2
                    : portInputs.length - 1;

                // Safety: if indices are invalid, fall back
                if (podIdx < polIdx || podIdx < 0 || polIdx >= portInputs.length) {
                    return {
                        pol: portInputs.length > 0 ? (portInputs[0].value || '').trim() : '',
                        pod: portInputs.length > 0 ? (portInputs[portInputs.length - 1].value || '').trim() : '',
                        transit_rows: [],
                        on_carriage: null,
                        pre_carriage_place: '',
                        has_on_carriage: hasOnCarriage,
                        has_pre_carriage: hasPreCarriage,
                        total_port_inputs: portInputs.length,
                        pol_idx: 0,
                        pod_idx: portInputs.length - 1,
                    };
                }

                const pol = (portInputs[polIdx].value || '').trim();
                const pod = (portInputs[podIdx].value || '').trim();

                // Transit ports = everything between POL index and POD index
                const transits = [];
                for (let p = polIdx + 1; p < podIdx; p++) {
                    const portEl = portInputs[p];
                    const portGlobalIdx = allInputs.indexOf(portEl);
                    if (portGlobalIdx < 0) continue;

                    const harbour = (portEl.value || '').trim();
                    const eta = (portGlobalIdx > 0 && allInputs[portGlobalIdx - 1])
                        ? (allInputs[portGlobalIdx - 1].value || '').trim() : '';
                    const etd = (portGlobalIdx + 1 < allInputs.length && allInputs[portGlobalIdx + 1])
                        ? (allInputs[portGlobalIdx + 1].value || '').trim() : '';
                    const voyage = (portGlobalIdx + 2 < allInputs.length && allInputs[portGlobalIdx + 2])
                        ? (allInputs[portGlobalIdx + 2].value || '').trim() : '';

                    transits.push({ harbour, eta, etd, voyage });
                }

                // On-carriage data (last port input + its date)
                let onCarriage = null;
                if (hasOnCarriage && portInputs.length > podIdx + 1) {
                    const ocPortEl = portInputs[portInputs.length - 1];
                    const ocPlace = (ocPortEl.value || '').trim();
                    // On-carriage arrival date = the input just BEFORE the on-carriage port
                    const ocPortGlobalIdx = allInputs.indexOf(ocPortEl);
                    const ocDate = (ocPortGlobalIdx > 0 && allInputs[ocPortGlobalIdx - 1])
                        ? (allInputs[ocPortGlobalIdx - 1].value || '').trim() : '';
                    onCarriage = { place: ocPlace, date: ocDate };
                }

                // Pre-carriage place (first port input if section exists)
                let preCarriagePlace = '';
                if (hasPreCarriage && polIdx > 0) {
                    preCarriagePlace = (portInputs[0].value || '').trim();
                }

                return {
                    pol: pol,
                    pod: pod,
                    transit_rows: transits,
                    on_carriage: onCarriage,
                    pre_carriage_place: preCarriagePlace,
                    has_on_carriage: hasOnCarriage,
                    has_pre_carriage: hasPreCarriage,
                    total_port_inputs: portInputs.length,
                    pol_idx: polIdx,
                    pod_idx: podIdx,
                };
            }""") or {}

            log.info(
                "%s block %d: ports=%d pol_idx=%d pod_idx=%d pol='%s' pod='%s' "
                "on_carriage=%s pre_carriage=%s transits=%d",
                oi, idx + 1,
                transit_and_ports.get("total_port_inputs"),
                transit_and_ports.get("pol_idx"),
                transit_and_ports.get("pod_idx"),
                transit_and_ports.get("pol"),
                transit_and_ports.get("pod"),
                transit_and_ports.get("on_carriage"),
                transit_and_ports.get("pre_carriage_place"),
                len(transit_and_ports.get("transit_rows", [])),
            )

            # Apply scraped values
            if not lane["port_of_loading"] and transit_and_ports.get("pol"):
                lane["port_of_loading"] = transit_and_ports["pol"]
            lane["port_of_discharge"] = transit_and_ports.get("pod", "")

            transit_rows = transit_and_ports.get("transit_rows", [])
            if transit_rows:
                lane["transshipments"] = transit_rows

            # On-carriage data → store in lane
            oc = transit_and_ports.get("on_carriage")
            if oc and oc.get("place"):
                lane["on_carriage"] = oc
                log.info("%s block %d: On-carriage place='%s' date='%s'",
                         oi, idx + 1, oc["place"], oc.get("date", ""))
 
            # ══════════════════════════════════════════════════════
            #  Destination Terminal (clicks Destination tab, then back)
            # ══════════════════════════════════════════════════════
            destination_terminal = ""
            try:
                dest_tab = page.locator("#tab-destination")
                if dest_tab.is_visible(timeout=2000):
                    dest_tab.click()
                    page.wait_for_timeout(800)
 
                    # Poll for .full-address-name text (renders async)
                    for _dt in range(8):
                        try:
                            el = page.locator(".full-address-name").first
                            if el.is_visible(timeout=1500):
                                txt = el.inner_text(timeout=1500).strip()
                                if txt:
                                    destination_terminal = txt
                                    break
                        except Exception:
                            pass
                        page.wait_for_timeout(500)
 
                    if destination_terminal:
                        log.info("%s block %d: Destination terminal = '%s'",
                                 oi, idx + 1, destination_terminal[:60])
                    else:
                        log.warning("%s block %d: Destination terminal empty after polling",
                                    oi, idx + 1)
 
                    # Return to Lane tab
                    try:
                        lane_tab = page.locator(
                            "#tab-lane-1, .el-tabs__item:has-text('Lane')"
                        ).first
                        if lane_tab.is_visible(timeout=2000):
                            lane_tab.click()
                            page.wait_for_timeout(600)
                    except Exception:
                        pass
            except Exception as e:
                log.warning("%s: Destination terminal scrape error: %s", oi, e)
 
            lane["destination_terminal"] = destination_terminal
 
            # ══════════════════════════════════════════════════════
            #  Parse sidebar block text for container_no / type
            # ══════════════════════════════════════════════════════
            block_text = page.evaluate(f"""() => {{
                const c = document.querySelector('.cargo-tab__content');
                const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                 : document.querySelectorAll('.cargo-tab__block');
                return blocks[{idx}] ? blocks[{idx}].innerText.trim() : '';
            }}""") or ""
 
            parsed_cno = ""
            parsed_ctype = ""
            for line in block_text.split("\n"):
                line = line.strip()
                if not line:
                    continue
                if re.match(r'^[A-Z]{4}\d{7}$', line):
                    parsed_cno = line
                elif ("'" in line or "high" in line.lower() or
                      "general" in line.lower() or "reefer" in line.lower()):
                    if not parsed_ctype:
                        parsed_ctype = line
 
            routing_data["containers"].append({
                "container_index": idx,
                "sidebar_text":    block_text,
                "container_no":    parsed_cno,
                "container_type":  parsed_ctype,
                "lane":            lane,
            })
 
        except Exception as e:
            log.warning("%s: Routing block %d error: %s", oi, idx + 1, e)
 
    # ── Restore zoom and go back ──
    apply_zoom(page)
    _go_back_from_routing(page, oi)
    return routing_data

# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def update_routing(page: Page, folder_name: str, routing_containers: dict) -> dict:
    """
    Fill routing fields. routing_containers = {"CNTR_NO": {"Departure": "...", ...}}
    Returns {"updated": bool, "fields": set}.
    """
    updated = False
    fields = set()
 
    log.info("%s: Updating Routing — %d container(s)", folder_name, len(routing_containers))
 
    # ── Open View Routing page ──
    routing_opened = False
    try:
        clicked = page.evaluate("""() => {
            const el = document.querySelector('.routing-sidebar__routing-label');
            if (el) { el.click(); return true; }
            const all = [...document.querySelectorAll('*')];
            const vr = all.find(e => e.childElementCount === 0 && e.innerText?.trim() === 'View routing');
            if (vr) { vr.click(); return true; }
            return false;
        }""")
        if clicked:
            page.wait_for_load_state("load", timeout=30000)
            page.wait_for_timeout(3000)
            try:
                page.evaluate("""() => {
                    let style = document.getElementById('jordex-zoom-style');
                    if (!style) {
                        style = document.createElement('style');
                        style.id = 'jordex-zoom-style';
                        document.head.appendChild(style);
                    }
                    style.innerHTML = 'body { zoom: 1.0 !important; }';
                }""")
                page.wait_for_timeout(1000)
            except:
                pass
            routing_opened = True
    except:
        pass
 
    if not routing_opened:
        log.warning("%s: Could not open View Routing", folder_name)
        return {"updated": False, "fields": set()}
 
    try:
        page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
    except:
        pass
 
    sidebar_count = page.evaluate("""() => {
        const c = document.querySelector('.cargo-tab__content');
        return c ? c.querySelectorAll('.cargo-tab__block').length
                 : document.querySelectorAll('.cargo-tab__block').length;
    }""") or 0
 
    # ── Pop __transit_ports if present (legacy format) ──
    transit_ports = routing_containers.pop("__transit_ports", [])
 
    # ══════════════════════════════════════════════════════════════
    #  LOOP: process each container
    # ══════════════════════════════════════════════════════════════
    for ri, (r_cno, r_updates) in enumerate(routing_containers.items()):
        log.info("  Routing [%s] — %s", r_cno, list(r_updates.keys()))
 
        # ── Select correct sidebar block ──
        if sidebar_count > 1:
            matched = False
            for sidx in range(sidebar_count):
                block_text = page.evaluate(f"""() => {{
                    const c = document.querySelector('.cargo-tab__content');
                    const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                     : document.querySelectorAll('.cargo-tab__block');
                    return blocks[{sidx}] ? blocks[{sidx}].innerText.trim() : '';
                }}""") or ""
                if r_cno and r_cno in block_text:
                    page.evaluate(f"""() => {{
                        const c = document.querySelector('.cargo-tab__content');
                        const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                         : document.querySelectorAll('.cargo-tab__block');
                        if (blocks[{sidx}]) blocks[{sidx}].click();
                    }}""")
                    page.wait_for_timeout(2000)
                    matched = True
                    break
            if not matched and ri < sidebar_count:
                page.evaluate(f"""() => {{
                    const c = document.querySelector('.cargo-tab__content');
                    const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                     : document.querySelectorAll('.cargo-tab__block');
                    if (blocks[{ri}]) blocks[{ri}].click();
                }}""")
                page.wait_for_timeout(2000)
 
        # ── Ensure Lane tab is active ──
        try:
            lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
            if lane_tab.is_visible(timeout=3000):
                lane_tab.click()
                page.wait_for_timeout(1500)
        except:
            pass
 
        # ═══════════════════════════════════════════════════════
        # 1. ORIGIN — Departure, POL, Voyage
        # ═══════════════════════════════════════════════════════
        dep = r_updates.get("Departure", "")
        if dep and not is_empty_value(dep):
            if _fill_routing_date(page, page.get_by_label("Lane").locator("#departure-end"), dep):
                updated = True
                fields.add("Departure")
 
        pol = r_updates.get("Port_of_Loading", "")
        if pol and not is_empty_value(pol):
            if _fill_routing_port(page, page.get_by_label("Lane").locator("#portOfLoading"), pol):
                updated = True
                fields.add("Port_of_Loading")
 
        voy = r_updates.get("Voyage", "")
        if voy and not is_empty_value(voy):
            if _fill_routing_text(page, page.get_by_label("Lane").locator("#voyage").first, voy):
                updated = True
                fields.add("Voyage")
 
        # Arrival voyage (2nd/last #voyage input in transshipment DOM)
        arrival_voy = r_updates.get("Arrival_Voyage", "")
        if arrival_voy and not is_empty_value(arrival_voy):
            fill_ok = page.evaluate(f"""(voy_val) => {{
                const allVoyage = [...document.querySelectorAll(
                    '#voyage, input[placeholder*="Voyage"]'
                )].filter(i => i.offsetParent !== null);
                if (allVoyage.length > 1) {{
                    const inp = allVoyage[allVoyage.length - 1];
                    inp.focus();
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(inp, voy_val);
                    inp.dispatchEvent(new Event('input', {{bubbles: true}}));
                    inp.dispatchEvent(new Event('change', {{bubbles: true}}));
                    return true;
                }}
                return false;
            }}""", arrival_voy)
            if fill_ok:
                updated = True
                fields.add("Arrival_Voyage")
                page.wait_for_timeout(300)
 
        # ═══════════════════════════════════════════════════════
        # 1b. PRE-CARRIAGE (unchanged from current code)
        # ═══════════════════════════════════════════════════════
        pre_place = r_updates.get("Pre_Carriage_Place", "")
        pre_date  = r_updates.get("Pre_Carriage_Date", "")
        if isinstance(pre_place, dict):
            pre_place = pre_place.get("document_value", "")
        if isinstance(pre_date, dict):
            pre_date = pre_date.get("document_value", "")
 
        if (pre_place and not is_empty_value(pre_place)) or (pre_date and not is_empty_value(pre_date)):
            log.info("  [PRE-CARRIAGE] place='%s' date='%s'", pre_place, pre_date)
 
            pre_exists = page.evaluate("""() => {
                const labels = [...document.querySelectorAll('*')]
                    .filter(el => el.childElementCount === 0 &&
                                  (el.innerText || '').trim() === 'Place of receipt');
                return labels.length > 0;
            }""")
 
            if not pre_exists:
                add_pc_ok = page.evaluate("""() => {
                    const btn = [...document.querySelectorAll('button')]
                        .find(b => b.textContent.trim().toLowerCase().includes('pre-carriage') ||
                                   b.textContent.trim().toLowerCase().includes('pre carriage'));
                    if (btn) { btn.scrollIntoView({block:'center'}); btn.click(); return true; }
                    return null;
                }""")
                if add_pc_ok:
                    for _pc in range(10):
                        page.wait_for_timeout(400)
                        appeared = page.evaluate("""() => {
                            return [...document.querySelectorAll('*')]
                                .filter(el => el.childElementCount === 0 &&
                                              (el.innerText || '').trim() === 'Place of receipt')
                                .length > 0;
                        }""")
                        if appeared:
                            break
 
            if pre_date and not is_empty_value(pre_date):
                try:
                    tbd_loc = page.get_by_role("textbox", name="TBD").nth(2)
                    if _fill_routing_date(page, tbd_loc, pre_date):
                        updated = True
                        fields.add("Pre_Carriage_Date")
                except Exception as e:
                    log.warning("  [PRE-CARRIAGE] Date fill error: %s", e)
 
            if pre_place and not is_empty_value(pre_place):
                try:
                    port_loc = page.get_by_role("textbox", name="Type to search port").first
                    if _fill_routing_port(page, port_loc, pre_place):
                        updated = True
                        fields.add("Pre_Carriage_Place")
                except Exception as e:
                    log.warning("  [PRE-CARRIAGE] Place fill error: %s", e)
 
        # ═══════════════════════════════════════════════════════
        # 2. TRANSIT — FIX 4/5/6
    
        # ═══════════════════════════════════════════════════════
        ts_groups = {}
        for key, val in r_updates.items():
            if is_empty_value(val):
                continue
            ku = key.upper()
            if "TRANSSHIPMENT_PORT" in ku:
                suffix = key[len("Transshipment_Port"):].strip()
                ts_groups.setdefault(suffix, {})["port"] = val
            elif "TRANSSHIPMENT_ETA" in ku:
                suffix = key[len("Transshipment_ETA"):].strip()
                ts_groups.setdefault(suffix, {})["eta"] = val
            elif "TRANSSHIPMENT_ETD" in ku:
                suffix = key[len("Transshipment_ETD"):].strip()
                ts_groups.setdefault(suffix, {})["etd"] = val
            # ── NEW: capture transshipment voyage keys ──
            elif "TRANSSHIPMENT_VOYAGE_IN" in ku:
                suffix = key[len("Transshipment_Voyage_In"):].strip()
                ts_groups.setdefault(suffix, {})["voyage_in"] = val
            elif "TRANSSHIPMENT_VOYAGE_OUT" in ku:
                suffix = key[len("Transshipment_Voyage_Out"):].strip()
                ts_groups.setdefault(suffix, {})["voyage_out"] = val
            elif "TRANSSHIPMENT_VOYAGE" in ku:
                suffix = key[len("Transshipment_Voyage"):].strip()
                ts_groups.setdefault(suffix, {}).setdefault("voyage_out", val)
 
        if ts_groups:
            log.info("  [TRANSIT] %d transshipment group(s): %s",
                     len(ts_groups), list(ts_groups.keys()))
 
            for suffix, ts in ts_groups.items():
                ts_port = ts.get("port", "")
                ts_eta  = ts.get("eta", "")
                ts_etd  = ts.get("etd", "") 
                ts_voyage_out = ts.get("voyage_out", "")
                log.info("  [TRANSIT] group='%s' port='%s' eta='%s' etd='%s' voyage='%s'",
                        suffix, ts_port, ts_eta, ts_etd, ts_voyage_out)
 
                # ── FIX 4: Check if transit row already exists ──
                existing_transit_count = page.evaluate("""() => {
                    const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                        .filter(i => i.offsetParent !== null);
                    // Transit = all port inputs EXCEPT first (POL) and last (POD)
                    // If total <= 2, there are no transit rows
                    return Math.max(0, portInputs.length - 2);
                }""") or 0
 
                log.info("  [TRANSIT] Existing transit port input(s): %d", existing_transit_count)
 
                need_add = existing_transit_count == 0
 
                if need_add:
                    # ── Click 'Add Transit Port' button ──
                    count_before = page.evaluate("""() =>
                        [...document.querySelectorAll('input[placeholder*="search port"]')]
                            .filter(i => i.offsetParent !== null).length
                    """) or 0
 
                    add_ok = page.evaluate("""() => {
                        const btn = [...document.querySelectorAll('button')]
                            .find(b => b.textContent.trim().toLowerCase().includes('transit port'));
                        if (btn) {
                            btn.scrollIntoView({ block: 'center' });
                            btn.click();
                            return true;
                        }
                        return false;
                    }""")
 
                    if not add_ok:
                        log.warning("  [TRANSIT] Add Transit Port button NOT FOUND")
                        continue
 
                    log.info("  [TRANSIT] Clicked Add Transit Port")
 
                    # Poll until new port input appears
                    new_appeared = False
                    for attempt in range(10):
                        page.wait_for_timeout(500)
                        count_after = page.evaluate("""() =>
                            [...document.querySelectorAll('input[placeholder*="search port"]')]
                                .filter(i => i.offsetParent !== null).length
                        """) or 0
                        if count_after > count_before:
                            new_appeared = True
                            log.info("  [TRANSIT] New transit block appeared after %d polls", attempt + 1)
                            break
 
                    if not new_appeared:
                        log.warning("  [TRANSIT] Transit block did NOT appear after 5s")
                        continue
 
                # ── FIX 5+6: Locate transit div and fill with proper methods ──
                # Use the proven regex pattern from import_process.py
                transit_div = (
                    page.get_by_label("Lane")
                        .locator("div")
                        .filter(has_text=re.compile(r"^ArrivalHarbour.*DepartureVoyage$"))
                )
 
                transit_div_count = transit_div.count()
                log.info("  [TRANSIT] Transit div candidates: %d", transit_div_count)
 
                if transit_div_count == 0:
                    log.warning("  [TRANSIT] Transit div NOT FOUND via regex — "
                                "trying TRANSIT-PORT text check")
                    # Fallback: verify TRANSIT-PORT is on page
                    has_tp = page.evaluate(
                        "() => document.body.innerText.includes('TRANSIT-PORT')"
                    )
                    if not has_tp:
                        log.warning("  [TRANSIT] No TRANSIT-PORT text on page — skipping")
                        continue
 
                    # Fallback: use DOM index offset approach
                    # Find the transit port input (between POL and POD)
                    log.info("  [TRANSIT] Using DOM index fallback for fill")
                    fill_ok = page.evaluate("""([ts_port, ts_eta, ts_etd]) => {
                        const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                            .filter(i => i.offsetParent !== null);
                        const allInputs = [...document.querySelectorAll('input.el-input__inner')]
                            .filter(i => i.offsetParent !== null);
 
                        // Transit port = 2nd-to-last port input (last = POD)
                        if (portInputs.length < 3) return { ok: false, reason: 'not_enough_ports' };
                        const transitPortEl = portInputs[portInputs.length - 2];
                        const portIdx = allInputs.indexOf(transitPortEl);
                        if (portIdx < 0) return { ok: false, reason: 'port_not_in_allInputs' };
 
                        return {
                        ok: true,
                        port_idx: portIdx,
                        eta_idx: portIdx - 1,
                        etd_idx: portIdx + 1,   
                        voyage_idx: portIdx + 2,
                    };
                    }""", [ts_port, ts_eta, ts_etd]) or {}
 
                    if not fill_ok.get("ok"):
                        log.warning("  [TRANSIT] DOM index fallback failed: %s", fill_ok)
                        continue
 
                    # Use _fill_routing_date with nth-based locators
                    port_idx_info = fill_ok
                    all_inputs_loc = page.locator('input.el-input__inner').filter(visible=True)
 
                    if ts_eta and not is_empty_value(ts_eta):
                        eta_loc = all_inputs_loc.nth(port_idx_info["eta_idx"])
                        if _fill_routing_date(page, eta_loc, ts_eta):
                            updated = True
                            fields.add("Transshipment_ETA")
 
                    if ts_port and not is_empty_value(ts_port):
                        transit_port_loc = all_inputs_loc.nth(port_idx_info["port_idx"])
                        if _fill_routing_port(page, transit_port_loc, ts_port):
                            updated = True
                            fields.add("Transshipment_Port")
 
                    if ts_etd and not is_empty_value(ts_etd):
                        etd_loc = all_inputs_loc.nth(port_idx_info["etd_idx"])
                        if _fill_routing_date(page, etd_loc, ts_etd):
                            updated = True
                            fields.add("Transshipment_ETD")

                    # ── FIX: Fill transit voyage via DOM fallback ──
                    if ts_voyage_out and not is_empty_value(ts_voyage_out):
                        try:
                            voyage_loc = all_inputs_loc.nth(port_idx_info["voyage_idx"])
                            voyage_loc.click(timeout=3000)
                            page.wait_for_timeout(300)
                            voyage_loc.fill("")
                            voyage_loc.fill(ts_voyage_out)
                            page.wait_for_timeout(300)
                            updated = True
                            fields.add("Transshipment_Voyage")
                            log.info("  [TRANSIT] Voyage = '%s' ✓ (DOM fallback)",
                                     ts_voyage_out)
                        except Exception as e:
                            log.warning("  [TRANSIT] Voyage fill FAILED (DOM fallback): %s", e)

                    continue  # skip the transit_div path below
 
                # ── Transit div found — use it for scoped fills ──
                # If multiple transit divs, use LAST one (most recently added)
                if transit_div_count > 1:
                    target_div = transit_div.nth(transit_div_count - 1)
                else:
                    target_div = transit_div.first
 
                try:
                    target_div.wait_for(state="visible", timeout=5000)
                except Exception:
                    log.warning("  [TRANSIT] Transit div not visible after wait")
                    continue
 
                # FIX 5: ETA — proper calendar flow via _fill_routing_date
                if ts_eta and not is_empty_value(ts_eta):
                    ok = _fill_routing_date(
                        page,
                        target_div.get_by_placeholder("TBD").first,
                        ts_eta,
                    )
                    if ok:
                        updated = True
                        fields.add("Transshipment_ETA")
                        log.info("  [TRANSIT] ETA = '%s' ✓", ts_eta)
                    else:
                        log.warning("  [TRANSIT] ETA fill FAILED for '%s'", ts_eta)
 
                # FIX 6: Harbour — direct _fill_routing_port (NO JS pre-seed)
                if ts_port and not is_empty_value(ts_port):
                    ok = _fill_routing_port(
                        page,
                        target_div.get_by_placeholder("Type to search port"),
                        ts_port,
                    )
                    if ok:
                        updated = True
                        fields.add("Transshipment_Port")
                        log.info("  [TRANSIT] Port = '%s' ✓", ts_port)
                    else:
                        log.warning("  [TRANSIT] Port fill FAILED for '%s'", ts_port)
 
                # FIX 5: ETD — proper calendar flow via _fill_routing_date
                if ts_etd and not is_empty_value(ts_etd):
                    ok = _fill_routing_date(
                        page,
                        target_div.get_by_placeholder("TBD").nth(1),
                        ts_etd,
                    )
                    if ok:
                        updated = True
                        fields.add("Transshipment_ETD")
                        log.info("  [TRANSIT] ETD = '%s' ✓", ts_etd)
                    else:
                        log.warning("  [TRANSIT] ETD fill FAILED for '%s'", ts_etd)

                # ── FIX: Fill transit voyage ──
                if ts_voyage_out and not is_empty_value(ts_voyage_out):
                    try:
                        voyage_filled = False

                        # Strategy 1: Voyage placeholder inside transit div
                        try:
                            voy_loc = target_div.get_by_placeholder("Voyage")
                            if voy_loc.count() > 0:
                                voy_loc.first.click(timeout=3000)
                                page.wait_for_timeout(300)
                                voy_loc.first.fill("")
                                voy_loc.first.fill(ts_voyage_out)
                                page.wait_for_timeout(300)
                                voyage_filled = True
                        except Exception:
                            pass

                        # Strategy 2: last input in transit div (layout = ETA, Harbour, ETD, Voyage)
                        if not voyage_filled:
                            try:
                                inputs_in_div = target_div.locator("input.el-input__inner")
                                ic = inputs_in_div.count()
                                if ic >= 4:
                                    voy_el = inputs_in_div.nth(ic - 1)
                                    voy_el.click(timeout=3000)
                                    page.wait_for_timeout(300)
                                    voy_el.fill("")
                                    voy_el.fill(ts_voyage_out)
                                    page.wait_for_timeout(300)
                                    voyage_filled = True
                            except Exception:
                                pass

                        # Strategy 3: JS DOM index (portIndex + 2 = voyage)
                        if not voyage_filled:
                            voyage_filled = page.evaluate("""(voyVal) => {
                                const portInputs = [...document.querySelectorAll(
                                    'input[placeholder*="search port"]'
                                )].filter(i => i.offsetParent !== null);
                                const allInputs = [...document.querySelectorAll(
                                    'input.el-input__inner'
                                )].filter(i => i.offsetParent !== null);
                                if (portInputs.length < 3) return false;
                                const tp = portInputs[portInputs.length - 2];
                                const pIdx = allInputs.indexOf(tp);
                                if (pIdx < 0 || pIdx + 2 >= allInputs.length) return false;
                                const voyInput = allInputs[pIdx + 2];
                                const setter = Object.getOwnPropertyDescriptor(
                                    window.HTMLInputElement.prototype, 'value').set;
                                setter.call(voyInput, voyVal);
                                voyInput.dispatchEvent(new Event('input', {bubbles: true}));
                                voyInput.dispatchEvent(new Event('change', {bubbles: true}));
                                return true;
                            }""", ts_voyage_out)

                        if voyage_filled:
                            updated = True
                            fields.add("Transshipment_Voyage")
                            log.info("  [TRANSIT] Voyage = '%s' ✓", ts_voyage_out)
                        else:
                            log.warning("  [TRANSIT] Voyage fill FAILED for '%s'", ts_voyage_out)
                    except Exception as e:
                        log.warning("  [TRANSIT] Voyage fill error: %s", e)
 
        else:
            log.info("  [TRANSIT] No transshipment groups in r_updates — skipping")
 
        # ═══════════════════════════════════════════════════════
        # 3. DESTINATION — Arrival date, POD, Terminal
        # ═══════════════════════════════════════════════════════
        arr = r_updates.get("Arrival", "")
        if arr and not is_empty_value(arr):
            target_loc = page.get_by_label("Lane").locator("#arrival-start")
            if _fill_routing_date(page, target_loc, arr):
                updated = True
                fields.add("Arrival")
 
        pod = r_updates.get("Port_of_Discharge", "")
        if pod and not is_empty_value(pod):
            # Count sections to determine correct POD index
            total_port_inputs = page.evaluate("""() =>
                [...document.querySelectorAll('input[placeholder*="search port"]')]
                    .filter(i => i.offsetParent !== null).length
            """) or 1
            has_oc = page.evaluate(
                "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
            )
            has_pc = page.evaluate(
                "() => (document.body.innerText || '').includes('Place of receipt')"
            )

            # POD index: last port MINUS on-carriage (if exists)
            pod_nth = total_port_inputs - 1
            if has_oc:
                pod_nth = total_port_inputs - 2

            log.info("  POD: total_ports=%d has_oc=%s has_pc=%s → nth=%d",
                     total_port_inputs, has_oc, has_pc, pod_nth)

            if pod_nth >= 0:
                if _fill_routing_port(
                    page,
                    page.get_by_role("textbox", name="Type to search port").nth(pod_nth),
                    pod,
                ):
                    updated = True
                    fields.add("Port_of_Discharge")
 
        # ── Destination Terminal (address book search) ──
        # ── Destination Terminal (scoped to #pane-destination) ──
        term = r_updates.get("Destination_Terminal", "")
        if term and not is_empty_value(term):
            try:
                # Switch to Destination sub-tab
                dest_tab_clicked = False
                try:
                    dt = page.locator("#tab-destination")
                    if dt.is_visible(timeout=2000):
                        dt.click()
                        dest_tab_clicked = True
                except Exception:
                    pass
                if not dest_tab_clicked:
                    try:
                        page.get_by_text("Destination").first.click()
                        dest_tab_clicked = True
                    except Exception:
                        pass

                page.wait_for_timeout(1000)

                # Check if terminal already has a value
                existing_terminal = ""
                try:
                    el = page.locator("#pane-destination .full-address-name").first
                    if el.is_visible(timeout=2000):
                        existing_terminal = el.inner_text(timeout=1500).strip()
                except Exception:
                    pass

                log.info("  Terminal: existing='%s' new='%s'",
                         existing_terminal[:50] if existing_terminal else "(empty)", term[:50])

                # ── Click address book button SCOPED to #pane-destination ──
                addr_clicked = False

                if existing_terminal:
                    # CASE 1: Terminal already filled — address book icon is
                    # inside the .address-select-toolbar (small icons row)
                    addr_clicked = page.evaluate("""() => {
                        const pane = document.querySelector('#pane-destination');
                        if (!pane) return false;
                        // Find the Terminal form-item (3rd div:nth-child(3) in the layout)
                        const toolbars = pane.querySelectorAll('.address-select-toolbar, .address-select__toolbar');
                        for (const tb of toolbars) {
                            const btn = tb.querySelector('button');
                            if (btn && btn.offsetParent !== null) {
                                btn.click();
                                return true;
                            }
                        }
                        // Fallback: any button with notebook icon inside pane
                        const btns = [...pane.querySelectorAll('button')]
                            .filter(b => b.offsetParent !== null);
                        for (const b of btns) {
                            if (b.innerHTML.includes('notebook') || b.innerHTML.includes('address')) {
                                b.click();
                                return true;
                            }
                        }
                        return false;
                    }""")
                else:
                    # CASE 2: Terminal empty ("No address") — click address book icon
                    # The toolbar has 2 buttons: [address book] and [+]. We need the address book.
                    addr_clicked = page.evaluate("""() => {
                        const pane = document.querySelector('#pane-destination');
                        if (!pane) return false;
                        
                        // Target the Terminal section specifically (3rd form item in the layout)
                        // Use the exact nested toolbar structure
                        const toolbarBtns = pane.querySelectorAll(
                            '.address-select-body--select .address-select-toolbar button'
                        );
                        
                        // The address book button has an icon (not "+")
                        // Filter: address book icon typically has el-icon-notebook or similar SVG
                        for (const btn of toolbarBtns) {
                            if (!btn.offsetParent) continue;
                            const text = (btn.innerText || '').trim();
                            // The "+" button has "+" text or plus icon; address book doesn't
                            if (text === '+' || text === 'Add') continue;
                            btn.click();
                            return true;
                        }
                        
                        // Fallback: if only one button found, it might be the address book
                        // Try the orange-colored icon button (address book is orange in Jordex)
                        const orangeBtns = [...pane.querySelectorAll('.address-select-toolbar button')]
                            .filter(b => b.offsetParent !== null);
                        if (orangeBtns.length >= 1) {
                            // First button in .address-select-toolbar (inner) is address book
                            orangeBtns[0].click();
                            return true;
                        }
                        return false;
                    }""")

                if not addr_clicked:
                    # Final fallback: use exact CSS path from DOM inspector
                    try:
                        page.locator(
                            "#pane-destination .address-select-body--select "
                            ".address-select__toolbar .address-select-toolbar button"
                        ).first.click(timeout=3000)
                        addr_clicked = True
                    except Exception as e:
                        log.warning("  Terminal address book button not found: %s", e)
                else:
                    page.wait_for_timeout(2000)

                    # ── Search in the dialog ──
                    search_box = page.get_by_role("textbox", name="Search")
                    search_box.click()
                    search_box.fill("")
                    search_box.fill(term)
                    page.wait_for_timeout(2000)

                    # ── Select matching row ──
                    # Scope to the visible dialog to avoid hitting background table rows
                    matched_row = False
                    dialog_rows = page.evaluate("""(target) => {
                        const dialogs = [...document.querySelectorAll('.el-dialog, .el-dialog__wrapper')]
                            .filter(d => d.offsetParent !== null || d.style.display !== 'none');
                        for (const dialog of dialogs) {
                            const rows = [...dialog.querySelectorAll('table tbody tr, .el-table__body tr')];
                            for (let i = 0; i < rows.length; i++) {
                                const cells = rows[i].querySelectorAll('td');
                                const name = (cells[0]?.innerText || '').trim().toLowerCase();
                                if (name.includes(target) || target.includes(name)) {
                                    rows[i].click();
                                    return { matched: true, row: i, name: name };
                                }
                            }
                            // No match — click first row
                            if (rows.length > 0) {
                                rows[0].click();
                                return { matched: false, row: 0, name: (rows[0].querySelector('td')?.innerText || '').trim() };
                            }
                        }
                        return { matched: false, row: -1, name: '' };
                    }""", term.lower().strip()) or {}

                    log.info("  Terminal search result: %s", dialog_rows)

                    page.wait_for_timeout(1500)
                    updated = True
                    fields.add("Destination_Terminal")

            except Exception as e:
                log.warning("  Terminal update error: %s", e)
                try:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)
                except Exception:
                    pass

            # Return to Lane tab
            try:
                lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                if lane_tab.is_visible(timeout=2000):
                    lane_tab.click()
                    page.wait_for_timeout(800)
            except Exception:
                pass
 
        
        # ── On-carriage Place + Date ──
        oc_place = r_updates.get("Carrier_On_Carriage_Place", "")
        oc_date = r_updates.get("Carrier_On_Carriage_Date", "")
        if isinstance(oc_place, dict):
            oc_place = oc_place.get("document_value", "")
        if isinstance(oc_date, dict):
            oc_date = oc_date.get("document_value", "")

        if (oc_place and not is_empty_value(oc_place)) or (oc_date and not is_empty_value(oc_date)):
            log.info("  [ON-CARRIAGE] place='%s' date='%s'", oc_place, oc_date)

            oc_exists = page.evaluate(
                "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
            )

            if not oc_exists:
                # Click "+ Add carrier on-carriage" button
                add_oc = page.evaluate("""() => {
                    const btn = [...document.querySelectorAll('button')]
                        .find(b => b.textContent.trim().toLowerCase().includes('on-carriage'));
                    if (btn) { btn.scrollIntoView({block:'center'}); btn.click(); return true; }
                    return false;
                }""")
                if add_oc:
                    for _w in range(10):
                        page.wait_for_timeout(400)
                        if page.evaluate("() => (document.body.innerText||'').includes('CARRIER ON-CARRIAGE')"):
                            break

            # On-carriage port = LAST "search port" input
            if oc_place and not is_empty_value(oc_place):
                total_after = page.evaluate("""() =>
                    [...document.querySelectorAll('input[placeholder*="search port"]')]
                        .filter(i => i.offsetParent !== null).length
                """) or 1
                oc_port_nth = total_after - 1
                if _fill_routing_port(
                    page,
                    page.get_by_role("textbox", name="Type to search port").nth(oc_port_nth),
                    oc_place,
                ):
                    updated = True
                    fields.add("Carrier_On_Carriage_Place")

            # On-carriage date = input just before the on-carriage port
            if oc_date and not is_empty_value(oc_date):
                oc_date_filled = page.evaluate("""(dateVal) => {
                    const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                        .filter(i => i.offsetParent !== null);
                    const allInputs = [...document.querySelectorAll('input.el-input__inner')]
                        .filter(i => i.offsetParent !== null);
                    const ocPort = portInputs[portInputs.length - 1];
                    const idx = allInputs.indexOf(ocPort);
                    if (idx > 0) {
                        const dateInput = allInputs[idx - 1];
                        dateInput.click();
                        return true;
                    }
                    return false;
                }""", oc_date)
                if oc_date_filled:
                    page.wait_for_timeout(800)
                    # Fill via calendar flow
                    page.evaluate("""(dateVal) => {
                        const inputs = [...document.querySelectorAll('input.el-input__inner')]
                            .filter(i => i.placeholder === 'Select date' && i.offsetParent !== null);
                        if (inputs.length) {
                            const inp = inputs[inputs.length - 1];
                            const setter = Object.getOwnPropertyDescriptor(
                                window.HTMLInputElement.prototype, 'value').set;
                            setter.call(inp, dateVal);
                            inp.dispatchEvent(new Event('input', {bubbles:true}));
                            inp.dispatchEvent(new Event('change', {bubbles:true}));
                        }
                    }""", oc_date)
                    page.wait_for_timeout(400)
                    page.evaluate("""() => {
                        const btns = [...document.querySelectorAll('button')]
                            .filter(b => b.textContent.trim() === 'OK' && b.offsetParent !== null);
                        if (btns.length) btns[btns.length - 1].click();
                    }""")
                    updated = True
                    fields.add("Carrier_On_Carriage_Date")
 
    # ═══════════════════════════════════════════════════════
    # SAVE
    # ═══════════════════════════════════════════════════════
    try:
        save_btn = page.locator("button:has-text('Save'):visible").first
        if save_btn.is_visible(timeout=5000):
            save_btn.click()
            page.wait_for_timeout(2500)
            try:
                ok = page.locator("button:has-text('OK'):visible").first
                if ok.is_visible(timeout=2000):
                    ok.click()
            except:
                pass
        else:
            click_save(page)
    except:
        click_save(page)
 
    _go_back_from_routing(page, folder_name)
    return {"updated": updated, "fields": fields}