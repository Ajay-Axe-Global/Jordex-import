# import os
# import sys
# import time
# import json
# import logging
# from concurrent.futures import ThreadPoolExecutor

# logging.basicConfig(
#     level=logging.INFO,
#     format="%(asctime)s [%(levelname)s] %(message)s"
# )
# log = logging.getLogger(__name__)

# CONTAINER = sys.argv[1] if len(sys.argv) > 1 else "HLBU1442383"
# HAPAG_URL = "https://www.hapag-lloyd.com/solutions/tracking/#/"

# HAPAG_CONSOLE_JS = """() => {
#     return [...document.querySelectorAll(".hal-event")].map(event => {
#         const cols = event.querySelectorAll(".hal-event__col");
#         return {
#             status:    (cols[0] || {}).innerText.trim(),
#             place:     (cols[1] || {}).innerText.trim(),
#             date:      (cols[2] || {}).innerText.trim(),
#             time:      (cols[3] || {}).innerText.trim(),
#             transport: (cols[4] || {}).innerText.trim(),
#             voyage:    (cols[5] || {}).innerText.trim()
#         };
#     }).filter(i => i.status);
# }"""


# def dismiss_overlays(page):
#     try:
#         btn = page.get_by_role("button", name="Select All")
#         if btn.is_visible(timeout=5000):
#             btn.click()
#             time.sleep(1.5)
#     except:
#         pass
#     for _ in range(5):
#         try:
#             nxt = page.get_by_role("button", name="Next")
#             if nxt.is_visible(timeout=1000):
#                 nxt.click()
#                 time.sleep(0.5)
#             else:
#                 break
#         except:
#             break
#     for name in ["Skip", "Close", "OK", "Got it", "Done"]:
#         try:
#             b = page.get_by_role("button", name=name)
#             if b.is_visible(timeout=1000):
#                 b.click()
#                 time.sleep(0.5)
#         except:
#             pass


# def extract_container_events(page):
#     page.evaluate(f"window.location.hash = '#/{CONTAINER}'")
#     log.info("Navigated to hash #/%s", CONTAINER)
#     time.sleep(5)
#     try:
#         el = page.get_by_text(CONTAINER).first
#         if el.is_visible(timeout=5000):
#             el.dblclick()
#             log.info("Double-clicked container row")
#             time.sleep(3)
#     except:
#         pass
#     for _ in range(15):
#         if page.locator(".hal-event").count() > 0:
#             break
#         time.sleep(1)
#     else:
#         log.warning("No tracking events found.")
#         return []
#     events = page.evaluate(HAPAG_CONSOLE_JS)
#     log.info("Found %d tracking events", len(events))
#     return events


# def extract_vessel_and_port(events):
#     vessel_name = ""
#     arrival_place = ""
#     for e in reversed(events):
#         transport = e.get("transport", "").strip()
#         if transport and "vessel" not in transport.lower() and "truck" not in transport.lower():
#             vessel_name = transport
#             break
#     for e in reversed(events):
#         status = e.get("status", "").strip().lower()
#         if status in ["discharged", "arrived", "arrival"]:
#             arrival_place = e.get("place", "").strip()
#             break
#     if not arrival_place and events:
#         arrival_place = events[-1].get("place", "").strip()
#     log.info("Vessel: '%s' | Arrival Place: '%s'", vessel_name, arrival_place)
#     return vessel_name, arrival_place


# def do_vessel_tracking(page, vessel_name, arrival_place):
#     """
#     After clicking "Vessel Tracker", the browser navigates to a NEW page
#     (vessel-tracker-solution.html). Per the Playwright recording:
#       - The search input, dropdown, Find, row radios, Terminal button
#         are all DIRECTLY ON THE PAGE (not in an iframe).
#       - Only the final terminal-results table lives inside iframe.nth(2).
#     """
#     log.info("=== Starting Vessel Tracking ===")
#     log.info("Vessel: %s | Port: %s", vessel_name, arrival_place)

#     # ── Step 1: Click "Vessel Tracker" → navigates to new page ──
#     with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
#         page.get_by_role("link", name="Vessel Tracker").first.click()
#     log.info("Navigated to Vessel Tracker page: %s", page.url)
#     time.sleep(5)

#     # Handle Cloudflare on the new page
#     for attempt in range(8):
#         try:
#             cf = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
#             cf.locator("body").click(timeout=1500)
#             log.info("Clicked Cloudflare Turnstile (attempt %d)", attempt)
#             time.sleep(2)
#         except:
#             pass
#         time.sleep(1)
#     time.sleep(3)

#     dismiss_overlays(page)

#     # ── Step 2: Type vessel name into the combo-box input ──
#     # Recording: page1.get_by_label("", exact=True).fill("Sava")
#     # HTML:      <input class="inputCombo sizeGiganticCombo" id="ext-gen146">
#     vessel_input = None
#     for selector in ["input.inputCombo", "#ext-gen146", "input.sizeGiganticCombo"]:
#         try:
#             candidate = page.locator(selector).first
#             if candidate.is_visible(timeout=5000):
#                 vessel_input = candidate
#                 log.info("Found vessel input via '%s'", selector)
#                 break
#         except:
#             continue

#     if not vessel_input:
#         try:
#             vessel_input = page.get_by_label("", exact=True)
#             vessel_input.wait_for(state="visible", timeout=10000)
#             log.info("Found vessel input via get_by_label fallback")
#         except:
#             pass

#     if not vessel_input:
#         page.screenshot(path="hapag_no_input.png")
#         raise RuntimeError("Could not find vessel search input on the page")

#     vessel_input.click()
#     time.sleep(0.5)
#     vessel_input.fill("")
#     time.sleep(0.3)

#     search_text = vessel_name.upper()
#     vessel_input.fill(search_text[:4])
#     log.info("Typed '%s' into vessel search input", search_text[:4])
#     time.sleep(3)

#     # ── Step 3: Pick matching item from dropdown ──
#     # Recording: page1.get_by_text("SAVANNAH EXPRESS").click()
#     dropdown_item = page.get_by_text(search_text, exact=True).first
#     dropdown_item.wait_for(state="visible", timeout=10000)
#     dropdown_item.click()
#     log.info("Selected '%s' from dropdown", search_text)
#     time.sleep(2)

#     # ── Step 4: Click "Find" button ──
#     # Recording: page1.get_by_role("button", name="Find").click()
#     find_btn = page.get_by_role("button", name="Find")
#     find_btn.click()
#     log.info("Clicked 'Find' button")
#     time.sleep(5)

#     # ── Step 5: Wait for results table ──
#     page.locator("th:has-text('Port')").first.wait_for(state="visible", timeout=20000)
#     log.info("Results table loaded")
#     time.sleep(2)

#     # ── Step 6: Use JS to extract all table data instantly, find matching row ──
#     ap_upper = arrival_place.strip().upper()

#     VESSEL_TABLE_JS = """() => {
#         const rows = document.querySelectorAll("#schedules_vessel_tracing_f\\\\:hl68 tbody tr");
#         let currentVoyage = "";
#         const data = [];
#         let rowIndex = 0;
#         rows.forEach(row => {
#             const texts = [...row.querySelectorAll(".nonEditableContent")]
#                 .map(x => x.innerText.trim());
#             const radio = row.querySelector('input[type="radio"]');
#             const radioValue = radio ? radio.value : null;
#             let port = "";
#             if (/^\\d+$/.test(texts[0])) {
#                 currentVoyage = texts[0];
#                 port = texts[1];
#             } else {
#                 port = texts[0];
#             }
#             data.push({
#                 rowIndex: rowIndex,
#                 radioValue: radioValue,
#                 voyage: currentVoyage,
#                 port: port
#             });
#             rowIndex++;
#         });
#         return data;
#     }"""

#     table_data = page.evaluate(VESSEL_TABLE_JS)
#     log.info("JS extracted %d rows from vessel schedule table", len(table_data))

#     # Find first row matching the arrival port
#     target_row = None
#     for row in table_data:
#         if row["port"].upper() == ap_upper:
#             target_row = row
#             break

#     # Fuzzy match fallback (partial match)
#     if not target_row:
#         for row in table_data:
#             if ap_upper in row["port"].upper() or row["port"].upper() in ap_upper:
#                 target_row = row
#                 break

#     found_row = False
#     if target_row:
#         row_idx = target_row["rowIndex"]
#         radio_val = target_row["radioValue"]
#         log.info("Found port '%s' at row %d (voyage %s, radio value %s)",
#                  target_row["port"], row_idx, target_row["voyage"], radio_val)

#         # Click radio via JS evaluate — bypasses visibility requirement
#         found_row = page.evaluate(f"""() => {{
#             const rows = document.querySelectorAll("#schedules_vessel_tracing_f\\\\:hl68 tbody tr");
#             let rowIndex = 0;
#             for (const row of rows) {{
#                 if (rowIndex === {row_idx}) {{
#                     // Try label first (custom radio UI)
#                     const label = row.querySelector('label');
#                     if (label) {{ label.click(); return 'label'; }}
                    
#                     // Try clicking the row itself
#                     const td = row.querySelector('td');
#                     if (td) {{ td.click(); return 'td'; }}
                    
#                     // Last resort: force-set checked + dispatch change event
#                     const radio = row.querySelector('input[type="radio"]');
#                     if (radio) {{
#                         radio.checked = true;
#                         radio.dispatchEvent(new Event('change', {{ bubbles: true }}));
#                         radio.dispatchEvent(new Event('click', {{ bubbles: true }}));
#                         return 'radio-event';
#                     }}
#                 }}
#                 rowIndex++;
#             }}
#             return false;
#         }}""")

#         log.info("Row click result: %s", found_row)
#         time.sleep(2)
        
#         if found_row:
#             # Poll for row highlight instead of radio.checked
#             for _ in range(10):
#                 is_selected = page.evaluate(f"""() => {{
#                     const rows = document.querySelectorAll("#schedules_vessel_tracing_f\\\\:hl68 tbody tr");
#                     let rowIndex = 0;
#                     for (const row of rows) {{
#                         if (rowIndex === {row_idx}) {{
#                             return row.classList.contains('x-grid3-row-selected') 
#                                 || row.classList.contains('selected')
#                                 || row.classList.contains('active')
#                                 || row.classList.contains('hover');
#                         }}
#                         rowIndex++;
#                     }}
#                     return false;
#                 }}""")
#                 if is_selected:
#                     log.info("Row %d confirmed selected (CSS class)", row_idx)
#                     break
#                 time.sleep(0.5)
#             else:
#                 log.warning("Row selection not confirmed via CSS — proceeding anyway")
            
#             time.sleep(1)  # brief UI settle after check confirms
#         else:
#             log.error("JS evaluate: radio not found at row %d", row_idx)
#     else:
#         log.error("Port '%s' not found in JS-extracted table data", ap_upper)
#         for row in table_data[:5]:
#             log.info("  Sample row: %s", row)

#     if not found_row:
#         log.error("Row for port '%s' not found.", ap_upper)
#         page.screenshot(path="hapag_row_not_found.png")
#         return None

#     time.sleep(1)

#     # ── Step 7: Click "Terminal" button ──
#     # Recording: page1.get_by_role("button", name="Terminal").click()
#     terminal_btn = page.get_by_role("button", name="Terminal")
#     terminal_btn.click()
#     log.info("Clicked 'Terminal' button")
#     time.sleep(8)

#     # ── Step 8: Extract terminal results ──
#     time.sleep(2)  # User requested 2 second wait
    
#     TERMINAL_JS = """() => {
#         const row = document.querySelector("#schedules_vessel_tracing_f\\\\:hl40 tbody tr");
#         if (row) {
#             const terminal = row.querySelector("td:nth-child(2) .nonEditableContent")?.textContent.trim();
#             const date = row.querySelector("td:nth-child(3) .nonEditableContent")?.textContent.trim();
#             return {terminal: terminal, date: date};
#         }
#         return null;
#     }"""
    
#     # Wait for the results table to appear in the DOM (polling for up to 10 seconds)
#     extracted_data = None
#     for _ in range(10):
#         try:
#             extracted_data = page.evaluate(TERMINAL_JS)
#             if extracted_data and extracted_data.get("terminal"):
#                 break
#         except Exception as e:
#             if "Execution context was destroyed" in str(e):
#                 log.info("Page is navigating...")
#             else:
#                 pass
#         time.sleep(1)

#     page.screenshot(path="hapag_terminal_final.png")
#     log.info("Saved screenshot to hapag_terminal_final.png")

#     if extracted_data and extracted_data.get("terminal"):
#         log.info("SUCCESS — Terminal: %s | Date: %s", extracted_data["terminal"], extracted_data["date"])
#         # Returning this will cause run() to save it as vessel.json
#         return extracted_data
#     else:
#         log.error("Could not find terminal results row.")
#         return None


# def run():
#     from scrapling.fetchers import StealthyFetcher

#     def on_page(page):
#         page.set_viewport_size({"width": 1280, "height": 720})
#         log.info("Cloudflare bypassed")
#         time.sleep(3)

#         dismiss_overlays(page)
#         events = extract_container_events(page)
#         if not events:
#             return

#         vessel_name, arrival_place = extract_vessel_and_port(events)
#         if not vessel_name or not arrival_place:
#             log.warning("Missing vessel ('%s') or arrival place ('%s'); skipping.",
#                         vessel_name, arrival_place)
#             return

#         with open("container.json", "w", encoding="utf-8") as f:
#             json.dump(events, f, indent=2)
#         log.info("Saved container.json (%d events)", len(events))

#         try:
#             result = do_vessel_tracking(page, vessel_name, arrival_place)
#             if result:
#                 with open("vessel.json", "w", encoding="utf-8") as f:
#                     json.dump(result, f, indent=2)
#                 log.info("Saved vessel.json")
#                 page.screenshot(path="hapag_terminal_success.png")
#         except Exception as e:
#             log.error("Vessel tracking failed: %s", e, exc_info=True)
#             page.screenshot(path="hapag_vessel_error.png")

#     log.info("Launching StealthyFetcher for container %s", CONTAINER)
#     StealthyFetcher.fetch(
#         HAPAG_URL,
#         headless=False,
#         solve_cloudflare=True,
#         block_webrtc=True,
#         hide_canvas=True,
#         network_idle=True,
#         google_search=True,
#         wait=5,
#         page_action=on_page,
#     )


# def main():
#     with ThreadPoolExecutor(max_workers=1) as ex:
#         try:
#             ex.submit(run).result(timeout=600)
#         except Exception as e:
#             log.error("Failed: %s", e)


# if __name__ == "__main__":
#     main()

import os
import sys
import json
import logging
from concurrent.futures import ThreadPoolExecutor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

CONTAINER = sys.argv[1] if len(sys.argv) > 1 else "HLBU1442383"
HAPAG_URL = "https://www.hapag-lloyd.com/solutions/tracking/#/"


def wait_for(page, js_condition, timeout=15, interval=0.5):
    """Poll a JS expression until truthy or timeout."""
    import time
    for _ in range(int(timeout / interval)):
        try:
            result = page.evaluate(js_condition)
            if result:
                return result
        except:
            pass
        time.sleep(interval)
    return None


def dismiss_overlays(page, max_rounds=12):
    """Dismiss sequential onboarding popups (Select All → Next → Next → ... → Done/Skip)."""
    import time

    BUTTONS = ["Select All", "Next", "Skip", "Close", "OK", "Got it", "Done", "Accept"]

    for _ in range(max_rounds):
        clicked = page.evaluate("""(btnNames) => {
            for (const name of btnNames) {
                for (const el of document.querySelectorAll(
                    'button, [role="button"], a.btn, .q-btn, .hal-btn'
                )) {
                    const txt = el.textContent.trim();
                    if (txt === name && el.offsetParent !== null) {
                        el.click();
                        return txt;
                    }
                }
            }
            return null;
        }""", BUTTONS)

        if clicked:
            log.info("Dismissed overlay: '%s'", clicked)
            time.sleep(0.8)
        else:
            break


def handle_cloudflare(page, max_attempts=5):
    """Minimal Cloudflare handler."""
    import time
    for attempt in range(max_attempts):
        try:
            cf = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
            cf.locator("body").click(timeout=1500)
            log.info("Clicked Cloudflare Turnstile (attempt %d)", attempt)
            time.sleep(2)
        except:
            break
        time.sleep(0.5)


def hide_chat_widget(page):
    """Kill the Hapag 'Hello' chat widget — click X then hide via CSS."""
    import time
    # Try clicking the X / close button on the chat popup
    page.evaluate("""() => {
        // Close the chat popup if open
        const closeBtns = document.querySelectorAll(
            '[class*="chat"] button[aria-label="Close"], ' +
            '[class*="chat"] .close, ' +
            '[class*="Chat"] button, ' +
            'button[title="Close"], ' +
            'iframe[title*="chat"], ' +
            '[id*="chat"] button'
        );
        closeBtns.forEach(b => { try { b.click(); } catch(e) {} });

        // Nuke all common chat widget containers via CSS
        const style = document.createElement('style');
        style.textContent = `
            [class*="chat-widget"], [class*="chatWidget"],
            [class*="LiveChat"], [id*="chat-widget"],
            [id*="livechat"], [id*="hubspot"],
            iframe[title*="chat"], iframe[title*="Chat"],
            iframe[src*="chat"], iframe[src*="livechat"],
            [class*="intercom"], [id*="intercom"],
            .zEWidget-launcher, #launcher,
            [class*="drift"], [id*="drift"],
            [class*="helpcrunch"], [id*="helpcrunch"],
            [class*="smartsupp"], [id*="smartsupp"],
            [class*="tawk"], [id*="tawk"],
            div[style*="z-index"][style*="fixed"][style*="bottom"]
        { display: none !important; visibility: hidden !important;
          pointer-events: none !important; opacity: 0 !important; }
        `;
        document.head.appendChild(style);
    }""")
    log.info("Chat widget hidden")


def extract_container_events(page):
    """Navigate to container hash, click row via JS, scrape events."""
    import time

    # Navigate directly via hash
    page.evaluate(f"window.location.hash = '#/{CONTAINER}'")
    log.info("Navigated to #/%s", CONTAINER)

    # Wait for container rows to load, then click matching row via JS
    row_clicked = wait_for(page, f"""() => {{
        const row = [...document.querySelectorAll("tr.q-tr.q-tr--hal")]
            .find(r => r.textContent.includes("{CONTAINER}"));
        if (row) {{ row.click(); return true; }}
        return false;
    }}""", timeout=15)

    if not row_clicked:
        log.warning("Container row not found via JS, trying double-click fallback")
        try:
            el = page.get_by_text(CONTAINER).first
            if el.is_visible(timeout=3000):
                el.dblclick()
        except:
            pass

    # Wait for tracking events to appear
    events_ready = wait_for(page, """() => {
        return document.querySelectorAll('.hal-event').length > 0;
    }""", timeout=15)

    if not events_ready:
        log.warning("No tracking events found.")
        return []

    # Scrape all events in one JS call
    events = page.evaluate("""() => {
        return [...document.querySelectorAll(".hal-event")].map(event => {
            const cols = event.querySelectorAll(".hal-event__col");
            return {
                status:    (cols[0] || {}).innerText?.trim() || "",
                place:     (cols[1] || {}).innerText?.trim() || "",
                date:      (cols[2] || {}).innerText?.trim() || "",
                time:      (cols[3] || {}).innerText?.trim() || "",
                transport: (cols[4] || {}).innerText?.trim() || "",
                voyage:    (cols[5] || {}).innerText?.trim() || ""
            };
        }).filter(i => i.status);
    }""")

    log.info("Found %d tracking events", len(events))
    return events


def extract_vessel_and_port(events):
    """Extract vessel name and arrival port from events."""
    vessel_name = ""
    arrival_place = ""

    for e in reversed(events):
        transport = e.get("transport", "").strip()
        if transport and "vessel" not in transport.lower() and "truck" not in transport.lower():
            vessel_name = transport
            break

    for e in reversed(events):
        status = e.get("status", "").strip().lower()
        if status in ["discharged", "arrived", "arrival"]:
            arrival_place = e.get("place", "").strip()
            break

    if not arrival_place and events:
        arrival_place = events[-1].get("place", "").strip()

    log.info("Vessel: '%s' | Arrival Place: '%s'", vessel_name, arrival_place)
    return vessel_name, arrival_place


def do_vessel_tracking(page, vessel_name, arrival_place):
    """Vessel Tracker: search vessel, find port row, click Terminal, scrape."""
    import time

    log.info("=== Vessel Tracking: %s @ %s ===", vessel_name, arrival_place)

    # Step 1: Click "Vessel Tracker" link → navigates to new page
    with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
        page.get_by_role("link", name="Vessel Tracker").first.click()
    log.info("Navigated to Vessel Tracker: %s", page.url)

    handle_cloudflare(page)
    dismiss_overlays(page)

    # Step 2: Find and fill vessel search input
    search_text = vessel_name.upper()
    input_found = wait_for(page, """() => {
        const inp = document.querySelector('input.inputCombo')
            || document.querySelector('input.sizeGiganticCombo')
            || document.querySelector('#ext-gen146');
        return inp ? true : false;
    }""", timeout=10)

    if not input_found:
        page.screenshot(path="hapag_no_input.png", full_page=True)
        raise RuntimeError("Could not find vessel search input")

    page.evaluate(f"""() => {{
        const inp = document.querySelector('input.inputCombo')
            || document.querySelector('input.sizeGiganticCombo')
            || document.querySelector('#ext-gen146');
        inp.focus();
        inp.value = '';
        inp.value = '{search_text[:4]}';
        inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
        inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }}""")
    log.info("Typed '%s' into vessel input", search_text[:4])
    time.sleep(2)

    # Step 3: Pick matching dropdown item
    dropdown_found = wait_for(page, f"""() => {{
        const items = [...document.querySelectorAll('.x-combo-list-item, [role="option"], .x-boundlist-item')];
        const match = items.find(i => i.textContent.trim().toUpperCase().includes('{search_text}'));
        if (match) {{ match.click(); return true; }}
        return false;
    }}""", timeout=8)

    if not dropdown_found:
        # Fallback: use Playwright text selector
        try:
            page.get_by_text(search_text, exact=True).first.click(timeout=5000)
            log.info("Selected '%s' via text fallback", search_text)
        except:
            log.error("Dropdown item '%s' not found", search_text)
            page.screenshot(path="hapag_dropdown_fail.png", full_page=True)
            return None

    log.info("Selected vessel from dropdown")
    time.sleep(1)

    # Step 4: Click "Find"
    page.get_by_role("button", name="Find").click()
    log.info("Clicked 'Find'")

    # Step 5: Wait for results table
    table_ready = wait_for(page, """() => {
        return document.querySelector("th") &&
            [...document.querySelectorAll("th")].some(th => th.textContent.includes("Port"));
    }""", timeout=20)

    if not table_ready:
        log.error("Results table did not load")
        page.screenshot(path="hapag_no_table.png", full_page=True)
        return None

    log.info("Results table loaded")

    # Step 6: Find port row and click its radio via JS
    ap_upper = arrival_place.strip().upper()
    click_result = page.evaluate(f"""() => {{
        const rows = document.querySelectorAll(
            '#schedules_vessel_tracing_f\\\\:hl68 tbody tr'
        );
        for (const row of rows) {{
            const texts = [...row.querySelectorAll('.nonEditableContent')]
                .map(x => x.innerText.trim().toUpperCase());
            const portMatch = texts.some(t => t === '{ap_upper}' ||
                t.includes('{ap_upper}') || '{ap_upper}'.includes(t));
            if (portMatch) {{
                // Try label (custom radio UI) first
                const label = row.querySelector('label');
                if (label) {{ label.click(); return 'label'; }}
                // Try td click
                const td = row.querySelector('td');
                if (td) {{ td.click(); return 'td'; }}
                // Force radio
                const radio = row.querySelector('input[type="radio"]');
                if (radio) {{
                    radio.checked = true;
                    radio.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    radio.dispatchEvent(new Event('click', {{ bubbles: true }}));
                    return 'radio';
                }}
            }}
        }}
        return false;
    }}""")

    if not click_result:
        log.error("Port '%s' not found in table", ap_upper)
        page.screenshot(path="hapag_row_not_found.png", full_page=True)
        return None

    log.info("Clicked port row via: %s", click_result)
    time.sleep(1)

    # Step 7: Click "Terminal"
    page.get_by_role("button", name="Terminal").click()
    log.info("Clicked 'Terminal'")

    # Step 8: Wait for terminal results and scrape
    terminal_data = wait_for(page, """() => {
        const row = document.querySelector(
            '#schedules_vessel_tracing_f\\\\:hl40 tbody tr'
        );
        if (row) {
            const terminal = row.querySelector(
                'td:nth-child(2) .nonEditableContent'
            )?.textContent?.trim();
            const date = row.querySelector(
                'td:nth-child(3) .nonEditableContent'
            )?.textContent?.trim();
            if (terminal) return JSON.stringify({terminal, date});
        }
        return false;
    }""", timeout=15)

    hide_chat_widget(page)
    page.screenshot(path="hapag_terminal_final.png", full_page=True)
    log.info("Saved hapag_terminal_final.png (full page)")

    if terminal_data:
        result = json.loads(terminal_data)
        log.info("SUCCESS — Terminal: %s | Date: %s",
                 result.get("terminal"), result.get("date"))
        return result
    else:
        log.error("Terminal results not found")
        return None


def run():
    import time
    from scrapling.fetchers import StealthyFetcher

    def on_page(page):
        page.set_viewport_size({"width": 1280, "height": 720})
        log.info("Cloudflare bypassed")
        time.sleep(2)

        dismiss_overlays(page)
        hide_chat_widget(page)

        # ── Container tracking ──
        events = extract_container_events(page)
        if not events:
            return

        hide_chat_widget(page)
        page.screenshot(path="hapag_container.png", full_page=True)
        log.info("Saved hapag_container.png (full page)")

        with open("container.json", "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2)
        log.info("Saved container.json (%d events)", len(events))

        vessel_name, arrival_place = extract_vessel_and_port(events)
        if not vessel_name or not arrival_place:
            log.warning("Missing vessel or arrival place; skipping vessel tracking.")
            return

        # ── Vessel tracking ──
        try:
            result = do_vessel_tracking(page, vessel_name, arrival_place)
            if result:
                with open("vessel.json", "w", encoding="utf-8") as f:
                    json.dump(result, f, indent=2)
                log.info("Saved vessel.json")
                page.screenshot(path="hapag_terminal_success.png", full_page=True)
        except Exception as e:
            log.error("Vessel tracking failed: %s", e, exc_info=True)
            page.screenshot(path="hapag_vessel_error.png", full_page=True)

    log.info("Launching StealthyFetcher for container %s", CONTAINER)
    StealthyFetcher.fetch(
        HAPAG_URL,
        headless=False,
        solve_cloudflare=True,
        block_webrtc=True,
        hide_canvas=True,
        network_idle=True,
        google_search=True,
        wait=5,
        page_action=on_page,
    )


def main():
    with ThreadPoolExecutor(max_workers=1) as ex:
        try:
            ex.submit(run).result(timeout=300)
        except Exception as e:
            log.error("Failed: %s", e)


if __name__ == "__main__":
    main()