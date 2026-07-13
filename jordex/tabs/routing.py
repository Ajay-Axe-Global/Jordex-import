# """
# jordex/tabs/routing.py — Routing: scrape, fill dates/ports/transit, update
# ===========================================================================
# Includes Bug 5 fix: when port field has existing value, picks 2nd dropdown option.
# Includes scrape fix: correct positional port reading + transit row scraping.

# CHANGES (v2):
#   - Terminal address book: proper selectors for filled vs empty state
#   - On-carriage: robust button click + scoped field fill
#   - Scrape: only first container (all share same routing), terminal fallback
#   - LCL detection helper for scraper
# """

# from playwright.sync_api import Page
# import re

# from config import cfg, get_logger
# from jordex.helpers import is_empty_value
# from jordex.browser import click_save, apply_zoom

# log = get_logger(__name__)


# # ══════════════════════════════════════════════════════════════════════
# #  ROUTING FIELD HELPERS
# # ══════════════════════════════════════════════════════════════════════

# def _fill_routing_date(page: Page, locator, date_value: str) -> bool:
#     """Click routing date field → fill via JS → click OK."""
#     if is_empty_value(date_value): return False
#     try:
#         locator.wait_for(state="visible", timeout=5000)
#         locator.click(timeout=5000); page.wait_for_timeout(800)

#         filled = page.evaluate("""(dateVal) => {
#             const inputs = [...document.querySelectorAll('input.el-input__inner')]
#                 .filter(i => i.placeholder === 'Select date' && i.offsetParent !== null);
#             if (!inputs.length) return false;
#             const inp = inputs[inputs.length - 1];
#             inp.focus(); inp.click();
#             const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
#             setter.call(inp, dateVal);
#             inp.dispatchEvent(new Event('input', {bubbles:true}));
#             inp.dispatchEvent(new Event('change', {bubbles:true}));
#             return true;
#         }""", date_value)
#         if not filled: return False

#         page.wait_for_timeout(400)
#         page.evaluate("""() => {
#             const buttons = [...document.querySelectorAll('button')]
#                 .filter(b => b.textContent.trim() === 'OK' && b.offsetParent !== null);
#             if (buttons.length > 0) buttons[buttons.length - 1].click();
#         }""")
#         page.wait_for_timeout(600)
#         return True
#     except Exception as e:
#         log.warning("_fill_routing_date failed: %s", str(e)[:120])
#     return False


# def _fill_routing_port(page: Page, locator, port_value: str) -> bool:
#     """
#     Click routing port → type → pick autocomplete.
#     Bug 5 fix: if field has existing value, SKIP 1st dropdown option (old value)
#     and click 2nd option (new search result).
#     """
#     if is_empty_value(port_value): return False
#     try:
#         locator.wait_for(state="visible", timeout=5000)

#         existing_value = ""
#         try: existing_value = (locator.input_value(timeout=2000) or "").strip()
#         except: pass
#         has_existing = bool(existing_value and existing_value not in ("", "--", "-"))

#         log.info("_fill_routing_port: existing='%s', new='%s'", existing_value, port_value)

#         locator.click(timeout=5000); page.wait_for_timeout(500)
#         try: locator.fill("", timeout=5000)
#         except:
#             page.keyboard.press("Control+A"); page.keyboard.press("Delete")
#         page.wait_for_timeout(300)

#         search = port_value.split("(")[0].strip()
#         locator.type(search, delay=50, timeout=5000)
#         page.wait_for_timeout(2000)

#         search_upper = search.upper()
#         picked = page.evaluate("""([searchUpper, hasExisting]) => {
#             const items = [...document.querySelectorAll(
#                 '.el-autocomplete-suggestion li, .el-select-dropdown__item'
#             )].filter(i => i.offsetParent !== null);
#             if (!items.length) return 'no_items';
#             if (hasExisting && items.length >= 2) {
#                 items[1].click();
#                 return 'picked_2nd_skip_existing';
#             }
#             const match = items.find(i => i.textContent.trim().toUpperCase().includes(searchUpper));
#             if (match) { match.click(); return 'picked_match'; }
#             items[0].click();
#             return 'picked_first';
#         }""", [search_upper, has_existing])

#         log.info("_fill_routing_port: result = %s", picked)
#         if picked == 'no_items': page.keyboard.press("Enter")
#         page.wait_for_timeout(600)
#         return True
#     except Exception as e:
#         log.warning("_fill_routing_port failed: %s", str(e)[:120])
#     return False


# def _count_search_ports(page: Page) -> int:
#     """Count visible 'Type to search port' inputs currently on the page."""
#     return page.evaluate("""() =>
#         [...document.querySelectorAll('input[placeholder*="search port"]')]
#             .filter(i => i.offsetParent !== null).length
#     """) or 0


# def _click_add_button(page: Page, button_text: str, timeout: int = 3000) -> bool:
#     """Click a '+ Add ...' button matched by visible text. Returns True if clicked."""
#     try:
#         btn = page.locator(f"button:has-text('{button_text}')").first
#         if btn.is_visible(timeout=timeout):
#             btn.scroll_into_view_if_needed(timeout=timeout)
#             btn.click(timeout=timeout)
#             return True
#     except Exception as e:
#         log.warning("_click_add_button('%s') failed: %s", button_text, e)
#     return False


# def _fill_routing_text(page: Page, locator, value: str) -> bool:
#     if is_empty_value(value): return False
#     try:
#         locator.click(); page.wait_for_timeout(300)
#         locator.fill(""); locator.fill(value); page.wait_for_timeout(300)
#         return True
#     except Exception as e:
#         log.warning("_fill_routing_text failed: %s", e)
#     return False


# def _go_back_from_routing(page: Page, oi: str):
#     """Navigate back from View Routing page to OI detail."""
#     apply_zoom(page)

#     back_ok = False
#     try:
#         back_ok = page.evaluate("""() => {
#             const hdr = document.querySelector('.el-page-header__left');
#             if (hdr) { hdr.click(); return true; }
#             const icon = document.querySelector('.el-icon-back');
#             if (icon) {
#                 const btn = icon.closest('button') || icon.closest('[role="button"]');
#                 if (btn) { btn.click(); return true; }
#                 icon.click(); return true;
#             }
#             const els = [...document.querySelectorAll('button, span, a')];
#             const b = els.find(e => (e.innerText||'').trim() === 'Back');
#             if (b) { b.click(); return true; }
#             return false;
#         }""")
#         if back_ok: page.wait_for_timeout(3000)
#     except: pass

#     if not back_ok:
#         try: page.go_back(timeout=10000); page.wait_for_timeout(3000)
#         except: pass

#     for v in range(5):
#         on_detail = page.evaluate("""() => {
#             const tabs = document.querySelectorAll('.el-tabs__item');
#             for (const t of tabs) { if (t.textContent.trim() === 'Parties') return true; }
#             return false;
#         }""")
#         if on_detail: break
#         if v < 4:
#             page.wait_for_timeout(1500)
#             if v == 2:
#                 try: page.go_back(timeout=5000); page.wait_for_timeout(2000)
#                 except: pass


# # ══════════════════════════════════════════════════════════════════════
# #  SCRAPE  (v2 — single-container optimization + terminal fallback)
# # ══════════════════════════════════════════════════════════════════════

# def scrape_routing_data(page: Page, oi: str) -> dict:
#     """Read-only scrape of View Routing page. Returns to OI detail when done.

#     v2 CHANGES:
#       - Only scrapes full routing (dates, ports, transit, terminal) from
#         FIRST container block. All containers share the same routing.
#       - Subsequent blocks: only reads sidebar text for container_no/type,
#         copies lane data from first block.
#       - Terminal scrape: fallback to input value if .full-address-name empty.
#     """
#     routing_data = {"containers": []}

#     # ── Navigate to View Routing ──
#     try:
#         page.wait_for_timeout(2000)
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
#         try:
#             page.wait_for_load_state("networkidle", timeout=30000)
#         except:
#             pass
#         page.wait_for_timeout(3000)
#     except Exception as e:
#         log.warning(f"OI {oi}: Failed to click 'View routing': {e}")
#         return routing_data

#     # ── Set zoom to 1.0 for routing page ──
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
#     except:
#         pass

#     # ── Wait for sidebar ──
#     try:
#         page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
#     except:
#         pass

#     sidebar_count = page.evaluate("""() => {
#         const c = document.querySelector('.cargo-tab__content');
#         return c ? c.querySelectorAll('.cargo-tab__block').length
#                  : document.querySelectorAll('.cargo-tab__block').length;
#     }""") or 0

#     log.info("OI %s: Routing sidebar has %d container block(s)", oi, sidebar_count)

#     # ══════════════════════════════════════════════════════════════
#     #  SINGLE reference lane — scraped from first block only
#     # ══════════════════════════════════════════════════════════════
#     first_lane = None

#     for idx in range(sidebar_count):
#         try:
#             # ── Click sidebar block (2nd+ containers) ──
#             if idx > 0:
#                 page.evaluate(f"""() => {{
#                     const c = document.querySelector('.cargo-tab__content');
#                     const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                      : document.querySelectorAll('.cargo-tab__block');
#                     if (blocks[{idx}]) blocks[{idx}].click();
#                 }}""")
#                 page.wait_for_timeout(1500)

#             # ════════════════════════════════════════════════════
#             #  FULL SCRAPE only for idx == 0
#             # ════════════════════════════════════════════════════
#             if idx == 0:
#                 lane = _scrape_lane_full(page, oi, idx)
#                 first_lane = lane
#             else:
#                 # Reuse first container's routing data
#                 lane = dict(first_lane)
#                 # Deep-copy nested dicts
#                 if "pre_carriage" in first_lane:
#                     lane["pre_carriage"] = dict(first_lane["pre_carriage"])
#                 if "transshipments" in first_lane:
#                     lane["transshipments"] = [dict(t) for t in first_lane["transshipments"]]
#                 if "on_carriage" in first_lane:
#                     lane["on_carriage"] = dict(first_lane["on_carriage"])
#                 log.info("OI %s block %d: Reusing lane from block 1 (same routing)",
#                          oi, idx + 1)

#             # ══════════════════════════════════════════════════════
#             #  Parse sidebar block text for container_no / type
#             #  (always done per block — this is the only unique data)
#             # ══════════════════════════════════════════════════════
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
#                 if not line:
#                     continue
#                 if re.match(r'^[A-Z]{4}\d{7}$', line):
#                     parsed_cno = line
#                 elif ("'" in line or "high" in line.lower() or
#                       "general" in line.lower() or "reefer" in line.lower()):
#                     if not parsed_ctype:
#                         parsed_ctype = line

#             routing_data["containers"].append({
#                 "container_index": idx,
#                 "sidebar_text":    block_text,
#                 "container_no":    parsed_cno,
#                 "container_type":  parsed_ctype,
#                 "lane":            lane,
#             })

#         except Exception as e:
#             log.warning("%s: Routing block %d error: %s", oi, idx + 1, e)

#     # ── Restore zoom and go back ──
#     apply_zoom(page)
#     _go_back_from_routing(page, oi)
#     return routing_data


# def _scrape_lane_full(page: Page, oi: str, idx: int) -> dict:
#     """
#     Full routing scrape for a single container block.
#     Reads dates, ports, transit, pre/on-carriage, and destination terminal.
#     Extracted from scrape_routing_data to keep the main function clean.
#     """
#     # ── Click Lane tab ──
#     lane_clicked = False
#     try:
#         lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
#         if lane_tab.is_visible(timeout=3000):
#             lane_tab.click()
#             page.wait_for_timeout(2000)
#             lane_clicked = True
#             log.info("OI %s block %d: Lane tab clicked OK", oi, idx + 1)
#         else:
#             log.warning("OI %s block %d: Lane tab NOT visible", oi, idx + 1)
#     except Exception as e:
#         log.warning("OI %s block %d: Lane tab click failed: %s", oi, idx + 1, e)

#     if not lane_clicked:
#         log.warning("OI %s block %d: Lane tab not active — dates may be empty", oi, idx + 1)

#     # ── Read ALL lane fields via SINGLE JS eval ──
#     lane_data = page.evaluate("""() => {
#         function rv(sel) {
#             const el = document.querySelector(sel);
#             return el ? (el.value || '').trim() : '';
#         }
#         return {
#             departure_original: rv('#departure-start'),
#             departure_update:   rv('#departure-end'),
#             arrival_original:   rv('#arrival-start'),
#             arrival_update:     rv('#arrival-end'),
#             port_of_loading:    rv('#portOfLoading'),
#             voyage:             rv('#voyage'),
#         };
#     }""") or {}

#     # ── Poll for Vue async hydration if dates are empty ──
#     has_any_date = any(lane_data.get(k) for k in [
#         'departure_original', 'departure_update',
#         'arrival_original', 'arrival_update',
#     ])

#     if not has_any_date:
#         log.info("OI %s block %d: All dates empty — polling for Vue hydration...",
#                  oi, idx + 1)
#         for _wait in range(12):
#             page.wait_for_timeout(600)
#             lane_data = page.evaluate("""() => {
#                 function rv(sel) {
#                     const el = document.querySelector(sel);
#                     return el ? (el.value || '').trim() : '';
#                 }
#                 return {
#                     departure_original: rv('#departure-start'),
#                     departure_update:   rv('#departure-end'),
#                     arrival_original:   rv('#arrival-start'),
#                     arrival_update:     rv('#arrival-end'),
#                     port_of_loading:    rv('#portOfLoading'),
#                     voyage:             rv('#voyage'),
#                 };
#             }""") or {}
#             has_any_date = any(lane_data.get(k) for k in [
#                 'departure_original', 'departure_update',
#                 'arrival_original', 'arrival_update',
#             ])
#             if has_any_date:
#                 log.info("OI %s block %d: Dates populated after %d polls",
#                          oi, idx + 1, _wait + 1)
#                 break
#         else:
#             log.warning("OI %s block %d: Dates STILL empty after %.1fs polling",
#                         oi, idx + 1, 12 * 0.6)

#     # ── Build lane dict ──
#     lane = {
#         "departure_original": lane_data.get("departure_original", ""),
#         "departure_update":   lane_data.get("departure_update", ""),
#         "arrival_original":   lane_data.get("arrival_original", ""),
#         "arrival_update":     lane_data.get("arrival_update", ""),
#         "port_of_loading":    lane_data.get("port_of_loading", ""),
#         "port_of_discharge":  "",
#         "voyage":             lane_data.get("voyage", ""),
#         "destination_terminal": "",
#     }

#     log.info(
#         "OI %s block %d: dep_orig='%s' dep_upd='%s' arr_orig='%s' "
#         "arr_upd='%s' pol='%s' voy='%s'",
#         oi, idx + 1,
#         lane["departure_original"], lane["departure_update"],
#         lane["arrival_original"],   lane["arrival_update"],
#         lane["port_of_loading"],    lane["voyage"],
#     )

#     # ── Arrival voyage (2nd voyage input if transshipment exists) ──
#     lane["arrival_voyage"] = page.evaluate("""() => {
#         const allVoyage = [...document.querySelectorAll(
#             '#voyage, input[placeholder*="Voyage"]'
#         )].filter(i => i.offsetParent !== null);
#         return allVoyage.length > 1 ? (allVoyage[1].value || '').trim() : '';
#     }""") or ""

#     # ── Pre-carriage ──
#     pre_carriage = {"date": "", "place": ""}
#     try:
#         pc_exists = page.evaluate("""() => {
#             const labels = [...document.querySelectorAll('*')]
#                 .filter(el => el.childElementCount === 0 &&
#                               (el.innerText || '').trim() === 'Place of receipt');
#             return labels.length > 0;
#         }""")
#         if pc_exists:
#             pc_date = page.evaluate("""() => {
#                 const tbds = [...document.querySelectorAll('input[placeholder="TBD"]')]
#                     .filter(i => i.offsetParent !== null);
#                 return tbds.length > 2 ? (tbds[2].value || '').trim() : '';
#             }""") or ""
#             pc_place = page.evaluate("""() => {
#                 const ports = [...document.querySelectorAll('input[placeholder*="search port"]')]
#                     .filter(i => i.offsetParent !== null);
#                 return ports.length > 0 ? (ports[0].value || '').trim() : '';
#             }""") or ""
#             pre_carriage = {"date": pc_date, "place": pc_place}
#             log.info("%s block %d: Pre-carriage date='%s' place='%s'",
#                      oi, idx + 1, pc_date, pc_place)
#         else:
#             log.info("%s block %d: No pre-carriage section", oi, idx + 1)
#     except Exception as e:
#         log.warning("%s: Pre-carriage scrape error: %s", oi, e)
#     lane["pre_carriage"] = pre_carriage

#     # ── Transit + ports (POL, POD, on-carriage) ──
#     transit_and_ports = page.evaluate("""() => {
#         const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
#             .filter(i => i.offsetParent !== null);
#         const allInputs = [...document.querySelectorAll('input.el-input__inner')]
#             .filter(i => i.offsetParent !== null);

#         const bodyText = document.body.innerText || '';
#         const hasOnCarriage = bodyText.includes('CARRIER ON-CARRIAGE');
#         const hasPreCarriage = bodyText.includes('Place of receipt');

#         const polIdx = hasPreCarriage ? 1 : 0;
#         const podIdx = hasOnCarriage
#             ? portInputs.length - 2
#             : portInputs.length - 1;

#         if (podIdx < polIdx || podIdx < 0 || polIdx >= portInputs.length) {
#             return {
#                 pol: portInputs.length > 0 ? (portInputs[0].value || '').trim() : '',
#                 pod: portInputs.length > 0 ? (portInputs[portInputs.length - 1].value || '').trim() : '',
#                 transit_rows: [],
#                 on_carriage: null,
#                 pre_carriage_place: '',
#                 has_on_carriage: hasOnCarriage,
#                 has_pre_carriage: hasPreCarriage,
#                 total_port_inputs: portInputs.length,
#                 pol_idx: 0,
#                 pod_idx: portInputs.length - 1,
#             };
#         }

#         const pol = (portInputs[polIdx].value || '').trim();
#         const pod = (portInputs[podIdx].value || '').trim();

#         const transits = [];
#         for (let p = polIdx + 1; p < podIdx; p++) {
#             const portEl = portInputs[p];
#             const portGlobalIdx = allInputs.indexOf(portEl);
#             if (portGlobalIdx < 0) continue;

#             const harbour = (portEl.value || '').trim();
#             const eta = (portGlobalIdx > 0 && allInputs[portGlobalIdx - 1])
#                 ? (allInputs[portGlobalIdx - 1].value || '').trim() : '';
#             const etd = (portGlobalIdx + 1 < allInputs.length && allInputs[portGlobalIdx + 1])
#                 ? (allInputs[portGlobalIdx + 1].value || '').trim() : '';
#             const voyage = (portGlobalIdx + 2 < allInputs.length && allInputs[portGlobalIdx + 2])
#                 ? (allInputs[portGlobalIdx + 2].value || '').trim() : '';

#             transits.push({ harbour, eta, etd, voyage });
#         }

#         let onCarriage = null;
#         if (hasOnCarriage && portInputs.length > podIdx + 1) {
#             const ocPortEl = portInputs[portInputs.length - 1];
#             const ocPlace = (ocPortEl.value || '').trim();
#             const ocPortGlobalIdx = allInputs.indexOf(ocPortEl);
#             const ocDate = (ocPortGlobalIdx > 0 && allInputs[ocPortGlobalIdx - 1])
#                 ? (allInputs[ocPortGlobalIdx - 1].value || '').trim() : '';
#             onCarriage = { place: ocPlace, date: ocDate };
#         }

#         let preCarriagePlace = '';
#         if (hasPreCarriage && polIdx > 0) {
#             preCarriagePlace = (portInputs[0].value || '').trim();
#         }

#         return {
#             pol, pod, transit_rows: transits,
#             on_carriage: onCarriage,
#             pre_carriage_place: preCarriagePlace,
#             has_on_carriage: hasOnCarriage,
#             has_pre_carriage: hasPreCarriage,
#             total_port_inputs: portInputs.length,
#             pol_idx: polIdx, pod_idx: podIdx,
#         };
#     }""") or {}

#     log.info(
#         "%s block %d: ports=%d pol_idx=%d pod_idx=%d pol='%s' pod='%s' "
#         "on_carriage=%s pre_carriage=%s transits=%d",
#         oi, idx + 1,
#         transit_and_ports.get("total_port_inputs"),
#         transit_and_ports.get("pol_idx"),
#         transit_and_ports.get("pod_idx"),
#         transit_and_ports.get("pol"),
#         transit_and_ports.get("pod"),
#         transit_and_ports.get("on_carriage"),
#         transit_and_ports.get("pre_carriage_place"),
#         len(transit_and_ports.get("transit_rows", [])),
#     )

#     if not lane["port_of_loading"] and transit_and_ports.get("pol"):
#         lane["port_of_loading"] = transit_and_ports["pol"]
#     lane["port_of_discharge"] = transit_and_ports.get("pod", "")

#     transit_rows = transit_and_ports.get("transit_rows", [])
#     if transit_rows:
#         lane["transshipments"] = transit_rows

#     oc = transit_and_ports.get("on_carriage")
#     if oc and oc.get("place"):
#         lane["on_carriage"] = oc
#         log.info("%s block %d: On-carriage place='%s' date='%s'",
#                  oi, idx + 1, oc["place"], oc.get("date", ""))

#     # ══════════════════════════════════════════════════════════════
#     #  Destination Terminal — FIX: fallback to input value
#     # ══════════════════════════════════════════════════════════════
#     destination_terminal = ""
#     try:
#         dest_tab = page.locator("#tab-destination")
#         if dest_tab.is_visible(timeout=2000):
#             dest_tab.click()
#             page.wait_for_timeout(800)

#             # Strategy 1: .full-address-name text
#             for _dt in range(8):
#                 try:
#                     el = page.locator(".full-address-name").first
#                     if el.is_visible(timeout=1500):
#                         txt = el.inner_text(timeout=1500).strip()
#                         if txt:
#                             destination_terminal = txt
#                             break
#                 except Exception:
#                     pass
#                 page.wait_for_timeout(500)

#             # Strategy 2 (FALLBACK): read from the Terminal input/span
#             # in the PICK-UP TERMINAL section via JS
#             if not destination_terminal:
#                 destination_terminal = page.evaluate("""() => {
#                     const pane = document.querySelector('#pane-destination');
#                     if (!pane) return '';
#                     // Try .full-address-name inside pane
#                     const fa = pane.querySelector('.full-address-name');
#                     if (fa && fa.textContent.trim()) return fa.textContent.trim();
#                     // Try any input with terminal-like value inside pane
#                     const inputs = [...pane.querySelectorAll('input')]
#                         .filter(i => i.offsetParent !== null);
#                     for (const inp of inputs) {
#                         const v = (inp.value || '').trim();
#                         if (v && v !== 'No address' && v !== 'TBD' && v !== 'Start'
#                             && v !== 'Search' && v.length > 3) {
#                             return v;
#                         }
#                     }
#                     // Try spans/divs with address-like text
#                     const spans = [...pane.querySelectorAll('span, div')]
#                         .filter(s => s.childElementCount === 0 && s.offsetParent !== null);
#                     for (const s of spans) {
#                         const t = s.textContent.trim();
#                         if (t.length > 10 && (t.includes(',') || t.includes('Terminal'))) {
#                             return t;
#                         }
#                     }
#                     return '';
#                 }""") or ""

#             if destination_terminal:
#                 log.info("%s block %d: Destination terminal = '%s'",
#                          oi, idx + 1, destination_terminal[:60])
#             else:
#                 log.warning("%s block %d: Destination terminal empty after all strategies",
#                             oi, idx + 1)

#             # Return to Lane tab
#             try:
#                 lane_tab = page.locator(
#                     "#tab-lane-1, .el-tabs__item:has-text('Lane')"
#                 ).first
#                 if lane_tab.is_visible(timeout=2000):
#                     lane_tab.click()
#                     page.wait_for_timeout(600)
#             except Exception:
#                 pass
#     except Exception as e:
#         log.warning("%s: Destination terminal scrape error: %s", oi, e)

#     lane["destination_terminal"] = destination_terminal
#     return lane


# # ══════════════════════════════════════════════════════════════════════
# #  UPDATE  (v2 — terminal fix + on-carriage fix)
# # ══════════════════════════════════════════════════════════════════════

# def update_routing(page: Page, folder_name: str, routing_containers: dict) -> dict:
#     """
#     Fill routing fields. routing_containers = {"CNTR_NO": {"Departure": "...", ...}}
#     Returns {"updated": bool, "fields": set}.

#     v2 CHANGES:
#       - Terminal: proper Playwright selectors for filled vs empty state
#       - On-carriage: robust "Add" button detection + section-scoped field fill
#     """
#     updated = False
#     fields = set()

#     log.info("%s: Updating Routing — %d container(s)", folder_name, len(routing_containers))

#     # ── Open View Routing page ──
#     routing_opened = False
#     try:
#         clicked = page.evaluate("""() => {
#             const el = document.querySelector('.routing-sidebar__routing-label');
#             if (el) { el.click(); return true; }
#             const all = [...document.querySelectorAll('*')];
#             const vr = all.find(e => e.childElementCount === 0 && e.innerText?.trim() === 'View routing');
#             if (vr) { vr.click(); return true; }
#             return false;
#         }""")
#         if clicked:
#             page.wait_for_load_state("load", timeout=30000)
#             page.wait_for_timeout(3000)
#             try:
#                 page.evaluate("""() => {
#                     let style = document.getElementById('jordex-zoom-style');
#                     if (!style) {
#                         style = document.createElement('style');
#                         style.id = 'jordex-zoom-style';
#                         document.head.appendChild(style);
#                     }
#                     style.innerHTML = 'body { zoom: 1.0 !important; }';
#                 }""")
#                 page.wait_for_timeout(1000)
#             except:
#                 pass
#             routing_opened = True
#     except:
#         pass

#     if not routing_opened:
#         log.warning("%s: Could not open View Routing", folder_name)
#         return {"updated": False, "fields": set()}

#     try:
#         page.locator(".cargo-tab__block").first.wait_for(state="visible", timeout=8000)
#     except:
#         pass

#     sidebar_count = page.evaluate("""() => {
#         const c = document.querySelector('.cargo-tab__content');
#         return c ? c.querySelectorAll('.cargo-tab__block').length
#                  : document.querySelectorAll('.cargo-tab__block').length;
#     }""") or 0

#     # ── Pop __transit_ports if present (legacy format) ──
#     transit_ports = routing_containers.pop("__transit_ports", [])

#     # ══════════════════════════════════════════════════════════════
#     #  LOOP: process each container
#     # ══════════════════════════════════════════════════════════════
#     for ri, (r_cno, r_updates) in enumerate(routing_containers.items()):
#         log.info("  Routing [%s] — %s", r_cno, list(r_updates.keys()))

#         # ── Select correct sidebar block ──
#         if sidebar_count > 1:
#             matched = False
#             for sidx in range(sidebar_count):
#                 block_text = page.evaluate(f"""() => {{
#                     const c = document.querySelector('.cargo-tab__content');
#                     const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                      : document.querySelectorAll('.cargo-tab__block');
#                     return blocks[{sidx}] ? blocks[{sidx}].innerText.trim() : '';
#                 }}""") or ""
#                 if r_cno and r_cno in block_text:
#                     page.evaluate(f"""() => {{
#                         const c = document.querySelector('.cargo-tab__content');
#                         const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                          : document.querySelectorAll('.cargo-tab__block');
#                         if (blocks[{sidx}]) blocks[{sidx}].click();
#                     }}""")
#                     page.wait_for_timeout(2000)
#                     matched = True
#                     break
#             if not matched and ri < sidebar_count:
#                 page.evaluate(f"""() => {{
#                     const c = document.querySelector('.cargo-tab__content');
#                     const blocks = c ? c.querySelectorAll('.cargo-tab__block')
#                                      : document.querySelectorAll('.cargo-tab__block');
#                     if (blocks[{ri}]) blocks[{ri}].click();
#                 }}""")
#                 page.wait_for_timeout(2000)

#         # ── Ensure Lane tab is active ──
#         try:
#             lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
#             if lane_tab.is_visible(timeout=3000):
#                 lane_tab.click()
#                 page.wait_for_timeout(1500)
#         except:
#             pass

#         # ═══════════════════════════════════════════════════════
#         # 1. ORIGIN — Departure, POL, Voyage
#         # ═══════════════════════════════════════════════════════
#         dep = r_updates.get("Departure", "")
#         if dep and not is_empty_value(dep):
#             if _fill_routing_date(page, page.get_by_label("Lane").locator("#departure-end"), dep):
#                 updated = True
#                 fields.add("Departure")

#         pol = r_updates.get("Port_of_Loading", "")
#         if pol and not is_empty_value(pol):
#             if _fill_routing_port(page, page.get_by_label("Lane").locator("#portOfLoading"), pol):
#                 updated = True
#                 fields.add("Port_of_Loading")

#         voy = r_updates.get("Voyage", "")
#         if voy and not is_empty_value(voy):
#             if _fill_routing_text(page, page.get_by_label("Lane").locator("#voyage").first, voy):
#                 updated = True
#                 fields.add("Voyage")

#         # Arrival voyage (2nd/last #voyage input in transshipment DOM)
#         arrival_voy = r_updates.get("Arrival_Voyage", "")
#         if arrival_voy and not is_empty_value(arrival_voy):
#             fill_ok = page.evaluate(f"""(voy_val) => {{
#                 const allVoyage = [...document.querySelectorAll(
#                     '#voyage, input[placeholder*="Voyage"]'
#                 )].filter(i => i.offsetParent !== null);
#                 if (allVoyage.length > 1) {{
#                     const inp = allVoyage[allVoyage.length - 1];
#                     inp.focus();
#                     const setter = Object.getOwnPropertyDescriptor(
#                         window.HTMLInputElement.prototype, 'value').set;
#                     setter.call(inp, voy_val);
#                     inp.dispatchEvent(new Event('input', {{bubbles: true}}));
#                     inp.dispatchEvent(new Event('change', {{bubbles: true}}));
#                     return true;
#                 }}
#                 return false;
#             }}""", arrival_voy)
#             if fill_ok:
#                 updated = True
#                 fields.add("Arrival_Voyage")
#                 page.wait_for_timeout(300)

#         # ═══════════════════════════════════════════════════════════
#         # 1b. PRE-CARRIAGE
#         # ═══════════════════════════════════════════════════════════
#         pre_place = r_updates.get("Pre_Carriage_Place", "")
#         pre_date  = r_updates.get("Pre_Carriage_Date", "")
#         if isinstance(pre_place, dict): pre_place = pre_place.get("document_value", "")
#         if isinstance(pre_date,  dict): pre_date  = pre_date.get("document_value", "")

#         if (pre_place and not is_empty_value(pre_place)) or (pre_date and not is_empty_value(pre_date)):
#             log.info("  [PRE-CARRIAGE] place='%s' date='%s'", pre_place, pre_date)

#             def _btn_visible(text):
#                 try:
#                     return page.get_by_role("button", name=text).first.is_visible(timeout=2000)
#                 except Exception:
#                     return False

#             add_btn_visible = _btn_visible("+ Add carrier pre-carriage")
#             pre_carriage_ready = not add_btn_visible

#             if add_btn_visible:
#                 count_before = _count_search_ports(page)
#                 try:
#                     page.get_by_role("button", name="+ Add carrier pre-carriage").first.click(timeout=3000)
#                     log.info("  [PRE-CARRIAGE] Clicked Add button")
#                 except Exception as e:
#                     log.warning("  [PRE-CARRIAGE] Add button click failed: %s", e)

#                 for _pc in range(10):
#                     page.wait_for_timeout(400)
#                     if _count_search_ports(page) > count_before:
#                         pre_carriage_ready = True
#                         log.info("  [PRE-CARRIAGE] Field appeared after %d polls", _pc + 1)
#                         break
#                 if not pre_carriage_ready:
#                     log.warning("  [PRE-CARRIAGE] Section did NOT appear — skipping")

#             if pre_carriage_ready:
#                 if pre_date and not is_empty_value(pre_date):
#                     tbd_loc = page.get_by_role("textbox", name="TBD").nth(2)
#                     if _fill_routing_date(page, tbd_loc, pre_date):
#                         updated = True
#                         fields.add("Pre_Carriage_Date")

#                 if pre_place and not is_empty_value(pre_place):
#                     port_loc = page.get_by_role("textbox", name="Type to search port").first
#                     if _fill_routing_port(page, port_loc, pre_place):
#                         updated = True
#                         fields.add("Pre_Carriage_Place")

#         # ═══════════════════════════════════════════════════════
#         # 2. TRANSIT
#         # ═══════════════════════════════════════════════════════
#         ts_groups = {}
#         for key, val in r_updates.items():
#             if is_empty_value(val):
#                 continue
#             ku = key.upper()
#             if "TRANSSHIPMENT_PORT" in ku:
#                 suffix = key[len("Transshipment_Port"):].strip()
#                 ts_groups.setdefault(suffix, {})["port"] = val
#             elif "TRANSSHIPMENT_ETA" in ku:
#                 suffix = key[len("Transshipment_ETA"):].strip()
#                 ts_groups.setdefault(suffix, {})["eta"] = val
#             elif "TRANSSHIPMENT_ETD" in ku:
#                 suffix = key[len("Transshipment_ETD"):].strip()
#                 ts_groups.setdefault(suffix, {})["etd"] = val
#             elif "TRANSSHIPMENT_VOYAGE_IN" in ku:
#                 suffix = key[len("Transshipment_Voyage_In"):].strip()
#                 ts_groups.setdefault(suffix, {})["voyage_in"] = val
#             elif "TRANSSHIPMENT_VOYAGE_OUT" in ku:
#                 suffix = key[len("Transshipment_Voyage_Out"):].strip()
#                 ts_groups.setdefault(suffix, {})["voyage_out"] = val
#             elif "TRANSSHIPMENT_VOYAGE" in ku:
#                 suffix = key[len("Transshipment_Voyage"):].strip()
#                 ts_groups.setdefault(suffix, {}).setdefault("voyage_out", val)

#         if ts_groups:
#             log.info("  [TRANSIT] %d transshipment group(s): %s",
#                      len(ts_groups), list(ts_groups.keys()))

#             for suffix, ts in ts_groups.items():
#                 ts_port = ts.get("port", "")
#                 ts_eta  = ts.get("eta", "")
#                 ts_etd  = ts.get("etd", "")
#                 ts_voyage_out = ts.get("voyage_out", "")
#                 log.info("  [TRANSIT] group='%s' port='%s' eta='%s' etd='%s' voyage='%s'",
#                         suffix, ts_port, ts_eta, ts_etd, ts_voyage_out)

#                 existing_transit_count = page.evaluate("""() => {
#                     const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
#                         .filter(i => i.offsetParent !== null);
#                     return Math.max(0, portInputs.length - 2);
#                 }""") or 0

#                 log.info("  [TRANSIT] Existing transit port input(s): %d", existing_transit_count)

#                 need_add = existing_transit_count == 0

#                 if need_add:
#                     count_before = page.evaluate("""() =>
#                         [...document.querySelectorAll('input[placeholder*="search port"]')]
#                             .filter(i => i.offsetParent !== null).length
#                     """) or 0

#                     add_ok = page.evaluate("""() => {
#                         const btn = [...document.querySelectorAll('button')]
#                             .find(b => b.textContent.trim().toLowerCase().includes('transit port'));
#                         if (btn) {
#                             btn.scrollIntoView({ block: 'center' });
#                             btn.click();
#                             return true;
#                         }
#                         return false;
#                     }""")

#                     if not add_ok:
#                         log.warning("  [TRANSIT] Add Transit Port button NOT FOUND")
#                         continue

#                     log.info("  [TRANSIT] Clicked Add Transit Port")

#                     new_appeared = False
#                     for attempt in range(10):
#                         page.wait_for_timeout(500)
#                         count_after = page.evaluate("""() =>
#                             [...document.querySelectorAll('input[placeholder*="search port"]')]
#                                 .filter(i => i.offsetParent !== null).length
#                         """) or 0
#                         if count_after > count_before:
#                             new_appeared = True
#                             log.info("  [TRANSIT] New transit block appeared after %d polls", attempt + 1)
#                             break

#                     if not new_appeared:
#                         log.warning("  [TRANSIT] Transit block did NOT appear after 5s")
#                         continue

#                 # ── Locate transit div and fill ──
#                 transit_div = (
#                     page.get_by_label("Lane")
#                         .locator("div")
#                         .filter(has_text=re.compile(r"^ArrivalHarbour.*DepartureVoyage$"))
#                 )

#                 transit_div_count = transit_div.count()
#                 log.info("  [TRANSIT] Transit div candidates: %d", transit_div_count)

#                 if transit_div_count == 0:
#                     log.warning("  [TRANSIT] Transit div NOT FOUND via regex — "
#                                 "trying TRANSIT-PORT text check")
#                     has_tp = page.evaluate(
#                         "() => document.body.innerText.includes('TRANSIT-PORT')"
#                     )
#                     if not has_tp:
#                         log.warning("  [TRANSIT] No TRANSIT-PORT text on page — skipping")
#                         continue

#                     log.info("  [TRANSIT] Using DOM index fallback for fill")
#                     fill_ok = page.evaluate("""([ts_port, ts_eta, ts_etd]) => {
#                         const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
#                             .filter(i => i.offsetParent !== null);
#                         const allInputs = [...document.querySelectorAll('input.el-input__inner')]
#                             .filter(i => i.offsetParent !== null);

#                         if (portInputs.length < 3) return { ok: false, reason: 'not_enough_ports' };
#                         const transitPortEl = portInputs[portInputs.length - 2];
#                         const portIdx = allInputs.indexOf(transitPortEl);
#                         if (portIdx < 0) return { ok: false, reason: 'port_not_in_allInputs' };

#                         return {
#                             ok: true,
#                             port_idx: portIdx,
#                             eta_idx: portIdx - 1,
#                             etd_idx: portIdx + 1,
#                             voyage_idx: portIdx + 2,
#                         };
#                     }""", [ts_port, ts_eta, ts_etd]) or {}

#                     if not fill_ok.get("ok"):
#                         log.warning("  [TRANSIT] DOM index fallback failed: %s", fill_ok)
#                         continue

#                     port_idx_info = fill_ok
#                     all_inputs_loc = page.locator('input.el-input__inner').filter(visible=True)

#                     if ts_eta and not is_empty_value(ts_eta):
#                         eta_loc = all_inputs_loc.nth(port_idx_info["eta_idx"])
#                         if _fill_routing_date(page, eta_loc, ts_eta):
#                             updated = True
#                             fields.add("Transshipment_ETA")

#                     if ts_port and not is_empty_value(ts_port):
#                         transit_port_loc = all_inputs_loc.nth(port_idx_info["port_idx"])
#                         if _fill_routing_port(page, transit_port_loc, ts_port):
#                             updated = True
#                             fields.add("Transshipment_Port")

#                     if ts_etd and not is_empty_value(ts_etd):
#                         etd_loc = all_inputs_loc.nth(port_idx_info["etd_idx"])
#                         if _fill_routing_date(page, etd_loc, ts_etd):
#                             updated = True
#                             fields.add("Transshipment_ETD")

#                     if ts_voyage_out and not is_empty_value(ts_voyage_out):
#                         try:
#                             voyage_loc = all_inputs_loc.nth(port_idx_info["voyage_idx"])
#                             voyage_loc.click(timeout=3000)
#                             page.wait_for_timeout(300)
#                             voyage_loc.fill("")
#                             voyage_loc.fill(ts_voyage_out)
#                             page.wait_for_timeout(300)
#                             updated = True
#                             fields.add("Transshipment_Voyage")
#                             log.info("  [TRANSIT] Voyage = '%s' (DOM fallback)", ts_voyage_out)
#                         except Exception as e:
#                             log.warning("  [TRANSIT] Voyage fill FAILED (DOM fallback): %s", e)

#                     continue  # skip transit_div path

#                 # ── Transit div found — use it for scoped fills ──
#                 if transit_div_count > 1:
#                     target_div = transit_div.nth(transit_div_count - 1)
#                 else:
#                     target_div = transit_div.first

#                 try:
#                     target_div.wait_for(state="visible", timeout=5000)
#                 except Exception:
#                     log.warning("  [TRANSIT] Transit div not visible after wait")
#                     continue

#                 if ts_eta and not is_empty_value(ts_eta):
#                     ok = _fill_routing_date(
#                         page, target_div.get_by_placeholder("TBD").first, ts_eta)
#                     if ok:
#                         updated = True; fields.add("Transshipment_ETA")
#                         log.info("  [TRANSIT] ETA = '%s'", ts_eta)
#                     else:
#                         log.warning("  [TRANSIT] ETA fill FAILED for '%s'", ts_eta)

#                 if ts_port and not is_empty_value(ts_port):
#                     ok = _fill_routing_port(
#                         page, target_div.get_by_placeholder("Type to search port"), ts_port)
#                     if ok:
#                         updated = True; fields.add("Transshipment_Port")
#                         log.info("  [TRANSIT] Port = '%s'", ts_port)
#                     else:
#                         log.warning("  [TRANSIT] Port fill FAILED for '%s'", ts_port)

#                 if ts_etd and not is_empty_value(ts_etd):
#                     ok = _fill_routing_date(
#                         page, target_div.get_by_placeholder("TBD").nth(1), ts_etd)
#                     if ok:
#                         updated = True; fields.add("Transshipment_ETD")
#                         log.info("  [TRANSIT] ETD = '%s'", ts_etd)
#                     else:
#                         log.warning("  [TRANSIT] ETD fill FAILED for '%s'", ts_etd)

#                 if ts_voyage_out and not is_empty_value(ts_voyage_out):
#                     try:
#                         voyage_filled = False
#                         try:
#                             voy_loc = target_div.get_by_placeholder("Voyage")
#                             if voy_loc.count() > 0:
#                                 voy_loc.first.click(timeout=3000)
#                                 page.wait_for_timeout(300)
#                                 voy_loc.first.fill("")
#                                 voy_loc.first.fill(ts_voyage_out)
#                                 page.wait_for_timeout(300)
#                                 voyage_filled = True
#                         except Exception:
#                             pass

#                         if not voyage_filled:
#                             try:
#                                 inputs_in_div = target_div.locator("input.el-input__inner")
#                                 ic = inputs_in_div.count()
#                                 if ic >= 4:
#                                     voy_el = inputs_in_div.nth(ic - 1)
#                                     voy_el.click(timeout=3000)
#                                     page.wait_for_timeout(300)
#                                     voy_el.fill("")
#                                     voy_el.fill(ts_voyage_out)
#                                     page.wait_for_timeout(300)
#                                     voyage_filled = True
#                             except Exception:
#                                 pass

#                         if not voyage_filled:
#                             voyage_filled = page.evaluate("""(voyVal) => {
#                                 const portInputs = [...document.querySelectorAll(
#                                     'input[placeholder*="search port"]'
#                                 )].filter(i => i.offsetParent !== null);
#                                 const allInputs = [...document.querySelectorAll(
#                                     'input.el-input__inner'
#                                 )].filter(i => i.offsetParent !== null);
#                                 if (portInputs.length < 3) return false;
#                                 const tp = portInputs[portInputs.length - 2];
#                                 const pIdx = allInputs.indexOf(tp);
#                                 if (pIdx < 0 || pIdx + 2 >= allInputs.length) return false;
#                                 const voyInput = allInputs[pIdx + 2];
#                                 const setter = Object.getOwnPropertyDescriptor(
#                                     window.HTMLInputElement.prototype, 'value').set;
#                                 setter.call(voyInput, voyVal);
#                                 voyInput.dispatchEvent(new Event('input', {bubbles: true}));
#                                 voyInput.dispatchEvent(new Event('change', {bubbles: true}));
#                                 return true;
#                             }""", ts_voyage_out)

#                         if voyage_filled:
#                             updated = True; fields.add("Transshipment_Voyage")
#                             log.info("  [TRANSIT] Voyage = '%s'", ts_voyage_out)
#                         else:
#                             log.warning("  [TRANSIT] Voyage fill FAILED for '%s'", ts_voyage_out)
#                     except Exception as e:
#                         log.warning("  [TRANSIT] Voyage fill error: %s", e)

#         else:
#             log.info("  [TRANSIT] No transshipment groups — skipping")

#         # ═══════════════════════════════════════════════════════
#         # 3. DESTINATION — Arrival date, POD
#         # ═══════════════════════════════════════════════════════
#         arr = r_updates.get("Arrival", "")
#         if arr and not is_empty_value(arr):
#             target_loc = page.get_by_label("Lane").locator("#arrival-start")
#             if _fill_routing_date(page, target_loc, arr):
#                 updated = True
#                 fields.add("Arrival")

#         pod = r_updates.get("Port_of_Discharge", "")
#         if pod and not is_empty_value(pod):
#             total_port_inputs = page.evaluate("""() =>
#                 [...document.querySelectorAll('input[placeholder*="search port"]')]
#                     .filter(i => i.offsetParent !== null).length
#             """) or 1
#             has_oc = page.evaluate(
#                 "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
#             )
#             has_pc = page.evaluate(
#                 "() => (document.body.innerText || '').includes('Place of receipt')"
#             )

#             pod_nth = total_port_inputs - 1
#             if has_oc:
#                 pod_nth = total_port_inputs - 2

#             log.info("  POD: total_ports=%d has_oc=%s has_pc=%s → nth=%d",
#                      total_port_inputs, has_oc, has_pc, pod_nth)

#             if pod_nth >= 0:
#                 if _fill_routing_port(
#                     page,
#                     page.get_by_role("textbox", name="Type to search port").nth(pod_nth),
#                     pod,
#                 ):
#                     updated = True
#                     fields.add("Port_of_Discharge")

#         # ═══════════════════════════════════════════════════════════
#         # 3b. DESTINATION TERMINAL — FIX: correct selectors per state
#         # ═══════════════════════════════════════════════════════════
#         term = r_updates.get("Destination_Terminal", "")
#         if term and not is_empty_value(term):
#             try:
#                 # Switch to Destination sub-tab
#                 dest_tab_clicked = False
#                 try:
#                     dt = page.locator("#tab-destination")
#                     if dt.is_visible(timeout=2000):
#                         dt.click()
#                         dest_tab_clicked = True
#                 except Exception:
#                     pass
#                 if not dest_tab_clicked:
#                     try:
#                         page.get_by_text("Destination").first.click()
#                         dest_tab_clicked = True
#                     except Exception:
#                         pass

#                 page.wait_for_timeout(1000)

#                 # ── Read existing terminal value ──
#                 existing_terminal = ""
#                 try:
#                     el = page.locator("#pane-destination .full-address-name").first
#                     if el.is_visible(timeout=2000):
#                         existing_terminal = el.inner_text(timeout=1500).strip()
#                 except Exception:
#                     pass

#                 log.info("  Terminal: existing='%s' new='%s'",
#                          existing_terminal[:50] if existing_terminal else "(empty)", term[:50])

#                 # ══════════════════════════════════════════════════
#                 #  FIX: Use correct Playwright selectors from recording
#                 #
#                 #  CASE 1 (terminal FILLED):
#                 #    The terminal row shows: [address text] [...] [book] [edit] [delete]
#                 #    Address book = get_by_label("Destination")
#                 #      .locator("div")
#                 #      .filter(has_text=re.compile(r"^<full address text>$"))
#                 #      .get_by_role("button").nth(1)
#                 #
#                 #  CASE 2 (terminal EMPTY / "No address"):
#                 #    The PICK-UP TERMINAL row shows: [TBD] [No address] [book] [+]
#                 #    Address book = locator("div")
#                 #      .filter(has_text=re.compile(
#                 #        r"^Planned dateActual dateTerminalNo addressAddressReference$"))
#                 #      .get_by_role("button").first
#                 # ══════════════════════════════════════════════════
#                 addr_clicked = False

#                 if existing_terminal:
#                     # CASE 1: Terminal has value → nth(1) button on the address row
#                     log.info("  Terminal FILLED — using nth(1) selector")
#                     try:
#                         # Escape regex special chars in the terminal text
#                         escaped_term = re.escape(existing_terminal)
#                         addr_btn = (
#                             page.get_by_label("Destination")
#                                 .locator("div")
#                                 .filter(has_text=re.compile(rf"^{escaped_term}$"))
#                                 .get_by_role("button")
#                                 .nth(1)
#                         )
#                         if addr_btn.is_visible(timeout=3000):
#                             addr_btn.click(timeout=3000)
#                             addr_clicked = True
#                             log.info("  Terminal address book clicked (filled state, nth(1))")
#                     except Exception as e:
#                         log.warning("  Terminal nth(1) selector failed: %s", e)

#                     # Fallback for filled state: try close + reopen via empty-state selector
#                     if not addr_clicked:
#                         log.info("  Terminal nth(1) failed — trying close then empty-state path")
#                         try:
#                             # Click Close button to clear terminal, then use empty-state
#                             close_btn = page.get_by_role("button", name="Close")
#                             if close_btn.is_visible(timeout=2000):
#                                 close_btn.click(timeout=2000)
#                                 page.wait_for_timeout(800)
#                                 existing_terminal = ""  # Now it's empty
#                         except Exception:
#                             pass

#                 if not addr_clicked:
#                     # CASE 2: Terminal empty → .first button on the pick-up terminal row
#                     log.info("  Terminal EMPTY — using .first selector")
#                     try:
#                         addr_btn = (
#                             page.locator("div")
#                                 .filter(has_text=re.compile(
#                                     r"^Planned dateActual dateTerminalNo addressAddressReference$"
#                                 ))
#                                 .get_by_role("button")
#                                 .first
#                         )
#                         if addr_btn.is_visible(timeout=3000):
#                             addr_btn.click(timeout=3000)
#                             addr_clicked = True
#                             log.info("  Terminal address book clicked (empty state, .first)")
#                     except Exception as e:
#                         log.warning("  Terminal .first selector failed: %s", e)

#                 # Final fallback: CSS-scoped inside #pane-destination
#                 if not addr_clicked:
#                     log.info("  Terminal: trying CSS fallback")
#                     try:
#                         page.locator(
#                             "#pane-destination .address-select-body--select "
#                             ".address-select__toolbar .address-select-toolbar button"
#                         ).first.click(timeout=3000)
#                         addr_clicked = True
#                     except Exception as e:
#                         log.warning("  Terminal address book button not found (all strategies): %s", e)

#                 if addr_clicked:
#                     page.wait_for_timeout(2000)

#                     # ── Search in the dialog ──
#                     search_box = page.get_by_role("textbox", name="Search")
#                     search_box.click()
#                     search_box.fill("")
#                     search_box.fill(term)
#                     page.wait_for_timeout(2000)

#                     # ── Select matching row (scoped to visible dialog) ──
#                     dialog_rows = page.evaluate("""(target) => {
#                         const dialogs = [...document.querySelectorAll('.el-dialog, .el-dialog__wrapper')]
#                             .filter(d => d.offsetParent !== null || d.style.display !== 'none');
#                         for (const dialog of dialogs) {
#                             const rows = [...dialog.querySelectorAll('table tbody tr, .el-table__body tr')];
#                             for (let i = 0; i < rows.length; i++) {
#                                 const cells = rows[i].querySelectorAll('td');
#                                 const name = (cells[0]?.innerText || '').trim().toLowerCase();
#                                 if (name.includes(target) || target.includes(name)) {
#                                     rows[i].click();
#                                     return { matched: true, row: i, name: name };
#                                 }
#                             }
#                             if (rows.length > 0) {
#                                 rows[0].click();
#                                 return { matched: false, row: 0, name: (rows[0].querySelector('td')?.innerText || '').trim() };
#                             }
#                         }
#                         return { matched: false, row: -1, name: '' };
#                     }""", term.lower().strip()) or {}

#                     log.info("  Terminal search result: %s", dialog_rows)
#                     page.wait_for_timeout(1500)
#                     updated = True
#                     fields.add("Destination_Terminal")

#             except Exception as e:
#                 log.warning("  Terminal update error: %s", e)
#                 try:
#                     page.keyboard.press("Escape")
#                     page.wait_for_timeout(400)
#                 except Exception:
#                     pass

#             # Return to Lane tab
#             try:
#                 lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
#                 if lane_tab.is_visible(timeout=2000):
#                     lane_tab.click()
#                     page.wait_for_timeout(800)
#             except Exception:
#                 pass

#         # ═══════════════════════════════════════════════════════════
#         # 4. ON-CARRIAGE — FIX: robust button + section-scoped fill
#         # ═══════════════════════════════════════════════════════════
#         oc_place = r_updates.get("Carrier_On_Carriage_Place", "")
#         oc_date  = r_updates.get("Carrier_On_Carriage_Date", "")
#         if isinstance(oc_place, dict): oc_place = oc_place.get("document_value", "")
#         if isinstance(oc_date,  dict): oc_date  = oc_date.get("document_value", "")

#         if (oc_place and not is_empty_value(oc_place)) or (oc_date and not is_empty_value(oc_date)):
#             log.info("  [ON-CARRIAGE] place='%s' date='%s'", oc_place, oc_date)

#             # ── FIX: Check if section already exists by looking for
#             #    "CARRIER ON-CARRIAGE" text on the page ──
#             has_oc_section = page.evaluate(
#                 "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
#             )

#             # Also check if button is visible (separate check)
#             add_btn_found = False
#             try:
#                 # Strategy 1: exact role match
#                 btn = page.get_by_role("button", name="+ Add carrier on-carriage").first
#                 add_btn_found = btn.is_visible(timeout=2000)
#             except Exception:
#                 pass

#             if not add_btn_found:
#                 try:
#                     # Strategy 2: text-based locator (handles "+" edge cases)
#                     btn = page.locator("button:has-text('Add carrier on-carriage')").first
#                     add_btn_found = btn.is_visible(timeout=2000)
#                 except Exception:
#                     pass

#             on_carriage_ready = has_oc_section and not add_btn_found

#             if add_btn_found:
#                 log.info("  [ON-CARRIAGE] Add button visible — clicking...")
#                 count_before = _count_search_ports(page)
#                 tbd_before = page.locator('input[placeholder="TBD"]').filter(visible=True).count()

#                 click_ok = False
#                 try:
#                     page.get_by_role("button", name="+ Add carrier on-carriage").first.click(timeout=3000)
#                     click_ok = True
#                 except Exception:
#                     try:
#                         page.locator("button:has-text('Add carrier on-carriage')").first.click(timeout=3000)
#                         click_ok = True
#                     except Exception as e:
#                         log.warning("  [ON-CARRIAGE] Add button click failed: %s", e)

#                 if click_ok:
#                     log.info("  [ON-CARRIAGE] Clicked Add button")

#                     # Poll for the section to appear:
#                     # check for "CARRIER ON-CARRIAGE" text AND new port input
#                     for _w in range(15):
#                         page.wait_for_timeout(400)
#                         new_section = page.evaluate(
#                             "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
#                         )
#                         new_ports = _count_search_ports(page) > count_before
#                         if new_section and new_ports:
#                             on_carriage_ready = True
#                             log.info("  [ON-CARRIAGE] Section appeared after %d polls", _w + 1)
#                             break
#                     if not on_carriage_ready:
#                         log.warning("  [ON-CARRIAGE] Section did NOT appear after 6s — skipping")

#             elif not has_oc_section:
#                 log.warning("  [ON-CARRIAGE] No section and no Add button — cannot proceed")

#             if on_carriage_ready:
#                 page.wait_for_timeout(500)

#                 # ── Count current inputs to determine correct nth indices ──
#                 total_ports = _count_search_ports(page)
#                 total_tbds = page.locator('input[placeholder="TBD"]').filter(visible=True).count()

#                 log.info("  [ON-CARRIAGE] Ready: total_ports=%d total_tbds=%d",
#                          total_ports, total_tbds)

#                 # ── FIX: Place = LAST "Type to search port" input ──
#                 # From recording: get_by_role("textbox", name="Type to search port").nth(2)
#                 # But nth depends on pre-carriage + transit. Last port input = on-carriage.
#                 if oc_place and not is_empty_value(oc_place):
#                     oc_port_nth = total_ports - 1
#                     log.info("  [ON-CARRIAGE] Place port nth=%d", oc_port_nth)
#                     port_loc = page.get_by_role("textbox", name="Type to search port").nth(oc_port_nth)
#                     if _fill_routing_port(page, port_loc, oc_place):
#                         updated = True
#                         fields.add("Carrier_On_Carriage_Place")
#                         log.info("  [ON-CARRIAGE] Place = '%s'", oc_place)
#                     else:
#                         log.warning("  [ON-CARRIAGE] Place fill FAILED for '%s'", oc_place)

#                 # ── FIX: Date = LAST TBD input ──
#                 # From recording: get_by_role("textbox", name="TBD").nth(3)
#                 # But nth depends on other sections. Last TBD = on-carriage arrival.
#                 if oc_date and not is_empty_value(oc_date):
#                     # Re-count TBDs (port fill may have changed DOM)
#                     total_tbds = page.locator('input[placeholder="TBD"]').filter(visible=True).count()
#                     oc_tbd_nth = total_tbds - 1
#                     log.info("  [ON-CARRIAGE] Date TBD nth=%d", oc_tbd_nth)
#                     tbd_loc = page.get_by_role("textbox", name="TBD").nth(oc_tbd_nth)
#                     if _fill_routing_date(page, tbd_loc, oc_date):
#                         updated = True
#                         fields.add("Carrier_On_Carriage_Date")
#                         log.info("  [ON-CARRIAGE] Date = '%s'", oc_date)
#                     else:
#                         log.warning("  [ON-CARRIAGE] Date fill FAILED for '%s'", oc_date)

#     # ═══════════════════════════════════════════════════════
#     # SAVE
#     # ═══════════════════════════════════════════════════════
#     try:
#         save_btn = page.locator("button:has-text('Save'):visible").first
#         if save_btn.is_visible(timeout=5000):
#             save_btn.click()
#             page.wait_for_timeout(2500)
#             try:
#                 ok = page.locator("button:has-text('OK'):visible").first
#                 if ok.is_visible(timeout=2000):
#                     ok.click()
#             except:
#                 pass
#         else:
#             click_save(page)
#     except:
#         click_save(page)

#     _go_back_from_routing(page, folder_name)
#     return {"updated": updated, "fields": fields}

"""
jordex/tabs/routing.py — Routing: scrape, fill dates/ports/transit, update
===========================================================================
Includes Bug 5 fix: when port field has existing value, picks 2nd dropdown option.
Includes scrape fix: correct positional port reading + transit row scraping.

CHANGES (v2):
  - Terminal address book: proper selectors for filled vs empty state
  - On-carriage: robust button click + scoped field fill
  - Scrape: only first container (all share same routing), terminal fallback
  - LCL detection helper for scraper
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


def _count_search_ports(page: Page) -> int:
    """Count visible 'Type to search port' inputs currently on the page."""
    return page.evaluate("""() =>
        [...document.querySelectorAll('input[placeholder*="search port"]')]
            .filter(i => i.offsetParent !== null).length
    """) or 0


def _click_add_button(page: Page, button_text: str, timeout: int = 3000) -> bool:
    """Click a '+ Add ...' button matched by visible text. Returns True if clicked."""
    try:
        btn = page.locator(f"button:has-text('{button_text}')").first
        if btn.is_visible(timeout=timeout):
            btn.scroll_into_view_if_needed(timeout=timeout)
            btn.click(timeout=timeout)
            return True
    except Exception as e:
        log.warning("_click_add_button('%s') failed: %s", button_text, e)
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
#  SCRAPE  (v2 — single-container optimization + terminal fallback)
# ══════════════════════════════════════════════════════════════════════

def scrape_routing_data(page: Page, oi: str) -> dict:
    """Read-only scrape of View Routing page. Returns to OI detail when done.

    v2 CHANGES:
      - Only scrapes full routing (dates, ports, transit, terminal) from
        FIRST container block. All containers share the same routing.
      - Subsequent blocks: only reads sidebar text for container_no/type,
        copies lane data from first block.
      - Terminal scrape: fallback to input value if .full-address-name empty.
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
    #  SINGLE reference lane — scraped from first block only
    # ══════════════════════════════════════════════════════════════
    first_lane = None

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
                page.wait_for_timeout(1500)

            # ════════════════════════════════════════════════════
            #  FULL SCRAPE only for idx == 0
            # ════════════════════════════════════════════════════
            if idx == 0:
                lane = _scrape_lane_full(page, oi, idx)
                first_lane = lane
            else:
                # Reuse first container's routing data
                lane = dict(first_lane)
                # Deep-copy nested dicts
                if "pre_carriage" in first_lane:
                    lane["pre_carriage"] = dict(first_lane["pre_carriage"])
                if "transshipments" in first_lane:
                    lane["transshipments"] = [dict(t) for t in first_lane["transshipments"]]
                if "on_carriage" in first_lane:
                    lane["on_carriage"] = dict(first_lane["on_carriage"])
                log.info("OI %s block %d: Reusing lane from block 1 (same routing)",
                         oi, idx + 1)

            # ══════════════════════════════════════════════════════
            #  Parse sidebar block text for container_no / type
            #  (always done per block — this is the only unique data)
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


def _scrape_lane_full(page: Page, oi: str, idx: int) -> dict:
    """
    Full routing scrape for a single container block.
    Reads dates, ports, transit, pre/on-carriage, and destination terminal.
    Extracted from scrape_routing_data to keep the main function clean.
    """
    # ── Click Lane tab ──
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

    # ── Read ALL lane fields via SINGLE JS eval ──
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

    # ── Pre-carriage ──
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

    # ── Transit + ports (POL, POD, on-carriage) ──
    transit_and_ports = page.evaluate("""() => {
        const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
            .filter(i => i.offsetParent !== null);
        const allInputs = [...document.querySelectorAll('input.el-input__inner')]
            .filter(i => i.offsetParent !== null);

        const bodyText = document.body.innerText || '';
        const hasOnCarriage = bodyText.includes('CARRIER ON-CARRIAGE');
        const hasPreCarriage = bodyText.includes('Place of receipt');

        const polIdx = hasPreCarriage ? 1 : 0;
        const podIdx = hasOnCarriage
            ? portInputs.length - 2
            : portInputs.length - 1;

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

        let onCarriage = null;
        if (hasOnCarriage && portInputs.length > podIdx + 1) {
            const ocPortEl = portInputs[portInputs.length - 1];
            const ocPlace = (ocPortEl.value || '').trim();
            const ocPortGlobalIdx = allInputs.indexOf(ocPortEl);
            const ocDate = (ocPortGlobalIdx > 0 && allInputs[ocPortGlobalIdx - 1])
                ? (allInputs[ocPortGlobalIdx - 1].value || '').trim() : '';
            onCarriage = { place: ocPlace, date: ocDate };
        }

        let preCarriagePlace = '';
        if (hasPreCarriage && polIdx > 0) {
            preCarriagePlace = (portInputs[0].value || '').trim();
        }

        return {
            pol, pod, transit_rows: transits,
            on_carriage: onCarriage,
            pre_carriage_place: preCarriagePlace,
            has_on_carriage: hasOnCarriage,
            has_pre_carriage: hasPreCarriage,
            total_port_inputs: portInputs.length,
            pol_idx: polIdx, pod_idx: podIdx,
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

    if not lane["port_of_loading"] and transit_and_ports.get("pol"):
        lane["port_of_loading"] = transit_and_ports["pol"]
    lane["port_of_discharge"] = transit_and_ports.get("pod", "")

    transit_rows = transit_and_ports.get("transit_rows", [])
    if transit_rows:
        lane["transshipments"] = transit_rows

    oc = transit_and_ports.get("on_carriage")
    if oc and oc.get("place"):
        lane["on_carriage"] = oc
        log.info("%s block %d: On-carriage place='%s' date='%s'",
                 oi, idx + 1, oc["place"], oc.get("date", ""))

    # ══════════════════════════════════════════════════════════════
    #  Destination Terminal — FIX: fallback to input value
    # ══════════════════════════════════════════════════════════════
    destination_terminal = ""
    try:
        dest_tab = page.locator("#tab-destination")
        if dest_tab.is_visible(timeout=2000):
            dest_tab.click()
            page.wait_for_timeout(800)

            # Strategy 1: .full-address-name text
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

            # Strategy 2 (FALLBACK): read from the Terminal input/span
            # in the PICK-UP TERMINAL section via JS
            if not destination_terminal:
                destination_terminal = page.evaluate("""() => {
                    const pane = document.querySelector('#pane-destination');
                    if (!pane) return '';
                    // Try .full-address-name inside pane
                    const fa = pane.querySelector('.full-address-name');
                    if (fa && fa.textContent.trim()) return fa.textContent.trim();
                    // Try any input with terminal-like value inside pane
                    const inputs = [...pane.querySelectorAll('input')]
                        .filter(i => i.offsetParent !== null);
                    for (const inp of inputs) {
                        const v = (inp.value || '').trim();
                        if (v && v !== 'No address' && v !== 'TBD' && v !== 'Start'
                            && v !== 'Search' && v.length > 3) {
                            return v;
                        }
                    }
                    // Try spans/divs with address-like text
                    const spans = [...pane.querySelectorAll('span, div')]
                        .filter(s => s.childElementCount === 0 && s.offsetParent !== null);
                    for (const s of spans) {
                        const t = s.textContent.trim();
                        if (t.length > 10 && (t.includes(',') || t.includes('Terminal'))) {
                            return t;
                        }
                    }
                    return '';
                }""") or ""

            if destination_terminal:
                log.info("%s block %d: Destination terminal = '%s'",
                         oi, idx + 1, destination_terminal[:60])
            else:
                log.warning("%s block %d: Destination terminal empty after all strategies",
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
    return lane


# ══════════════════════════════════════════════════════════════════════
#  UPDATE  (v2 — terminal fix + on-carriage fix)
# ══════════════════════════════════════════════════════════════════════

def update_routing(page: Page, folder_name: str, routing_containers: dict) -> dict:
    """
    Fill routing fields. routing_containers = {"CNTR_NO": {"Departure": "...", ...}}
    Returns {"updated": bool, "fields": set}.

    v2 CHANGES:
      - Terminal: proper Playwright selectors for filled vs empty state
      - On-carriage: robust "Add" button detection + section-scoped field fill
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

        # ═══════════════════════════════════════════════════════════
        # 1b. PRE-CARRIAGE
        # ═══════════════════════════════════════════════════════════
        pre_place = r_updates.get("Pre_Carriage_Place", "")
        pre_date  = r_updates.get("Pre_Carriage_Date", "")
        if isinstance(pre_place, dict): pre_place = pre_place.get("document_value", "")
        if isinstance(pre_date,  dict): pre_date  = pre_date.get("document_value", "")

        if (pre_place and not is_empty_value(pre_place)) or (pre_date and not is_empty_value(pre_date)):
            log.info("  [PRE-CARRIAGE] place='%s' date='%s'", pre_place, pre_date)

            def _btn_visible(text):
                try:
                    return page.get_by_role("button", name=text).first.is_visible(timeout=2000)
                except Exception:
                    return False

            add_btn_visible = _btn_visible("+ Add carrier pre-carriage")
            pre_carriage_ready = not add_btn_visible

            if add_btn_visible:
                count_before = _count_search_ports(page)
                try:
                    page.get_by_role("button", name="+ Add carrier pre-carriage").first.click(timeout=3000)
                    log.info("  [PRE-CARRIAGE] Clicked Add button")
                except Exception as e:
                    log.warning("  [PRE-CARRIAGE] Add button click failed: %s", e)

                for _pc in range(10):
                    page.wait_for_timeout(400)
                    if _count_search_ports(page) > count_before:
                        pre_carriage_ready = True
                        log.info("  [PRE-CARRIAGE] Field appeared after %d polls", _pc + 1)
                        break
                if not pre_carriage_ready:
                    log.warning("  [PRE-CARRIAGE] Section did NOT appear — skipping")

            if pre_carriage_ready:
                if pre_date and not is_empty_value(pre_date):
                    tbd_loc = page.get_by_role("textbox", name="TBD").nth(2)
                    if _fill_routing_date(page, tbd_loc, pre_date):
                        updated = True
                        fields.add("Pre_Carriage_Date")

                if pre_place and not is_empty_value(pre_place):
                    port_loc = page.get_by_role("textbox", name="Type to search port").first
                    if _fill_routing_port(page, port_loc, pre_place):
                        updated = True
                        fields.add("Pre_Carriage_Place")

        # ═══════════════════════════════════════════════════════
        # 2. TRANSIT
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

                existing_transit_count = page.evaluate("""() => {
                    const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                        .filter(i => i.offsetParent !== null);
                    return Math.max(0, portInputs.length - 2);
                }""") or 0

                log.info("  [TRANSIT] Existing transit port input(s): %d", existing_transit_count)

                need_add = existing_transit_count == 0

                if need_add:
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

                # ── Locate transit div and fill ──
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
                    has_tp = page.evaluate(
                        "() => document.body.innerText.includes('TRANSIT-PORT')"
                    )
                    if not has_tp:
                        log.warning("  [TRANSIT] No TRANSIT-PORT text on page — skipping")
                        continue

                    log.info("  [TRANSIT] Using DOM index fallback for fill")
                    fill_ok = page.evaluate("""([ts_port, ts_eta, ts_etd]) => {
                        const portInputs = [...document.querySelectorAll('input[placeholder*="search port"]')]
                            .filter(i => i.offsetParent !== null);
                        const allInputs = [...document.querySelectorAll('input.el-input__inner')]
                            .filter(i => i.offsetParent !== null);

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
                            log.info("  [TRANSIT] Voyage = '%s' (DOM fallback)", ts_voyage_out)
                        except Exception as e:
                            log.warning("  [TRANSIT] Voyage fill FAILED (DOM fallback): %s", e)

                    continue  # skip transit_div path

                # ── Transit div found — use it for scoped fills ──
                if transit_div_count > 1:
                    target_div = transit_div.nth(transit_div_count - 1)
                else:
                    target_div = transit_div.first

                try:
                    target_div.wait_for(state="visible", timeout=5000)
                except Exception:
                    log.warning("  [TRANSIT] Transit div not visible after wait")
                    continue

                if ts_eta and not is_empty_value(ts_eta):
                    ok = _fill_routing_date(
                        page, target_div.get_by_placeholder("TBD").first, ts_eta)
                    if ok:
                        updated = True; fields.add("Transshipment_ETA")
                        log.info("  [TRANSIT] ETA = '%s'", ts_eta)
                    else:
                        log.warning("  [TRANSIT] ETA fill FAILED for '%s'", ts_eta)

                if ts_port and not is_empty_value(ts_port):
                    ok = _fill_routing_port(
                        page, target_div.get_by_placeholder("Type to search port"), ts_port)
                    if ok:
                        updated = True; fields.add("Transshipment_Port")
                        log.info("  [TRANSIT] Port = '%s'", ts_port)
                    else:
                        log.warning("  [TRANSIT] Port fill FAILED for '%s'", ts_port)

                if ts_etd and not is_empty_value(ts_etd):
                    ok = _fill_routing_date(
                        page, target_div.get_by_placeholder("TBD").nth(1), ts_etd)
                    if ok:
                        updated = True; fields.add("Transshipment_ETD")
                        log.info("  [TRANSIT] ETD = '%s'", ts_etd)
                    else:
                        log.warning("  [TRANSIT] ETD fill FAILED for '%s'", ts_etd)

                if ts_voyage_out and not is_empty_value(ts_voyage_out):
                    try:
                        voyage_filled = False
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
                            updated = True; fields.add("Transshipment_Voyage")
                            log.info("  [TRANSIT] Voyage = '%s'", ts_voyage_out)
                        else:
                            log.warning("  [TRANSIT] Voyage fill FAILED for '%s'", ts_voyage_out)
                    except Exception as e:
                        log.warning("  [TRANSIT] Voyage fill error: %s", e)

        else:
            log.info("  [TRANSIT] No transshipment groups — skipping")

        # ═══════════════════════════════════════════════════════
        # 3. DESTINATION — Arrival date, POD
        # ═══════════════════════════════════════════════════════
        arr = r_updates.get("Arrival", "")
        if arr and not is_empty_value(arr):
            target_loc = page.get_by_label("Lane").locator("#arrival-start")
            if _fill_routing_date(page, target_loc, arr):
                updated = True
                fields.add("Arrival")

        pod = r_updates.get("Port_of_Discharge", "")
        if pod and not is_empty_value(pod):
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

        # ═══════════════════════════════════════════════════════════
        # 3b. DESTINATION TERMINAL — FIX: correct selectors per state
        # ═══════════════════════════════════════════════════════════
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

                # ── Read existing terminal value ──
                existing_terminal = ""
                try:
                    el = page.locator("#pane-destination .full-address-name").first
                    if el.is_visible(timeout=2000):
                        existing_terminal = el.inner_text(timeout=1500).strip()
                except Exception:
                    pass

                log.info("  Terminal: existing='%s' new='%s'",
                         existing_terminal[:50] if existing_terminal else "(empty)", term[:50])

                # ══════════════════════════════════════════════════
                #  FIX: Use correct Playwright selectors from recording
                #
                #  CASE 1 (terminal FILLED):
                #    The terminal row shows: [address text] [...] [book] [edit] [delete]
                #    Address book = get_by_label("Destination")
                #      .locator("div")
                #      .filter(has_text=re.compile(r"^<full address text>$"))
                #      .get_by_role("button").nth(1)
                #
                #  CASE 2 (terminal EMPTY / "No address"):
                #    The PICK-UP TERMINAL row shows: [TBD] [No address] [book] [+]
                #    Address book = locator("div")
                #      .filter(has_text=re.compile(
                #        r"^Planned dateActual dateTerminalNo addressAddressReference$"))
                #      .get_by_role("button").first
                # ══════════════════════════════════════════════════
                addr_clicked = False

                if existing_terminal:
                    # CASE 1: Terminal has value → nth(1) button on the address row
                    log.info("  Terminal FILLED — using nth(1) selector")
                    try:
                        # Escape regex special chars in the terminal text
                        escaped_term = re.escape(existing_terminal)
                        addr_btn = (
                            page.get_by_label("Destination")
                                .locator("div")
                                .filter(has_text=re.compile(rf"^{escaped_term}$"))
                                .get_by_role("button")
                                .nth(1)
                        )
                        if addr_btn.is_visible(timeout=3000):
                            addr_btn.click(timeout=3000)
                            addr_clicked = True
                            log.info("  Terminal address book clicked (filled state, nth(1))")
                    except Exception as e:
                        log.warning("  Terminal nth(1) selector failed: %s", e)

                    # Fallback for filled state: try close + reopen via empty-state selector
                    if not addr_clicked:
                        log.info("  Terminal nth(1) failed — trying close then empty-state path")
                        try:
                            # Click Close button to clear terminal, then use empty-state
                            close_btn = page.get_by_role("button", name="Close")
                            if close_btn.is_visible(timeout=2000):
                                close_btn.click(timeout=2000)
                                page.wait_for_timeout(800)
                                existing_terminal = ""  # Now it's empty
                        except Exception:
                            pass

                if not addr_clicked:
                    # CASE 2: Terminal empty → .first button on the pick-up terminal row
                    log.info("  Terminal EMPTY — using .first selector")
                    try:
                        addr_btn = (
                            page.locator("div")
                                .filter(has_text=re.compile(
                                    r"^Planned dateActual dateTerminalNo addressAddressReference$"
                                ))
                                .get_by_role("button")
                                .first
                        )
                        if addr_btn.is_visible(timeout=3000):
                            addr_btn.click(timeout=3000)
                            addr_clicked = True
                            log.info("  Terminal address book clicked (empty state, .first)")
                    except Exception as e:
                        log.warning("  Terminal .first selector failed: %s", e)

                # Final fallback: CSS-scoped inside #pane-destination
                if not addr_clicked:
                    log.info("  Terminal: trying CSS fallback")
                    try:
                        page.locator(
                            "#pane-destination .address-select-body--select "
                            ".address-select__toolbar .address-select-toolbar button"
                        ).first.click(timeout=3000)
                        addr_clicked = True
                    except Exception as e:
                        log.warning("  Terminal address book button not found (all strategies): %s", e)

                if addr_clicked:
                    page.wait_for_timeout(2000)

                    # ── Search in the dialog (SCOPED to avoid matching port inputs) ──
                    # From recording: get_by_role("dialog", name="Select address")
                    dialog = page.get_by_role("dialog", name="Select address")
                    try:
                        dialog.wait_for(state="visible", timeout=5000)
                    except Exception:
                        log.warning("  Terminal: 'Select address' dialog not visible")

                    # Find search box INSIDE the dialog only
                    search_box = dialog.get_by_role("textbox", name="Search")
                    search_box.click()
                    search_box.fill("")
                    search_box.fill(term)
                    page.wait_for_timeout(2000)

                    # ── Select matching row (scoped to visible dialog) ──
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

        # ═══════════════════════════════════════════════════════════
        # 4. ON-CARRIAGE — FIX: robust button + section-scoped fill
        # ═══════════════════════════════════════════════════════════
        oc_place = r_updates.get("Carrier_On_Carriage_Place", "")
        oc_date  = r_updates.get("Carrier_On_Carriage_Date", "")
        if isinstance(oc_place, dict): oc_place = oc_place.get("document_value", "")
        if isinstance(oc_date,  dict): oc_date  = oc_date.get("document_value", "")

        if (oc_place and not is_empty_value(oc_place)) or (oc_date and not is_empty_value(oc_date)):
            log.info("  [ON-CARRIAGE] place='%s' date='%s'", oc_place, oc_date)

            # ── PREREQUISITE: dismiss any open dialogs from terminal step ──
            try:
                page.evaluate("""() => {
                    // Close any visible el-dialog by clicking their close buttons
                    const closeButtons = [...document.querySelectorAll(
                        '.el-dialog__headerbtn, .el-dialog .el-dialog__close'
                    )].filter(b => b.offsetParent !== null);
                    closeButtons.forEach(b => b.click());
                }""")
                page.wait_for_timeout(500)
            except Exception:
                pass

            # ── PREREQUISITE: ensure Lane tab is active (may be on Destination) ──
            try:
                lane_tab = page.locator("#tab-lane-1, .el-tabs__item:has-text('Lane')").first
                if lane_tab.is_visible(timeout=2000):
                    lane_tab.click()
                    page.wait_for_timeout(1000)
                    log.info("  [ON-CARRIAGE] Switched back to Lane tab")
            except Exception:
                pass

            # ── Check if section already exists ──
            has_oc_section = page.evaluate(
                "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
            )

            # Also check if button is visible (separate check)
            add_btn_found = False
            try:
                btn = page.get_by_role("button", name="+ Add carrier on-carriage").first
                add_btn_found = btn.is_visible(timeout=2000)
            except Exception:
                pass

            if not add_btn_found:
                try:
                    btn = page.locator("button:has-text('Add carrier on-carriage')").first
                    add_btn_found = btn.is_visible(timeout=2000)
                except Exception:
                    pass

            on_carriage_ready = has_oc_section and not add_btn_found

            if add_btn_found:
                log.info("  [ON-CARRIAGE] Add button visible — clicking...")
                count_before = _count_search_ports(page)

                click_ok = False
                try:
                    # Scroll button into view first to avoid click interception
                    add_btn = page.get_by_role("button", name="+ Add carrier on-carriage").first
                    add_btn.scroll_into_view_if_needed(timeout=3000)
                    page.wait_for_timeout(300)
                    add_btn.click(timeout=5000)
                    click_ok = True
                except Exception:
                    try:
                        add_btn = page.locator("button:has-text('Add carrier on-carriage')").first
                        add_btn.scroll_into_view_if_needed(timeout=3000)
                        page.wait_for_timeout(300)
                        add_btn.click(timeout=5000)
                        click_ok = True
                    except Exception as e:
                        log.warning("  [ON-CARRIAGE] Add button click failed: %s", e)

                if click_ok:
                    log.info("  [ON-CARRIAGE] Clicked Add button OK")

                    # Poll for the section to appear:
                    # check for "CARRIER ON-CARRIAGE" text AND new port input
                    for _w in range(15):
                        page.wait_for_timeout(400)
                        new_section = page.evaluate(
                            "() => (document.body.innerText || '').includes('CARRIER ON-CARRIAGE')"
                        )
                        new_ports = _count_search_ports(page) > count_before
                        if new_section and new_ports:
                            on_carriage_ready = True
                            log.info("  [ON-CARRIAGE] Section appeared after %d polls", _w + 1)
                            break
                    if not on_carriage_ready:
                        log.warning("  [ON-CARRIAGE] Section did NOT appear after 6s — skipping")

            elif not has_oc_section:
                log.warning("  [ON-CARRIAGE] No section and no Add button — cannot proceed")

            if on_carriage_ready:
                page.wait_for_timeout(500)

                # ── Count current inputs to determine correct nth indices ──
                total_ports = _count_search_ports(page)
                total_tbds = page.locator('input[placeholder="TBD"]').filter(visible=True).count()

                log.info("  [ON-CARRIAGE] Ready: total_ports=%d total_tbds=%d",
                         total_ports, total_tbds)

                # ── FIX: Place = LAST "Type to search port" input ──
                # From recording: get_by_role("textbox", name="Type to search port").nth(2)
                # But nth depends on pre-carriage + transit. Last port input = on-carriage.
                if oc_place and not is_empty_value(oc_place):
                    oc_port_nth = total_ports - 1
                    log.info("  [ON-CARRIAGE] Place port nth=%d", oc_port_nth)
                    port_loc = page.get_by_role("textbox", name="Type to search port").nth(oc_port_nth)
                    if _fill_routing_port(page, port_loc, oc_place):
                        updated = True
                        fields.add("Carrier_On_Carriage_Place")
                        log.info("  [ON-CARRIAGE] Place = '%s'", oc_place)
                    else:
                        log.warning("  [ON-CARRIAGE] Place fill FAILED for '%s'", oc_place)

                # ── FIX: Date = LAST TBD input ──
                # From recording: get_by_role("textbox", name="TBD").nth(3)
                # But nth depends on other sections. Last TBD = on-carriage arrival.
                if oc_date and not is_empty_value(oc_date):
                    # Re-count TBDs (port fill may have changed DOM)
                    total_tbds = page.locator('input[placeholder="TBD"]').filter(visible=True).count()
                    oc_tbd_nth = total_tbds - 1
                    log.info("  [ON-CARRIAGE] Date TBD nth=%d", oc_tbd_nth)
                    tbd_loc = page.get_by_role("textbox", name="TBD").nth(oc_tbd_nth)
                    if _fill_routing_date(page, tbd_loc, oc_date):
                        updated = True
                        fields.add("Carrier_On_Carriage_Date")
                        log.info("  [ON-CARRIAGE] Date = '%s'", oc_date)
                    else:
                        log.warning("  [ON-CARRIAGE] Date fill FAILED for '%s'", oc_date)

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