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

def scrape_routing_data(page: Page, oi: str) -> dict:
    """Read-only scrape of View Routing page. Returns to OI detail when done."""
    routing_data = {"containers": []}

    try:
        page.wait_for_timeout(2000) # Wait for React to settle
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
        page.wait_for_load_state("load", timeout=30000); page.wait_for_timeout(3000)
    except Exception as e:
        log.warning(f"OI {oi}: Failed to click 'View routing': {e}")
        return routing_data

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
    except: pass

    try: page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
    except: pass

    sidebar_count = page.evaluate("""() => {
        const c = document.querySelector('.cargo-tab__content');
        return c ? c.querySelectorAll('.cargo-tab__block').length
                 : document.querySelectorAll('.cargo-tab__block').length;
    }""") or 0

    for idx in range(sidebar_count):
        try:
            if idx > 0:
                page.evaluate(f"""() => {{
                    const c = document.querySelector('.cargo-tab__content');
                    const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                     : document.querySelectorAll('.cargo-tab__block');
                    if (blocks[{idx}]) blocks[{idx}].click();
                }}""")
                page.wait_for_timeout(2000)

            try:
                lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                if lane_tab.is_visible(timeout=3000): lane_tab.click(); page.wait_for_timeout(2000)
            except: pass

            # ── Read fixed ID fields (departure/arrival/voyage) ──
            def get_val(sel):
                try:
                    el = page.locator(sel).first
                    if el.is_visible(timeout=1000): return (el.input_value(timeout=1000) or "").strip()
                except: pass
                return ""

            lane = {
                "departure_original": get_val("#departure-start"),
                "departure_update":   get_val("#departure-end"),
                "arrival_original":   get_val("#arrival-start"),
                "arrival_update":     get_val("#arrival-end"),
                "port_of_loading":    get_val("#portOfLoading"),
                "port_of_discharge":  "",   # filled below
                "voyage":             get_val("#voyage"),
                "destination_terminal": "", # filled below
            }

            # In transshipments, there is often a second voyage field (for the arrival ocean vessel).
            lane["arrival_voyage"] = page.evaluate("""() => {
                const allVoyageInputs = [...document.querySelectorAll('#voyage, input[placeholder*="Voyage"]')]
                    .filter(i => i.offsetParent !== null);
                return allVoyageInputs.length > 1 ? (allVoyageInputs[1].value || '').trim() : '';
            }""") or ""

            # ── Count transit rows to determine correct positional index for POD ──
            # Layout of "Type to search port" inputs on the page:
            #   index 0      = POL  (but POL also has #portOfLoading ID, used above)
            #   index 1..N-1 = one per transit harbour row
            #   index N      = POD  (always the LAST "search port" input)
            #
            # NOTE: #portOfLoading is the POL input — it also appears in the
            # "Type to search port" NodeList, so we count ALL of them and take the last.

            transit_rows_data = []

            routing_snapshot = page.evaluate("""() => {
                // Collect ALL visible "Type to search port" inputs in DOM order
                const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                    .filter(i => i.offsetParent !== null);

                // Collect transit row blocks: look for TRANSIT-PORT section containers
                // Each transit row has its own set of TBD date inputs + one harbour input
                const transitBlocks = [];
                const allText = document.body.innerText || '';
                const hasTransit = allText.includes('TRANSIT-PORT');

                if (hasTransit) {
                    // Find transit row containers by looking for the section label text
                    const allEls = [...document.querySelectorAll('*')];
                    const transitLabels = allEls.filter(el =>
                        el.childElementCount === 0 &&
                        (el.innerText?.trim() === 'TRANSIT-PORT' ||
                         el.innerText?.trim().toUpperCase().includes('TRANSIT'))
                    );

                    for (const label of transitLabels) {
                        // Walk up to find the transit row container
                        let container = label.parentElement;
                        for (let i = 0; i < 6; i++) {
                            if (!container) break;
                            const tbdInputs = [...container.querySelectorAll('input')]
                                .filter(i => (i.placeholder || '').includes('TBD') && i.offsetParent !== null);
                            const harbourInputs = [...container.querySelectorAll('input')]
                                .filter(i => (i.placeholder || '').includes('search port') && i.offsetParent !== null);
                            if (tbdInputs.length >= 2 && harbourInputs.length >= 1) {
                                transitBlocks.push({
                                    eta:     (tbdInputs[0].value || '').trim(),
                                    harbour: (harbourInputs[0].value || '').trim(),
                                    etd:     (tbdInputs[1].value || '').trim(),
                                });
                                break;
                            }
                            container = container.parentElement;
                        }
                    }
                }

                // POD = value of the LAST "search port" input
                // POL = value of the FIRST "search port" input (or #portOfLoading)
                const pod = portInputs.length > 0
                    ? (portInputs[portInputs.length - 1].value || '').trim()
                    : '';
                const pol = portInputs.length > 0
                    ? (portInputs[0].value || '').trim()
                    : '';

                return {
                    pol: pol,
                    pod: pod,
                    transit_count: transitBlocks.length,
                    transit_rows: transitBlocks,
                    total_port_inputs: portInputs.length,
                };
            }""") or {}

            log.info("%s: Routing block %d — port_inputs=%s pol='%s' pod='%s' transit=%s",
                     oi, idx + 1,
                     routing_snapshot.get("total_port_inputs"),
                     routing_snapshot.get("pol"),
                     routing_snapshot.get("pod"),
                     routing_snapshot.get("transit_rows"))

            # Override port_of_loading from snapshot if ID read was empty
            if not lane["port_of_loading"] and routing_snapshot.get("pol"):
                lane["port_of_loading"] = routing_snapshot["pol"]

            # Always set POD from snapshot (last port input = POD, never transit)
            lane["port_of_discharge"] = routing_snapshot.get("pod", "")

            # Scrape Destination Terminal from Destination block
            # ── Scrape Destination Terminal ──
            destination_terminal = ""
            try:
                page.locator("#tab-destination").click()
                page.wait_for_timeout(1000)
                el = page.locator(".full-address-name").first
                if el.is_visible(timeout=3000):
                    destination_terminal = el.inner_text().strip()
                log.info("%s: Destination terminal scraped: '%s'", oi, destination_terminal[:60])
                # Return to Lane tab for next container block
                try:
                    lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                    if lane_tab.is_visible(timeout=2000):
                        lane_tab.click()
                        page.wait_for_timeout(800)
                except Exception:
                    pass
            except Exception as e:
                log.warning("%s: Destination terminal scrape error: %s", oi, e)
            lane["destination_terminal"] = destination_terminal

            # Attach transit rows to lane
            transit_rows = routing_snapshot.get("transit_rows", [])
            if transit_rows:
                lane["transshipments"] = transit_rows

            # Parse sidebar block text for container number / type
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
                if not line: continue
                if re.match(r'^[A-Z]{4}\d{7}$', line): parsed_cno = line
                elif ("'" in line or "high" in line.lower() or "general" in line.lower()):
                    if not parsed_ctype: parsed_ctype = line

            routing_data["containers"].append({
                "container_index": idx,
                "sidebar_text":    block_text,
                "container_no":    parsed_cno,
                "container_type":  parsed_ctype,
                "lane":            lane,
            })

        except Exception as e:
            log.warning("%s: Routing block %d error: %s", oi, idx + 1, e)

    # Restore zoom and go back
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
            page.wait_for_load_state("load", timeout=30000); page.wait_for_timeout(3000)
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
            except: pass
            routing_opened = True
    except: pass

    if not routing_opened:
        return {"updated": False, "fields": set()}

    try: page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
    except: pass

    sidebar_count = page.evaluate("""() => {
        const c = document.querySelector('.cargo-tab__content');
        return c ? c.querySelectorAll('.cargo-tab__block').length
                 : document.querySelectorAll('.cargo-tab__block').length;
    }""") or 0

    for ri, (r_cno, r_updates) in enumerate(routing_containers.items()):
        log.info("  Routing [%s] — %s", r_cno, list(r_updates.keys()))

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
                    page.wait_for_timeout(2000); matched = True; break
            if not matched and ri < sidebar_count:
                page.evaluate(f"""() => {{
                    const c = document.querySelector('.cargo-tab__content');
                    const blocks = c ? c.querySelectorAll('.cargo-tab__block')
                                     : document.querySelectorAll('.cargo-tab__block');
                    if (blocks[{ri}]) blocks[{ri}].click();
                }}""")
                page.wait_for_timeout(2000)

        try:
            lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
            if lane_tab.is_visible(timeout=3000): lane_tab.click(); page.wait_for_timeout(1500)
        except: pass

        # 1. ORIGIN
        dep = r_updates.get("Departure", "")
        if dep and not is_empty_value(dep):
            if _fill_routing_date(page, page.get_by_label("Lane").locator("#departure-end"), dep):
                updated = True; fields.add("Departure")

        pol = r_updates.get("Port_of_Loading", "")
        if pol and not is_empty_value(pol):
            if _fill_routing_port(page, page.get_by_label("Lane").locator("#portOfLoading"), pol):
                updated = True; fields.add("Port_of_Loading")

        voy = r_updates.get("Voyage", "")
        if voy and not is_empty_value(voy):
            if _fill_routing_text(page, page.get_by_label("Lane").locator("#voyage").first, voy):
                updated = True; fields.add("Voyage")
                
        # Fill arrival voyage if provided (usually the second #voyage field in transit DOM)
        arrival_voy = r_updates.get("Arrival_Voyage", "")
        if arrival_voy and not is_empty_value(arrival_voy):
            fill_ok = page.evaluate(f"""(voy_val) => {{
                const allVoyageInputs = [...document.querySelectorAll('#voyage, input[placeholder*="Voyage"]')]
                    .filter(i => i.offsetParent !== null);
                if (allVoyageInputs.length > 1) {{
                    const inp = allVoyageInputs[1];
                    inp.focus();
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    setter.call(inp, voy_val);
                    inp.dispatchEvent(new Event('input', {{bubbles: true}}));
                    inp.dispatchEvent(new Event('change', {{bubbles: true}}));
                    return true;
                }}
                return false;
            }}""", arrival_voy)
            if fill_ok:
                updated = True; fields.add("Arrival_Voyage")
                page.wait_for_timeout(300)

        # 2. TRANSIT
        ts_port = ts_eta = ts_etd = ""
        for key, val in r_updates.items():
            if is_empty_value(val): continue
            ku = key.upper()
            if "TRANSSHIPMENT_PORT" in ku: ts_port = val
            elif "TRANSSHIPMENT_ETA" in ku: ts_eta = val
            elif "TRANSSHIPMENT_ETD" in ku: ts_etd = val

        has_ts = bool(ts_port or ts_eta or ts_etd)
        if has_ts:
            transit_exists = page.evaluate("() => document.body.innerText.includes('TRANSIT-PORT')")
            if not transit_exists:
                add_ok = page.evaluate("""() => {
                    const btn = [...document.querySelectorAll('button')]
                        .find(b => b.textContent.trim().includes('Transit port'));
                    if (btn) { btn.scrollIntoView({block:'center'}); btn.click(); return true; }
                    return false;
                }""")
                if add_ok: page.wait_for_timeout(3000)
                transit_exists = page.evaluate("() => document.body.innerText.includes('TRANSIT-PORT')")

            if transit_exists:
                transit_div = (page.get_by_label("Lane").locator("div")
                    .filter(has_text=re.compile(r"^ArrivalHarbour.*DepartureVoyage$")).first)
                try:
                    transit_div.wait_for(state="visible", timeout=5000)
                    if ts_eta and not is_empty_value(ts_eta):
                        if _fill_routing_date(page, transit_div.get_by_placeholder("TBD").first, ts_eta):
                            updated = True; fields.add("Transshipment_ETA")
                    if ts_port and not is_empty_value(ts_port):
                        if _fill_routing_port(page, transit_div.get_by_placeholder("Type to search port"), ts_port):
                            updated = True; fields.add("Transshipment_Port")
                    if ts_etd and not is_empty_value(ts_etd):
                        if _fill_routing_date(page, transit_div.get_by_placeholder("TBD").nth(1), ts_etd):
                            updated = True; fields.add("Transshipment_ETD")
                except: pass

        # 3. DESTINATION — POD is always the LAST "search port" input
        arr = r_updates.get("Arrival", "")
        if arr and not is_empty_value(arr):
            target_loc = page.get_by_label("Lane").locator("#arrival-start")
            if _fill_routing_date(page, target_loc, arr):
                updated = True; fields.add("Arrival")

        pod = r_updates.get("Port_of_Discharge", "")
        if pod and not is_empty_value(pod):
            # Count visible "search port" inputs: last one is always POD
            total_port_inputs = page.evaluate("""() => {
                return [...document.querySelectorAll('input[placeholder*="search port"]')]
                    .filter(i => i.offsetParent !== null).length;
            }""") or 1
            pod_nth = total_port_inputs - 1   # always the last one
            if _fill_routing_port(page, page.get_by_role("textbox", name="Type to search port").nth(pod_nth), pod):
                updated = True; fields.add("Port_of_Discharge")

        # Destination Terminal
        term = r_updates.get("Destination_Terminal", "")
        if term and not is_empty_value(term):
            try:
                page.locator("#tab-destination").click()
                page.wait_for_timeout(1000)

                # Check if terminal already has a value
                existing_terminal = ""
                try:
                    el = page.locator(".full-address-name").first
                    if el.is_visible(timeout=2000):
                        existing_terminal = el.inner_text().strip()
                except Exception:
                    pass

                log.info("  Destination Terminal existing='%s' new='%s'", existing_terminal[:50], term[:50])

                # Open address book — console-proven selector
                page.locator(".address-select__body--select.compact button").nth(1).click()
                page.wait_for_timeout(1500)

                # Search — Playwright confirmed: get_by_role("textbox", name="Search")
                search_box = page.get_by_role("textbox", name="Search")
                search_box.click()
                search_box.fill("")
                search_box.fill(term)
                page.wait_for_timeout(1500)

                # Select matching row, fallback to first
                rows = page.locator("tbody tr").all()
                target = term.lower().strip()
                matched = False
                for row in rows:
                    try:
                        name = row.locator("td").nth(0).inner_text(timeout=1000).strip().lower()
                        if target in name or name in target:
                            row.click()
                            matched = True
                            log.info("  Destination Terminal → matched '%s'", name)
                            break
                    except Exception:
                        continue

                if not matched and rows:
                    rows[0].click()
                    log.info("  Destination Terminal → no match, clicked first row")

                page.wait_for_timeout(1500)
                updated = True
                fields.add("Destination_Terminal")

            except Exception as e:
                log.warning("  Destination Terminal update error: %s", e)
                try:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)
                except Exception:
                    pass

            # Return to Lane tab after terminal update
            try:
                lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                if lane_tab.is_visible(timeout=2000):
                    lane_tab.click()
                    page.wait_for_timeout(800)
            except Exception:
                pass

    # Save
    try:
        save_btn = page.locator("button:has-text('Save'):visible").first
        if save_btn.is_visible(timeout=5000):
            save_btn.click(); page.wait_for_timeout(2500)
            try:
                ok = page.locator("button:has-text('OK'):visible").first
                if ok.is_visible(timeout=2000): ok.click()
            except: pass
        else:
            click_save(page)
    except:
        click_save(page)

    _go_back_from_routing(page, folder_name)
    return {"updated": updated, "fields": fields}