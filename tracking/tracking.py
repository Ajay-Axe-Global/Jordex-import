"""
tracking/tracking.py — Carrier Tracking Engine
================================================
Combines carrier maps, navigators, stealth bypasses, and Gemini Vision extraction.

Flow:
  run_tracking_for_folder(folder_name)
    → resolve carrier from MBL
    → for each container: track_shipment_thread_safe()
    → save screenshot + result JSON into Shipments/<OI>/tracking/

Usage:
    from tracking.tracking import (
        find_carrier_code, find_carrier_jordex_code,
        track_shipment_thread_safe, run_tracking_for_folder,
    )
"""

from google.genai import pagers
import os
import re
import json
import time
import logging
import threading

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from playwright.sync_api import sync_playwright, Page
from tracking.console_parser import parse_console, CONSOLE_JS, CONSOLE_CARRIERS
from config import cfg, get_logger

try:
    from json_repair import repair_json
except ImportError:
    def repair_json(s): return s

try:
    from playwright_stealth import stealth_sync
except ImportError:
    pass

try:
    from scrapling.fetchers import StealthyFetcher
except ImportError:
    pass

try:
    from google import genai
    from google.genai import types
except ImportError:
    pass

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  CARRIER MAPPING
# ══════════════════════════════════════════════════════════════════════

CARRIER_MAP = {
    "MSC":        ["MEDITERRANEAN SHIPPING COMPANY", "MSC", "MEDITERRANEAN SHIPPING CO",
                   "MEDITERRANEAN SHIPPIN"],
    "MAERSK":     ["MAERSK", "A.P. MOLLER - MAERSK", "MAERSK LINE", "AP MOLLER MAERSK"],
    "ONE":        ["OCEAN NETWORK EXPRESS", "ONE LINE", "ONE"],
    "EVERGREEN":  ["EVERGREEN", "EVERGREEN LINE", "EMC", "EVERGREEN MARINE"],
    "YANG MING":  ["YANG MING", "YANG MING LINE", "YML", "YANG MING MARINE"],
    "HAPAG":      ["HAPAG-LLOYD", "HAPAG LLOYD", "HAPAG", "HAPAG-LLOYD AKTIENGESELLSCHAFT"],
    "COSCO":      ["COSCO", "COSCO SHIPPING", "COSCO LINE", "COSCO SHIPPING LINES"],
    "HMM":        ["HMM", "HYUNDAI MERCHANT MARINE", "HMM CO"],
    "ZIM":        ["ZIM", "ZIM INTEGRATED SHIPPING", "ZIM LINE", "ZIM INTEGRATED SHIPPING SERVICES LTD"],
    "PIL":        ["PIL", "PACIFIC INTERNATIONAL LINES"],
    "OOCL":       ["OOCL", "ORIENT OVERSEAS CONTAINER LINE", "ORIENT OVERSEAS"],
    "WAN HAI":    ["WAN HAI", "WAN HAI LINES", "WHL"],
}

CODE_TO_CARRIER_KEY = {
    "MSC": "MSC", "MAERSK": "Maersk", "ONE": "ONE", "EVERGREEN": "Evergreen",
    "YANG MING": "Yang Ming", "HAPAG": "Hapag-Lloyd", "COSCO": "COSCO",
    "HMM": "HMM", "OOCL": "OOCL", "ZIM": "ZIM",
}

CARRIER_NAME_TO_CODE = {
    "HAPAG-LLOYD": "HAPAG LLOYD", "HAPAG LLOYD": "HAPAG LLOYD",
    "HAPAG-LLOYD AKTIENGESELLSCHAFT": "HAPAG LLOYD",
    "OOCL": "OOLU", "ORIENT OVERSEAS CONTAINER LINE": "OOLU",
    "YANG MING": "YMJA", "YANG MING LINE": "YMJA", "YANG MING MARINE": "YMJA",
    "MSC": "MSCU", "MEDITERRANEAN SHIPPING COMPANY": "MSCU", "MEDITERRANEAN SHIPPING CO": "MSCU",
    "MAERSK": "MAEU", "MAERSK LINE": "MAEU", "A.P. MOLLER - MAERSK": "MAEU", "AP MOLLER MAERSK": "MAEU",
    "OCEAN NETWORK EXPRESS": "ONEY", "ONE LINE": "ONEY", "ONE": "ONEY",
    "EVERGREEN": "EGLV", "EVERGREEN LINE": "EGLV", "EVERGREEN MARINE": "EGLV", "EMC": "EGLV",
    "COSCO": "COEU", "COSCO SHIPPING": "COEU", "COSCO SHIPPING LINES": "COEU",
    "HMM": "HDMU", "HYUNDAI MERCHANT MARINE": "HDMU", "HMM CO": "HDMU",
    "ZIM": "ZIMU", "ZIM INTEGRATED SHIPPING": "ZIMU", "ZIM LINE": "ZIMU",
    "ZIM INTEGRATED SHIPPING SERVICES LTD": "ZIMU",
    "PIL": "PCIU", "PACIFIC INTERNATIONAL LINES": "PCIU",
    "WAN HAI": "WHLC", "WAN HAI LINES": "WHLC", "WHL": "WHLC",
}

CARRIERS = {
    "MSC":         "https://www.msc.com/en/track-a-shipment",
    "Maersk":      "https://www.maersk.com/tracking/",
    "ONE":         "https://ecomm.one-line.com/one-ecom/manage-shipment/cargo-tracking",
    "OOCL":        "https://www.oocl.com/eng/ourservices/eservices/cargotracking/pages/cargotracking.aspx",
    "HMM":         "https://www.hmm21.com/e-service/general/trackNTrace/TrackNTrace.do",
    "Yang Ming":   "https://www.yangming.com/en/esolution/cargo_tracking",
    "COSCO":       "https://elines.coscoshipping.com/ebusiness/cargotracking",
    "Hapag-Lloyd": "https://www.hapag-lloyd.com/solutions/tracking/#/",
    "Evergreen":   "https://ct.shipmentlink.com/servlet/TDB1_CargoTracking.do",
    "ZIM":         "https://www.zim.com/tools/track-a-shipment",
}

SCREENSHOTS_DIR = str(cfg.PROJECT_ROOT / "Screenshots")
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)


# ══════════════════════════════════════════════════════════════════════
#  CARRIER RESOLUTION
# ══════════════════════════════════════════════════════════════════════

def find_carrier_code(name: str) -> str | None:
    if not name:
        return None
    name_upper = name.upper().strip()
    for code in CARRIER_MAP:
        if name_upper == code:
            return code
    for code, aliases in CARRIER_MAP.items():
        for alias in aliases:
            if alias in name_upper or name_upper in alias:
                return code
    return None


def find_carrier_jordex_code(carrier_name: str) -> str:
    if not carrier_name:
        return ""
    name_upper = carrier_name.upper().strip()
    if name_upper in CARRIER_NAME_TO_CODE:
        return CARRIER_NAME_TO_CODE[name_upper]
    for key, code in CARRIER_NAME_TO_CODE.items():
        if key in name_upper:
            return code
    for key, code in CARRIER_NAME_TO_CODE.items():
        if name_upper in key:
            return code
    return carrier_name


# ══════════════════════════════════════════════════════════════════════
#  FILE HELPERS
# ══════════════════════════════════════════════════════════════════════

def save_screenshot(screenshot_bytes: bytes, number: str, suffix: str, save_dir: str = None) -> str:
    target_dir = save_dir or SCREENSHOTS_DIR
    os.makedirs(target_dir, exist_ok=True)
    filepath = os.path.join(target_dir, f"{number}_{suffix}.png")
    with open(filepath, "wb") as f:
        f.write(screenshot_bytes)
    return filepath


def save_result_json(number: str, data: dict, save_dir: str = None) -> str:
    target_dir = save_dir or SCREENSHOTS_DIR
    os.makedirs(target_dir, exist_ok=True)
    filepath = os.path.join(target_dir, f"{number}_result.json")
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return filepath


def detect_number_type(number: str) -> str:
    number = (number or "").strip().upper()
    
    # Strict ISO 6346 container match: 3 letters + U/J/Z + 7 digits
    if re.match(r'^[A-Z]{3}[UJZ]\d{7}$', number):
        return "container"
        
    # If it is exactly 4 letters + 7 digits but the 4th letter is NOT U/J/Z,
    # it is a BL/Booking number (e.g., EASM2606003)
    if re.match(r'^[A-Z]{4}\d{7}$', number):
        return "bl"
        
    if re.match(r'^[A-Z]{4,}[A-Z0-9]{6,}$', number) and len(number) > 11:
        return "bl"
        
    return "container" if len(number) <= 11 else "bl"


STEALTH_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
window.chrome = { runtime: {}, loadTimes: function(){}, csi: function(){}, app: {} };
"""


# ══════════════════════════════════════════════════════════════════════
#  CARRIER NAVIGATORS
# ══════════════════════════════════════════════════════════════════════

def msc_navigate(page: Page, number: str):
    page.goto(CARRIERS["MSC"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    try: page.get_by_role('button', name='Accept All').click(timeout=5000)
    except: pass
    page.wait_for_timeout(2000)
    try:
        inp = page.get_by_role('textbox', name='Enter a Container/Bill of')
        inp.wait_for(state="visible", timeout=10000); inp.click(); inp.fill(number)
    except:
        page.locator('input[type="text"]:visible').first.fill(number)
    try: page.locator('button.msc-search-autocomplete__search').click()
    except: page.keyboard.press("Enter")
    try:
        page.wait_for_selector(
            '[class*="tracking-results"], [class*="error"], [class*="no-result"]',
            timeout=20000
        )
    except:
        page.wait_for_timeout(8000) 
    try: page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except: pass


def maersk_navigate(page: Page, number: str):
    page.add_init_script(STEALTH_SCRIPT)
    try: page.goto(CARRIERS["Maersk"], wait_until="domcontentloaded", timeout=60000)
    except: pass
    try:
        page.locator('[data-test="coi-allow-all-button"]').click(timeout=5000)
        page.wait_for_timeout(1000)       # ← ADD: old code had this
    except: pass
    try:
        page.locator('[data-test="finishButton"]').click(timeout=3000)
        page.wait_for_timeout(500)        # ← ADD: old code had this
    except: pass
    page.wait_for_timeout(2000)
    box = page.get_by_role('textbox'); box.click()
    page.wait_for_timeout(500); box.type(number, delay=120)
    page.wait_for_timeout(1000)
    page.locator('[data-test="track-button"]').get_by_role('button', name='Track').click()
    try: page.wait_for_selector(
        '[class*="tracking-result"], [class*="shipment-details"], [data-test="tracking-result"]',
        timeout=25000)
    except: pass
    page.wait_for_timeout(3000)


# def one_navigate(page: Page, number: str):
#     page.goto(CARRIERS["ONE"], wait_until="domcontentloaded", timeout=60000)
#     page.wait_for_timeout(3000)
    
#     # Aggressively dismiss any overlays/promotions
#     try:
#         overlay = page.get_by_test_id('tnt-promotion-overlay')
#         if overlay.is_visible(timeout=2000): overlay.click()
#     except: pass
    
#     # Click all "Skip" buttons
#     for _ in range(3):
#         try:
#             skip = page.get_by_role('button', name='Skip').first
#             if skip.is_visible(timeout=1000):
#                 skip.click()
#                 page.wait_for_timeout(500)
#         except: pass

#     # Always select Container No. and search
#     try:
#         page.get_by_test_id('tnt-search-dropdown-btn').click(timeout=3000)
#         page.wait_for_timeout(500)
#         page.get_by_role('option', name='Container No.').click(timeout=3000)
#         page.wait_for_timeout(500)
        
#         inp = page.get_by_test_id('tnt-search-multiple-input')
#         inp.click()
#         inp.fill(number)
#         page.get_by_test_id('tnt-search-multiple-button').click()
#     except Exception as e: 
#         log.warning("ONE navigate interaction error: %s", e)
        
#     page.wait_for_timeout(8000)
#     try: page.wait_for_selector('.tnt-result-list, .tnt-no-data', timeout=20000)
#     except: pass
def one_navigate(page: Page, number: str):
    page.goto(CARRIERS["ONE"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)

    # Dismiss overlay if present
    try:
        overlay = page.get_by_test_id('tnt-promotion-overlay')
        if overlay.is_visible(timeout=2000): overlay.click()
    except: pass

    # Click Skip buttons — nth(1) first, then nth(0), matching recorded order
    for _ in range(5):
        try:
            skips = page.get_by_role('button', name='Skip')
            count = skips.count()
            if count >= 2:
                skips.nth(1).click()
                page.wait_for_timeout(600)
                skips.nth(0).click()
                page.wait_for_timeout(600)
                break
            elif count == 1:
                skips.first.click()
                page.wait_for_timeout(600)
        except: pass
        page.wait_for_timeout(400)

    # Select search type and submit
    try:
        page.get_by_test_id('tnt-search-dropdown-btn').click(timeout=3000)
        page.wait_for_timeout(500)
        num_type = detect_number_type(number)
        if num_type == "container":
            page.get_by_role('option', name='Container No.').click(timeout=3000)
        else:
            page.get_by_role('option', name='BL No. or Booking No.').click(timeout=3000)
        page.wait_for_timeout(500)
        inp = page.get_by_test_id('tnt-search-multiple-input')
        inp.click()
        inp.fill(number)
        page.get_by_test_id('tnt-search-multiple-button').click()
    except Exception as e:
        log.warning("ONE navigate interaction error: %s", e)

    page.wait_for_timeout(8000)
    try: page.wait_for_selector('.tnt-result-list, .tnt-no-data', timeout=20000)
    except: pass


def yangming_navigate(page: Page, number: str):
    page.goto(CARRIERS["Yang Ming"], wait_until="networkidle")
    try: page.get_by_role('button', name='Agree').click(timeout=5000)
    except: pass
    page.wait_for_timeout(2000)
    inp = page.get_by_role('textbox').first; inp.click(); inp.fill(number)
    page.get_by_role('button', name='Search').click()
    page.wait_for_timeout(5000)


def evergreen_navigate(page: Page, number: str):
    # Strip EGLV prefix for Evergreen tracking if it was included in MBL
    if number.upper().startswith("EGLV"):
        number = number[4:]
        
    page.goto(CARRIERS["Evergreen"], wait_until="networkidle")
    try: page.get_by_text('Accept All', exact=True).click(timeout=5000)
    except: pass
    page.wait_for_timeout(2000)
    if detect_number_type(number) == "container":
        page.get_by_role('radio', name='Container No.').check()
    else:
        try:
            page.get_by_role('radio', name=re.compile(r'Bill of Lading No', re.I)).check()
        except:
            page.locator('#nav-quick').get_by_text('Bill of Lading No.').click()
    page.wait_for_timeout(500)
    page.locator('#NO').click(); page.locator('#NO').fill(number)
    page.once('dialog', lambda d: d.dismiss())
    page.get_by_role('button', name='Submit').click()
    page.wait_for_timeout(8000)


def oocl_navigate(page: Page, number: str):
    page.goto(CARRIERS["OOCL"], wait_until="networkidle")
    try: page.locator('button:has-text("Accept"), button:has-text("agree")').first.click(timeout=5000)
    except: pass
    page.wait_for_timeout(2000)
    try:
        page.locator('input[type="text"]:visible, textarea:visible').first.fill(number)
        page.locator('button:has-text("Search"), button:has-text("Track")').first.click()
    except: pass
    page.wait_for_timeout(5000)


def hmm_navigate(page: Page, number: str):
    page.goto(CARRIERS["HMM"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    try: page.locator('button:has-text("Accept"), button:has-text("OK")').first.click(timeout=3000)
    except: pass
    page.wait_for_timeout(2000)
    try:
        if detect_number_type(number) == "container":
            page.locator('tr:has-text("Container No.")').first.locator('input').first.fill(number)
        else:
            page.locator('tr:has-text("B/L No.")').first.locator('input').first.fill(number)
    except:
        try:
            page.locator('input[placeholder*="B/L"], input[placeholder*="CNTR"]').first.fill(number)
            page.keyboard.press("Enter"); page.wait_for_timeout(5000); return
        except: pass
    try: page.get_by_role('button', name='Retrieve').click()
    except: page.locator('button:has-text("Retrieve")').first.click()
    page.wait_for_timeout(5000)


def cosco_navigate(page: Page, number: str):
    search_number = number
    try: page.goto(CARRIERS["COSCO"], wait_until="networkidle", timeout=60000)
    except: pass
    try: page.get_by_role("button", name="Allow All").click(timeout=8000)
    except: pass
    def do_search(parent):
        try:
            # Click the dropdown to open it. It usually starts with "Booking No."
            parent.get_by_text("Booking No.").first.click(timeout=3000)
            # Select appropriate type
            if detect_number_type(search_number) == "bl":
                parent.get_by_text("B/L No.", exact=True).last.click(timeout=3000)
            else:
                parent.get_by_text("Container No.", exact=True).last.click(timeout=3000)
        except:
            pass
            
        inp = parent.get_by_role("textbox").last
        inp.fill(search_number)
        parent.get_by_role("button", name="Search").first.click()

    try:
        do_search(page)
    except:
        try:
            frame = page.frame_locator("#scctCargoTracking")
            do_search(frame)
        except:
            pass

    page.wait_for_timeout(8000)


# def hapaglloyd_navigate(page: Page, number: str):
#     """Navigate Hapag-Lloyd's redesigned tracking page."""
#     try:
#         page.goto(CARRIERS["Hapag-Lloyd"], wait_until="domcontentloaded", timeout=60000)
#     except:
#         pass
#     page.wait_for_timeout(3000)

#     # ── Cookie consent: click "Select All" ──
#     try:
#         page.get_by_role('button', name='Select All').click(timeout=5000)
#         page.wait_for_timeout(1500)
#     except:
#         # Fallback for old-style cookie buttons
#         for sel in ['button:has-text("Accept all")', 'button:has-text("Confirm my choices")',
#                     'button:has-text("I agree")']:
#             try:
#                 btn = page.locator(sel).first
#                 if btn.is_visible(timeout=2000):
#                     btn.click()
#                     page.wait_for_timeout(1000)
#                     break
#             except:
#                 pass

#     # ── Dismiss onboarding/advertisement pop-ups (click "Next" up to 5 times) ──
#     for _ in range(5):
#         try:
#             next_btn = page.get_by_role('button', name='Next')
#             if next_btn.is_visible(timeout=2000):
#                 next_btn.click()
#                 page.wait_for_timeout(1000)
#             else:
#                 break
#         except:
#             break

#     # ── Also dismiss any "Skip", "Close", "OK", or "Got it" buttons ──
#     for name in ['Skip', 'Close', 'OK', 'Got it', 'Done']:
#         try:
#             btn = page.get_by_role('button', name=name)
#             if btn.is_visible(timeout=1000):
#                 btn.click()
#                 page.wait_for_timeout(500)
#         except:
#             pass

#     page.wait_for_timeout(1500)

#     # ── Enter container number in the searchbox ──
#     try:
#         searchbox = page.get_by_role('searchbox', name='Container, Booking or B/L No.')
#         searchbox.wait_for(state="visible", timeout=10000)
#         searchbox.click()
#         searchbox.fill(number)
#         page.wait_for_timeout(500)
#     except:
#         # Fallback: try any visible text input
#         try:
#             page.locator('input[type="text"]:visible, input[type="search"]:visible').first.fill(number)
#             page.wait_for_timeout(500)
#         except:
#             pass

#     # ── Navigate directly to the tracking URL with the container number ──
#     tracking_url = f"https://www.hapag-lloyd.com/solutions/tracking/#/{number}"
#     page.goto(tracking_url, wait_until="domcontentloaded", timeout=30000)
#     page.wait_for_timeout(3000)

#     # ── Wait for results: .hal-event elements or container number text ──
#     try:
#         page.wait_for_selector('.hal-event, [class*="tracking-result"], [class*="hal-event__col"]',
#                                timeout=20000)
#     except:
#         pass

    
#     # ── Click the chevron button inside the container row to expand event details ──
#     try:
#         page.evaluate("""
#             const btn = document.querySelector("tr.q-tr.q-tr--hal button");
#             if (btn) btn.click();
#         """)
#         page.wait_for_timeout(1500)
#     except:
#         pass  

#     # ── Wait for event rows to render ──
#     try:
#         page.wait_for_selector('.hal-event', timeout=15000)
#     except:
#         pass
#     page.wait_for_timeout(2000)

#     try:
#         page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
#     except:
#         pass

def _hapag_wait_for(page, js_condition, timeout=15, interval=0.5):
    """Poll a JS expression until truthy or timeout."""
    for _ in range(int(timeout / interval)):
        try:
            result = page.evaluate(js_condition)
            if result:
                return result
        except:
            pass
        time.sleep(interval)
    return None
 
 
def _hapag_hide_chat(page):
    """Kill Hapag 'Hello' chat widget via CSS injection."""
    try:
        page.evaluate("""() => {
            // Click close buttons on chat popups
            document.querySelectorAll(
                '[class*="chat"] button, button[title="Close"], [id*="chat"] button'
            ).forEach(b => { try { b.click(); } catch(e) {} });
            // Hide all chat widget containers
            const s = document.createElement('style');
            s.textContent = `
                [class*="chat-widget"], [class*="chatWidget"],
                [class*="LiveChat"], [id*="chat-widget"],
                [id*="livechat"], iframe[title*="chat"],
                iframe[src*="chat"], iframe[src*="livechat"],
                div[style*="z-index"][style*="fixed"][style*="bottom"]
                { display:none!important; visibility:hidden!important; }
            `;
            document.head.appendChild(s);
        }""")
    except:
        pass
 
 
def _hapag_dismiss_overlays(page, max_rounds=12):
    """Dismiss sequential onboarding popups."""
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
            log.info("Hapag overlay dismissed: '%s'", clicked)
            time.sleep(0.8)
        else:
            break
 
 
# ══════════════════════════════════════════════════════════════════════
#  REPLACEMENT: _hapag_vessel_terminal
# ══════════════════════════════════════════════════════════════════════
 
def _hapag_vessel_terminal(page, tracking_number, vessel_name, arrival_place,
                           final_result, save_dir):
    """
    Navigate Hapag vessel tracker to get terminal + ETA.
    Uses the proven polling + JS flow from hapag_track.py.
    Modifies final_result in-place AND re-saves result.json.
    """
    log.info("Hapag vessel tracking: vessel=%s port=%s", vessel_name, arrival_place)
 
    # ── Step 1: Click Vessel Tracker → navigates to new page ──
    try:
        with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
            page.get_by_role("link", name="Vessel Tracker").first.click()
        log.info("Navigated to Vessel Tracker: %s", page.url)
    except Exception as e:
        log.warning("Vessel Tracker navigation failed: %s", e)
        return
 
    # Handle Cloudflare on new page
    for attempt in range(5):
        try:
            cf = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
            cf.locator("body").click(timeout=1500)
            log.info("Clicked Cloudflare Turnstile (attempt %d)", attempt)
            time.sleep(2)
        except:
            break
        time.sleep(0.5)
 
    _hapag_dismiss_overlays(page)
 
    # ── Step 2: Find and fill vessel search input via JS ──
    search_text = vessel_name.upper()
 
    input_found = _hapag_wait_for(page, """() => {
        const inp = document.querySelector('input.inputCombo')
            || document.querySelector('input.sizeGiganticCombo')
            || document.querySelector('#ext-gen146');
        return inp ? true : false;
    }""", timeout=10)
 
    if not input_found:
        log.warning("Vessel search input not found")
        save_screenshot(page.screenshot(full_page=True), tracking_number,
                        "vessel_no_input", save_dir)
        return
 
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
 
    # ── Step 3: Pick matching dropdown item via JS ──
    dropdown_found = _hapag_wait_for(page, f"""() => {{
        const items = [...document.querySelectorAll(
            '.x-combo-list-item, [role="option"], .x-boundlist-item'
        )];
        const match = items.find(
            i => i.textContent.trim().toUpperCase().includes('{search_text}')
        );
        if (match) {{ match.click(); return true; }}
        return false;
    }}""", timeout=8)
 
    if not dropdown_found:
        try:
            page.get_by_text(search_text, exact=True).first.click(timeout=5000)
            log.info("Selected '%s' via text fallback", search_text)
        except:
            log.warning("Dropdown item '%s' not found", search_text)
            save_screenshot(page.screenshot(full_page=True), tracking_number,
                            "vessel_dropdown_fail", save_dir)
            return
 
    log.info("Selected vessel from dropdown")
    time.sleep(1)
 
    # ── Step 4: Click "Find" ──
    page.get_by_role("button", name="Find").click()
    log.info("Clicked 'Find'")
 
    # ── Step 5: Wait for results table (poll, no fixed sleep) ──
    table_ready = _hapag_wait_for(page, """() => {
        return document.querySelector("th") &&
            [...document.querySelectorAll("th")].some(
                th => th.textContent.includes("Port")
            );
    }""", timeout=20)
 
    if not table_ready:
        log.warning("Vessel results table did not load")
        save_screenshot(page.screenshot(full_page=True), tracking_number,
                        "vessel_no_table", save_dir)
        return
 
    log.info("Vessel results table loaded")
 
    # ── Step 6: Find port row and click its radio via JS ──
    ap_upper = arrival_place.strip().upper()
 
    click_result = page.evaluate(f"""() => {{
        const rows = document.querySelectorAll(
            '#schedules_vessel_tracing_f\\\\:hl68 tbody tr'
        );
        for (const row of rows) {{
            const texts = [...row.querySelectorAll('.nonEditableContent')]
                .map(x => x.innerText.trim().toUpperCase());
            const portMatch = texts.some(
                t => t === '{ap_upper}' ||
                     t.includes('{ap_upper}') ||
                     '{ap_upper}'.includes(t)
            );
            if (portMatch) {{
                const label = row.querySelector('label');
                if (label) {{ label.click(); return 'label'; }}
                const td = row.querySelector('td');
                if (td) {{ td.click(); return 'td'; }}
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
        log.warning("Port '%s' not found in vessel table", ap_upper)
        save_screenshot(page.screenshot(full_page=True), tracking_number,
                        "vessel_row_not_found", save_dir)
        return
 
    log.info("Clicked port row via: %s", click_result)
    time.sleep(1)
 
    # ── Step 7: Click "Terminal" ──
    try:
        page.get_by_role("button", name="Terminal").click()
    except:
        try:
            page.locator("input[value='Terminal']").first.click()
        except:
            log.warning("Terminal button not found")
            return
    log.info("Clicked 'Terminal'")
 
    # ── Step 8: Wait for terminal results and scrape (poll) ──
    terminal_data_str = _hapag_wait_for(page, """() => {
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
            if (terminal) return JSON.stringify({terminal: terminal, date: date});
        }
        return false;
    }""", timeout=15)
 
    # Take screenshot
    _hapag_hide_chat(page)
    save_screenshot(page.screenshot(full_page=True), tracking_number,
                    "vessel_terminal", save_dir)
 
    if not terminal_data_str:
        log.warning("Terminal results not found after polling")
        return
 
    terminal_data = json.loads(terminal_data_str)
    new_terminal = terminal_data.get("terminal")
    new_date_raw = terminal_data.get("date")
 
    if not new_terminal:
        log.warning("Terminal value is empty")
        return
 
    log.info("Vessel tracker result: terminal=%s date=%s", new_terminal, new_date_raw)
 
    # ── Step 9: Override final_result with new terminal and ETA ──
    final_result["pod_terminal"] = new_terminal
 
    if new_date_raw:
        # Parse the date — try common formats
        new_eta = None
        # "YYYY-MM-DD" → "DD-MM-YYYY"
        m = re.match(r'(\d{4})-(\d{2})-(\d{2})', new_date_raw)
        if m:
            new_eta = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        # "DD-MM-YYYY" already correct
        elif re.match(r'\d{2}-\d{2}-\d{4}', new_date_raw):
            new_eta = new_date_raw
        # "DD/MM/YYYY"
        elif re.match(r'(\d{2})/(\d{2})/(\d{4})', new_date_raw):
            m2 = re.match(r'(\d{2})/(\d{2})/(\d{4})', new_date_raw)
            new_eta = f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
 
        if new_eta:
            final_result["eta"] = new_eta
            log.info("Overrode ETA → %s", new_eta)
 
    log.info("Overrode pod_terminal → %s", new_terminal)
 
    # ── Step 10: Re-save result.json with updated terminal + ETA ──
    save_result_json(tracking_number, final_result, save_dir)
    log.info("Re-saved result.json with vessel terminal data")

def hapaglloyd_navigate(page: Page, number: str):
    """Navigate Hapag-Lloyd's redesigned tracking page."""
    try:
        page.goto(CARRIERS["Hapag-Lloyd"], wait_until="domcontentloaded",
                  timeout=60000)
    except:
        pass
    time.sleep(2)
 
    # ── Dismiss all overlays (cookie consent + onboarding popups) ──
    _hapag_dismiss_overlays(page)
    _hapag_hide_chat(page)
 
    time.sleep(1)
 
    # ── Enter container number in the searchbox ──
    try:
        searchbox = page.get_by_role(
            'searchbox', name='Container, Booking or B/L No.'
        )
        searchbox.wait_for(state="visible", timeout=10000)
        searchbox.click()
        searchbox.fill(number)
        time.sleep(0.5)
    except:
        try:
            page.locator(
                'input[type="text"]:visible, input[type="search"]:visible'
            ).first.fill(number)
        except:
            pass
 
    # ── Navigate directly to tracking URL ──
    tracking_url = (
        f"https://www.hapag-lloyd.com/solutions/tracking/#/{number}"
    )
    page.goto(tracking_url, wait_until="domcontentloaded", timeout=30000)
    time.sleep(2)
 
    # ── Wait for results ──
    try:
        page.wait_for_selector(
            '.hal-event, [class*="tracking-result"], [class*="hal-event__col"]',
            timeout=20000
        )
    except:
        pass
 
    # ── Click container row via JS to expand events ──
    _hapag_wait_for(page, f"""() => {{
        const row = [...document.querySelectorAll("tr.q-tr.q-tr--hal")]
            .find(r => r.textContent.includes("{number}"));
        if (row) {{ row.click(); return true; }}
        return false;
    }}""", timeout=10)
 
    # Also try chevron button fallback
    try:
        page.evaluate("""
            const btn = document.querySelector("tr.q-tr.q-tr--hal button");
            if (btn) btn.click();
        """)
    except:
        pass
 
    # ── Wait for event rows ──
    _hapag_wait_for(page, """() => {
        return document.querySelectorAll('.hal-event').length > 0;
    }""", timeout=15)
 
    time.sleep(1)
 
    # ── Hide chat widget before any screenshots ──
    _hapag_hide_chat(page)
 
    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except:
        pass


def zim_navigate(page: Page, number: str):
    page.goto(CARRIERS["ZIM"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    try: page.get_by_role('button', name='I Agree').click(timeout=5000)
    except: pass
    try:
        box = page.get_by_role('textbox', name='shipping tracking')
        box.click(timeout=5000); box.fill(""); box.fill(number)
        page.get_by_role('button', name='Search', exact=True).click()
    except: pass
    page.wait_for_timeout(8000)


NAV_REGISTRY = {
    "MSC": msc_navigate, "Maersk": maersk_navigate, "ONE": one_navigate,
    "Yang Ming": yangming_navigate, "Evergreen": evergreen_navigate,
    "OOCL": oocl_navigate, "HMM": hmm_navigate, "COSCO": cosco_navigate,
    "Hapag-Lloyd": hapaglloyd_navigate, "ZIM": zim_navigate,
}


# ══════════════════════════════════════════════════════════════════════
#  STEALTH BYPASSES (HMM + Hapag-Lloyd)
# ══════════════════════════════════════════════════════════════════════

def hmm_stealth_search(tracking_number: str, save_dir: str = None) -> dict:
    log.info("HMM: Starting Stealth Bypass for %s...", tracking_number)
    final_result = {"error": "HMM stealth bypass failed"}

    def stealth_action(page):
        nonlocal final_result
        try:
            page.set_viewport_size({"width": 1280, "height": 720}); time.sleep(3)
            try:
                if page.locator('text="Your access is blocked"').is_visible(timeout=5000):
                    page.locator('button:has-text("OK")').first.click(); time.sleep(2)
            except: pass
            cntr = page.locator('input[name="srchCntrNo1"]')
            cntr.wait_for(state="visible", timeout=10000)
            cntr.dblclick(); page.keyboard.press("Control+A"); page.keyboard.press("Delete")
            cntr.fill(tracking_number); time.sleep(0.5)
            page.get_by_role('button', name='Retrieve').click(); time.sleep(10)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            console_result = _try_console_extract(page, "HMM", tracking_number, save_dir)
            if console_result:
                final_result = console_result
            else:
                final_result = extract_with_vision(page, "HMM", tracking_number, save_dir=save_dir)
        except Exception as e:
            final_result = {"error": str(e)}

    def _run():
        nonlocal final_result
        try:
            chrome = cfg.BROWSER_CHROME_PATH
            StealthyFetcher.fetch(
                CARRIERS["HMM"], headless=False, solve_cloudflare=True,
                block_webrtc=True, hide_canvas=True,
                network_idle=True, google_search=True, wait=5, page_action=stealth_action)
        except Exception as e:
            final_result = {"error": f"Scrapling error: {e}"}

    with ThreadPoolExecutor(max_workers=1) as ex:
        for attempt in range(3):
            try:
                ex.submit(_run).result(timeout=300)
                if "error" not in final_result: break
            except Exception as e:
                final_result = {"error": f"HMM stealth failed: {e}"}
                time.sleep(2)
    return final_result


# def hapaglloyd_stealth_search(tracking_number: str, save_dir: str = None) -> dict:
#     log.info("Hapag-Lloyd: Starting Stealth Bypass...")
#     final_result = {"error": "Search failed or timed out"}

#     def stealth_action(page):
#         nonlocal final_result
#         try:
#             page.set_viewport_size({"width": 1280, "height": 720}); time.sleep(2)
#             for sel in ['button:has-text("Confirm my choices")', 'button:has-text("Accept all")',
#                         'button:has-text("I agree")']:
#                 btn = page.locator(sel).first
#                 if btn.is_visible(): btn.click(); time.sleep(1.5); break
#             try: page.wait_for_load_state("networkidle", timeout=15000)
#             except: pass
#             time.sleep(3)
#             tab = page.locator('span.bs-sidebar-nav__sublink-label:has-text("by Container")')
#             tab.wait_for(state="visible", timeout=10000); tab.click(); time.sleep(1.5)
#             inp = page.locator('input.hal-olb-input[maxlength="13"]').first
#             inp.wait_for(state="visible", timeout=15000); inp.click(); time.sleep(0.3)
#             page.keyboard.press("Control+A"); page.keyboard.press("Delete")
#             inp.fill(tracking_number); time.sleep(0.5)
#             page.locator('button.hal-button--primary:has-text("Find")').first.click()
            
#             # Wait for vessel name / tracking results to load
#             try:
#                 page.wait_for_load_state("networkidle", timeout=15000)
#             except:
#                 pass
            
#             # Wait for specific result indicators if possible, or fallback to sleep
#             for _ in range(10):
#                 if page.locator('table').count() > 0 or page.locator('.hal-table, .hal-tracking-result').is_visible():
#                     break
#                 time.sleep(1)
#             time.sleep(5)
            
#             final_result = extract_with_vision(page, "Hapag-Lloyd", tracking_number, save_dir=save_dir)

#             # Vessel tracker for terminal info
#             if "error" not in final_result:
#                 arrival_place = final_result.get("pod")
#                 vessel_name = final_result.get("arrival_vessel")
#                 if arrival_place and vessel_name:
#                     try:
#                         _hapag_vessel_terminal(page, tracking_number, vessel_name,
#                                                 arrival_place, final_result, save_dir)
#                     except Exception as e:
#                         log.warning("Hapag vessel/terminal failed: %s", e)
#         except Exception as e:
#             final_result = {"error": str(e)}

#     def _run():
#         nonlocal final_result
#         try:
#             chrome = cfg.BROWSER_CHROME_PATH
#             StealthyFetcher.fetch(
#                 CARRIERS["Hapag-Lloyd"], headless=False, solve_cloudflare=True,
#                 browser_type="chromium", executable_path=chrome,
#                 block_webrtc=True, hide_canvas=True, network_idle=True,
#                 google_search=True, wait=3, page_action=stealth_action)
#         except Exception as e:
#             final_result = {"error": f"Scrapling error: {e}"}

#     with ThreadPoolExecutor(max_workers=1) as ex:
#         for attempt in range(3):
#             try:
#                 ex.submit(_run).result(timeout=300)
#                 if "error" not in final_result: break
#             except Exception as e:
#                 final_result = {"error": f"Hapag stealth failed: {e}"}
#                 time.sleep(2)
#     return final_result

def hapaglloyd_stealth_search(tracking_number: str, save_dir: str = None) -> dict:
    log.info("Hapag-Lloyd: Starting Stealth Bypass for %s...", tracking_number)
    final_result = {"error": "Search failed or timed out"}
 
    def stealth_action(page):
        nonlocal final_result
        try:
            page.set_viewport_size({"width": 1280, "height": 720})
            time.sleep(2)
 
            # ── Dismiss all overlays (cookie consent + onboarding) ──
            _hapag_dismiss_overlays(page)
            _hapag_hide_chat(page)
 
            time.sleep(1)
 
            # ── Fill searchbox ──
            try:
                sb = page.get_by_role(
                    'searchbox', name='Container, Booking or B/L No.'
                )
                sb.wait_for(state="visible", timeout=10000)
                sb.click()
                sb.fill(tracking_number)
                time.sleep(1)
            except:
                try:
                    page.locator(
                        'input[type="text"]:visible, '
                        'input[type="search"]:visible'
                    ).first.fill(tracking_number)
                except:
                    pass
 
            # ── Navigate to tracking URL ──
            tracking_url = (
                f"https://www.hapag-lloyd.com/solutions/tracking/#/{tracking_number}"
            )
            page.goto(tracking_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
 
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except:
                pass
 
            # ── Click chevron to expand container row ──
            try:
                page.evaluate("""
                    const btn = document.querySelector("tr.q-tr.q-tr--hal button");
                    if (btn) btn.click();
                """)
                time.sleep(1)
            except:
                pass
 
            # ── Also try the JS row-click pattern ──
            _hapag_wait_for(page, f"""() => {{
                const row = [...document.querySelectorAll("tr.q-tr.q-tr--hal")]
                    .find(r => r.textContent.includes("{tracking_number}"));
                if (row) {{ row.click(); return true; }}
                return false;
            }}""", timeout=10)
 
            # ── Poll for .hal-event rows ──
            events_found = _hapag_wait_for(page, """() => {
                return document.querySelectorAll('.hal-event').length > 0;
            }""", timeout=20)
 
            if not events_found:
                time.sleep(5)
 
            # Scroll to load all events
            try:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            except:
                pass
            time.sleep(1)
 
            # ── Try console extraction first (no Gemini) ──
            console_result = _try_console_extract(
                page, "Hapag-Lloyd", tracking_number, save_dir
            )
            if console_result:
                final_result = console_result
            else:
                final_result = extract_with_vision(
                    page, "Hapag-Lloyd", tracking_number, save_dir=save_dir
                )
 
            if "error" in final_result:
                log.warning("Hapag-Lloyd: extraction failed: %s",
                            final_result["error"])
                return
 
            # ── Container screenshot (full page, no chat widget) ──
            _hapag_hide_chat(page)
            save_screenshot(
                page.screenshot(full_page=True),
                tracking_number, "tracking_container", save_dir
            )
 
            # ── Vessel Terminal Enrichment ──
            vessel_name = (
                final_result.get("arrival_vessel")
                or final_result.get("loaded_vessel")
            )
            arrival_place = final_result.get("pod")
 
            if vessel_name and arrival_place:
                try:
                    _hapag_vessel_terminal(
                        page, tracking_number, vessel_name,
                        arrival_place, final_result, save_dir
                    )
                    # _hapag_vessel_terminal already re-saves result.json
                except Exception as e:
                    log.warning("Hapag vessel/terminal failed: %s", e)
            else:
                log.info("Hapag: skipping vessel tracker "
                         "(vessel=%s, port=%s)", vessel_name, arrival_place)
 
        except Exception as e:
            final_result = {"error": str(e)}
            log.error("Hapag-Lloyd stealth_action failed: %s", e)
 
    def _run():
        nonlocal final_result
        try:
            kw = {
                "headless": False,
                "solve_cloudflare": True,
                "block_webrtc": True,
                "hide_canvas": True,
                "network_idle": True,
                "google_search": True,
                "wait": 5,
                "page_action": stealth_action,
            }
            chrome = None
            if chrome and os.path.exists(chrome):
                kw["executable_path"] = chrome
            StealthyFetcher.fetch(CARRIERS["Hapag-Lloyd"], **kw)
        except Exception as e:
            final_result = {"error": f"Scrapling error: {e}"}
 
    with ThreadPoolExecutor(max_workers=1) as ex:
        for attempt in range(3):
            try:
                ex.submit(_run).result(timeout=300)
                if "error" not in final_result:
                    break
            except Exception as e:
                final_result = {"error": f"Hapag stealth failed: {e}"}
                time.sleep(2)
 
    return final_result


def _hapag_vessel_terminal(page, tracking_number, vessel_name, arrival_place, final_result, save_dir):
    """Navigate Hapag vessel tracker to get terminal info."""
    log.info("Hapag-Lloyd: Starting vessel tracking for terminal. Vessel: %s", vessel_name)
    try:
        # Click Vessel Tracker
        page.get_by_role("link", name="Vessel Tracker").first.click()
        time.sleep(3)

        # Bypass Cloudflare if it appears on the new page
        for _ in range(8):
            try:
                cf_frame = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
                if cf_frame:
                    cf_frame.locator("body").click(timeout=1500)
                    log.info("Hapag-Lloyd: Clicked Cloudflare Turnstile in Vessel Tracker via frame_locator")
                    time.sleep(2)
            except: pass
            time.sleep(1)
        time.sleep(3)

        # Search for vessel using JS
        vessel_js = """(vname) => {
            return new Promise((resolve) => {
                const input = document.querySelector('input[type="text"]') || document.querySelector("#ext-gen146");
                if (!input) { resolve("Input not found"); return; }
                
                input.focus();
                input.value = vname;
                input.dispatchEvent(new Event("input", { bubbles: true }));
                input.dispatchEvent(new Event("keyup", { bubbles: true }));
                
                setTimeout(() => {
                    const item = [...document.querySelectorAll(".x-combo-list-item")]
                        .find(el => el.textContent.trim().toUpperCase() === vname.toUpperCase());
                    
                    if (item) item.click();
                    
                    setTimeout(() => {
                        let findBtn = document.querySelector('button[id*="schedules_vessel_tracing"]');
                        if (!findBtn) {
                            const btns = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], a'));
                            findBtn = btns.find(b => {
                                const text = (b.textContent || b.value || '').trim().toUpperCase();
                                return text === 'FIND' || text === 'SEARCH';
                            });
                        }
                        if (findBtn) {
                            findBtn.click();
                            resolve("Success");
                        } else {
                            resolve("Find button not found");
                        }
                    }, 500);
                }, 1500);
            });
        }"""
        
        js_res = page.evaluate(vessel_js, vessel_name)
        log.info("Hapag-Lloyd: JS Vessel Search execution result: %s", js_res)
        
        # Wait for results table to load
        for _ in range(15):
            if page.locator("table[id*='schedules_vessel_tracing'] tbody tr").count() > 0:
                break
            time.sleep(1)
        time.sleep(2)

        # Find arrival place row and select its radio button
        ap_upper = arrival_place.strip().upper()
        
        found_row = page.evaluate("""(apUpper) => {
            const rows = document.querySelectorAll("table[id*='schedules_vessel_tracing'] tbody tr");
            for (const row of rows) {
                const portCell = row.querySelector("td:nth-child(3) .nonEditableContent");
                if (portCell && portCell.textContent.trim().toUpperCase().includes(apUpper)) {
                    const radio = row.querySelector('input[type="radio"]');
                    if (radio) {
                        radio.click();
                        return true;
                    }
                }
            }
            return false;
        }""", ap_upper)

        if found_row:
            log.info("Hapag-Lloyd: Selected row for %s via JS.", ap_upper)
            time.sleep(1)
            
            # Click terminal button
            try: page.get_by_role("button", name="Terminal").first.click()
            except: page.locator("input[value='Terminal']").first.click()
            
            time.sleep(3)
            
            # Extract terminal and date via JS
            result = page.evaluate("""() => {
                const tables = document.querySelectorAll("table[id*='schedules_vessel_tracing']");
                if (tables.length === 0) return null;
                const lastTable = tables[tables.length - 1];
                const row = lastTable.querySelector("tbody tr");
                if (row) {
                    const terminal = row.querySelector("td:nth-child(2) .nonEditableContent")?.textContent.trim();
                    const date = row.querySelector("td:nth-child(3) .nonEditableContent")?.textContent.trim();
                    return { terminal, date };
                }
                return null;
            }""")
            
            if result and result.get("terminal"):
                final_result["pod_terminal"] = result["terminal"]
                tdate = result["date"]
                
                # Parse date format if needed
                m = re.match(r'(\d{4})-(\d{2})-(\d{2})', tdate)
                if m:
                    tdate = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                if re.match(r'\d{2}-\d{2}-\d{4}', tdate):
                    final_result["eta"] = tdate
                log.info("Hapag-Lloyd: Extracted terminal: %s, ETA: %s", final_result["pod_terminal"], final_result.get("eta"))
            else:
                log.warning("Hapag-Lloyd: Terminal data not found in result page.")
        else:
            log.warning("Hapag-Lloyd: Row for %s not found in table.", ap_upper)
                    
        # Screenshot
        save_screenshot(page.screenshot(full_page=True), tracking_number + "_terminal", "vessel_terminal", save_dir)
    except Exception as e:
        log.warning("Terminal extraction error: %s", e)


# ══════════════════════════════════════════════════════════════════════
#  ROBUST JSON PARSING (Bug 1 fix)
# ══════════════════════════════════════════════════════════════════════

def _repair_json_advanced(s: str) -> str:
    s = re.sub(r',\s*([}\]])', r'\1', s)
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', ' ', s)
    s = s.replace('\u201c', '"').replace('\u201d', '"')
    s = s.replace('\u2018', "'").replace('\u2019', "'")
    return s


def _close_truncated_json(s: str) -> str:
    in_string = False
    escaped = False
    for ch in s:
        if escaped: escaped = False; continue
        if ch == '\\': escaped = True; continue
        if ch == '"': in_string = not in_string
    if in_string: s += '"'

    ob = 0; osq = 0; ins = False; esc = False
    for ch in s:
        if esc: esc = False; continue
        if ch == '\\': esc = True; continue
        if ch == '"': ins = not ins; continue
        if ins: continue
        if ch == '{': ob += 1
        elif ch == '}': ob -= 1
        elif ch == '[': osq += 1
        elif ch == ']': osq -= 1

    s = re.sub(r',\s*$', '', s.rstrip())
    s += ']' * max(0, osq) + '}' * max(0, ob)
    return s


def _safe_parse_json_tracking(raw: str):
    clean = raw.strip().lstrip('\ufeff\u200b\u200c\u200d')
    clean = clean.replace("```json", "").replace("```", "").strip()

    for parser in [
        lambda: json.loads(clean, strict=False),
        lambda: json.loads(_repair_json_advanced(clean), strict=False),
        lambda: json.loads(_close_truncated_json(_repair_json_advanced(clean)), strict=False),
    ]:
        try: return parser()
        except json.JSONDecodeError: pass

    match = re.search(r'(\{.*\}|\[.*\])', _repair_json_advanced(clean), re.DOTALL)
    if match:
        try: return json.loads(_close_truncated_json(match.group(1)), strict=False)
        except: pass

    try: return json.loads(repair_json(_close_truncated_json(clean)), strict=False)
    except: pass

    raise ValueError(f"JSON parse failed. First 500 chars: {clean[:500]}")

CORE_RULES = """
═══════════════════════════════════════════════════════════════
CORE EXTRACTION RULES (apply to ALL carriers)
═══════════════════════════════════════════════════════════════
 
STEP 1: Read ALL visible event rows into all_events. This is MANDATORY.
        If all_events is empty your extraction is INVALID.
STEP 2: Derive pol, pod, etd, eta, vessels, transshipments from all_events.
 
── VESSEL vs TRANSPORT MODE ──
TRANSPORT MODE keywords (NEVER a vessel name):
  "LADEN", "EMPTY", "RAIL", "TRUCK", "BARGE", "WATERWAY", "FEEDER"
Real vessel names are multi-word proper nouns: "MSC VITA", "HAMBURG EXPRESS".
 
── VESSEL + VOYAGE SPLITTING ──
Carriers merge vessel+voyage in one cell. The VOYAGE is the LAST token
(3-7 alphanumeric chars with at least one digit).
  "MSC VITA NL623R"  → vessel="MSC VITA", voyage="NL623R"
  "X-PRESS PISCES / 625S" → vessel="X-PRESS PISCES", voyage="625S"
  "ZIM AMERICA/41/E" → vessel="ZIM AMERICA", voyage="41E"
Pop the last code token. Everything before it = vessel name.
Strip slashes when splitting.
 
── SAME VESSEL, DIFFERENT VOYAGE = DIRECT ──
Vessels use different voyage codes for different route segments.
  "MSC MIGSAN NZ624R" at POL + "MSC MIGSAN NZ629A" at POD = SAME vessel.
Compare ONLY vessel NAME (ignore voyage). Same name → direct = true.
NEVER invent a different vessel name because the voyage code changed.
 
── POL (Port of Loading) ──
The FIRST event where cargo loads onto a REAL ocean vessel.
  "Loaded on Vessel", "Export Loaded on Vessel", "Load on [VESSEL]",
  "Shipped Onboard", "Loaded"
 
── ETD ──
PRIORITY ORDER — use FIRST match at the POL:
  1. "Vessel departure" / "Vessel departed" / "Departure" / "Sailed"
  2. "Estimated Time of Departure" (with real vessel name)
  3. "Loaded on Vessel" date (ONLY if no departure event exists)
 
NEVER use as ETD — these are YARD OPERATIONS, not vessel departures:
  ✗ "Gate in" — container entered terminal yard. Can be WEEKS before departure!
  ✗ "Gate out Empty" / "Gate out" — container moved within or out of yard
  ✗ "Export received at CY" — cargo received at container yard
  ✗ "Empty to Shipper" / "Empty Container Release"
  ✗ "Gate In to Outbound Terminal"
  ✗ "Departure from" when Transport = Truck/Rail/Barge (inland movement)
  ✗ "Arrival in" when Transport = Truck/Rail/Barge (inland movement)
  ✗ ANY event where the Transport/Vessel column is NOT a real vessel name
 
KEY INSIGHT: "Gate in" is the FIRST event at a port and has the EARLIEST date.
Gemini tends to grab the first date it sees. DO NOT DO THIS.
Always scan PAST "Gate in" to find "Vessel departure" — that is the ETD
 
── POD (Port of Discharge) ──
Port of the LAST event involving a REAL ocean vessel.
Scan bottom-to-top. Skip Waterway/Truck/Rail/Barge events.
 
── ETA ──
"Vessel Arrival" / "Estimated Time of Arrival" / "Arrived" at the POD.
 
── DIRECT vs TRANSSHIPMENT ──
Compare loaded_vessel NAME and arrival_vessel NAME.
  SAME → direct = true, transshipments = []
  DIFFERENT → direct = false, populate transshipments
 
Transshipment = port BETWEEN POL and POD where container changes vessel.
A transshipment port CANNOT be the same as POL or POD.
VESSEL COUNT: N transshipments → N+1 unique ocean vessels.
 
── PRE-CARRIAGE ──
Inland movement from a DIFFERENT city to the POL.
Same city as POL → pre_carriage = []. No exceptions.
"Gate out Empty", "Empty Container Release" at POL city → NOT pre-carriage.
 
── ON-CARRIAGE ──
Inland delivery from POD to a DIFFERENT city.
Same city as POD → carrier_on_carriage = []. No exceptions.
"Gate Out from Inbound Terminal", "Empty Container Returned" at POD → NOT on-carriage.
 
── CHINESE PORT "pt" SUFFIX ──
ONLY these Chinese cities: Shanghai, Ningbo, Qingdao, Yantian, Xiamen,
Shekou, Shenzhen, Guangzhou, Nansha, Tianjin, Dalian, Fuzhou, Chiwan,
Taicang, Hong Kong → append " pt" (e.g. "Xiamen pt", "Fuzhou pt").
NEVER add "pt" to non-Chinese ports.
 
── STATUS ──
"Delivered" — container returned/released to consignee
"Discharged" — unloaded at POD, not yet delivered
"In Transit" — at sea between ports
"Loaded" — loaded, vessel not departed
"Booked" — booking confirmed, no movement
 
── DATE FORMAT (MANDATORY) ──
ALL dates: DD-MM-YYYY.
  Jan=01 Feb=02 Mar=03 Apr=04 May=05 Jun=06
  Jul=07 Aug=08 Sep=09 Oct=10 Nov=11 Dec=12
  "08 Aug 2026" → "08-08-2026" (NOT "08-06-2026")
  "14/07/2026"  → "14-07-2026"
  "2026-06-22"  → "22-06-2026"
  "02-Jun-2026" → "02-06-2026"
 
═══════════════════════════════════════════════════════════════
OUTPUT — Return ONLY valid JSON (no markdown, no fences):
═══════════════════════════════════════════════════════════════
{
  "carrier": "Carrier Name",
  "tracking_number": "Container/BL Number",
  "status": "In Transit | Loaded | Discharged | Delivered | Booked",
  "container_type": "e.g. 40' HIGH CUBE or null",
  "pol": "Port of Loading city",
  "pol_terminal": "Terminal at POL or null",
  "etd": "DD-MM-YYYY",
  "loaded_vessel": "FULL vessel name at POL",
  "loaded_voyage": "Voyage code at POL",
  "pod": "Port of Discharge city",
  "pod_terminal": "Terminal at POD or null",
  "eta": "DD-MM-YYYY",
  "arrival_vessel": "FULL vessel name at POD",
  "arrival_voyage": "Voyage code at POD",
  "direct": true or false,
  "transshipments": [
    {
      "port": "Transshipment port",
      "terminal": "Terminal or null",
      "eta": "DD-MM-YYYY (arrival at this port)",
      "etd": "DD-MM-YYYY (departure from this port)",
      "vessel_in": "Arriving vessel name",
      "vessel_out": "Departing vessel name",
      "voyage_in": "Arriving voyage code",
      "voyage_out": "Departing voyage code"
    }
  ],
  "pre_carriage": [
    {
      "receipt_place": "Inland origin (MUST differ from POL city)",
      "departure_date": "DD-MM-YYYY",
      "departure_terminal": "Terminal or null",
      "transport_mode": "Truck | Rail | Barge | Vessel"
    }
  ],
  "carrier_on_carriage": [
    {
      "arrival_place": "Inland destination (MUST differ from POD city)",
      "arrival_date": "DD-MM-YYYY",
      "transport_mode": "Waterway | Truck | Rail | Barge"
    }
  ],
  "all_events": [
    {"date": "DD-MM-YYYY", "location": "Place", "event": "Description",
     "vessel": "Vessel or state", "voyage": "Code or null", "terminal": "Terminal or null"}
  ]
}
 
If the page shows an error or no results: {"error": "No tracking results found"}
 
FINAL VALIDATION:
□ all_events is populated with EVERY visible row
□ loaded_vessel & arrival_vessel are FULL names READ from the screen
□ Same vessel name → direct=true, transshipments=[]
□ Different vessel names → direct=false, transshipments populated
□ No transshipment port == POL or POD
□ Pre-carriage origin ≠ POL city, On-carriage dest ≠ POD city
□ ETD from departure event, NOT yard operation
□ All dates DD-MM-YYYY with correct month numbers"""
 
 
# ══════════════════════════════════════════════════════════════════════
#  MSC
# ══════════════════════════════════════════════════════════════════════
 
CARRIER_PROMPT_MSC = """You are extracting tracking data from an MSC container tracking screenshot.
 
── MSC PAGE LAYOUT ──
TOP HEADER shows: Container Number, Shipped From, Port of Load, Port of Discharge, Shipped To, Transhipment
CONTAINER BOX shows: Container number, Type (e.g. 20' DRY VAN), Latest move, POD ETA
EVENT TABLE columns: Date | Location | Description | Empty/Laden/Vessel/Voyage | Equipment handling facility name
 
The "Empty/Laden/Vessel/Voyage" column shows EITHER:
  • "EMPTY" or "LADEN" — transport state (yard events). NEVER a vessel name.
  • "MSC MIGSAN NZ624R" — vessel + voyage combined (ocean events).
 
There may be a "Show all*" link for intermediate port calls. If collapsed,
extract only the visible events.
 
── MSC KEY EVENTS ──
  "Empty to Shipper"         → EMPTY → container released from depot
  "Export received at CY"    → LADEN → cargo received at container yard
  "Export Loaded on Vessel"  → [VESSEL VOYAGE] → loaded onto ocean vessel
  "Estimated Time of Departure" → [VESSEL VOYAGE] → vessel departure
  "Estimated Time of Arrival"   → [VESSEL VOYAGE] → vessel arrival at destination
 
CRITICAL: "Export received at CY" / LADEN is a YARD event — its date is NOT the ETD.
The ETD comes from "Estimated Time of Departure" or "Export Loaded on Vessel".
 
── MSC REAL EXAMPLE (Direct Sailing) ──
Header: MSBU3791485 | Durban, ZA → Rotterdam, NL | POD ETA 14/07/2026 | 20' DRY VAN
Events:
  08/06/2026 | Durban, ZA    | Empty to Shipper         | EMPTY            | Msc Depot, 401 Edwin Swales, Durban
  10/06/2026 | Durban, ZA    | Export received at CY    | LADEN            | Durban Gateway Terminal
  13/06/2026 | Durban, ZA    | Export Loaded on Vessel   | MSC MIGSAN NZ624R| Durban Gateway Terminal
  14/07/2026 | Rotterdam, NL | Estimated Time of Arrival | MSC MIGSAN NZ629A| Ect Delta Marine Terminal (Dmt)
 
CORRECT extraction:
  tracking_number = "MSBU3791485"
  container_type = "20' DRY VAN"
  pol = "Durban"
  pol_terminal = "Durban Gateway Terminal"
  etd = "13-06-2026"  ← "Export Loaded on Vessel" (no departure event visible, so use loaded date)
  loaded_vessel = "MSC MIGSAN"    ← split from "MSC MIGSAN NZ624R"
  loaded_voyage = "NZ624R"
  pod = "Rotterdam"
  pod_terminal = "Ect Delta Marine Terminal (Dmt)"
  eta = "14-07-2026"
  arrival_vessel = "MSC MIGSAN"   ← READ from screen: same vessel, different voyage
  arrival_voyage = "NZ629A"
  direct = true                   ← MSC MIGSAN == MSC MIGSAN
  transshipments = []
  pre_carriage = []               ← Durban depot is same city as POL Durban
  status = "In Transit"
 
WRONG: etd="10-06-2026" (Export received at CY is a yard event)
WRONG: arrival_vessel="SOME OTHER VESSEL" (screen clearly says MSC MIGSAN)
WRONG: direct=false with transshipment at Durban (different voyage ≠ different vessel)
 
── MSC TRANSSHIPMENT ETA RULE (CRITICAL) ──
When there is a vessel change, MSC shows these event types in sequence:
  Date_A | Transshipment_Port | "Estimated Time of Arrival"   | VESSEL_1  ← first vessel arrives here
  Date_B | Transshipment_Port | "Full Intended Transshipment" | VESSEL_2  ← vessel CHANGES to VESSEL_2
  Date_C | POD                | "Estimated Time of Arrival"   | VESSEL_2  ← VESSEL_2 arrives at POD
 
RULE: ETA = Date_C (VESSEL_2 arrival at POD). NEVER Date_A (VESSEL_1 at transshipment port).
RULE: arrival_vessel = VESSEL_2 (the vessel that actually arrives at the POD).
 
── MSC REAL EXAMPLE (Transshipment with vessel change) ──
Header: MEDU4710277 | Tekirdag (Asyaport), TR → Rotterdam, NL | POD ETA 12/07/2026 | 40HC
Events:
  24/06/2026 | Tekirdag (Asyaport), TR | Estimated Time of Departure | MSC FABIENNE NM626R   | N/A
  07/07/2026 | Antwerp, BE             | Estimated Time of Arrival   | MSC FABIENNE NM628A   | N/A
  12/07/2026 | Antwerp, BE             | Full Intended Transshipment  | MSC ANSHIKA VI NH628A | N/A
  12/07/2026 | Rotterdam, NL           | Estimated Time of Arrival   | MSC ANSHIKA VI NH628A | N/A
 
CORRECT extraction:
  pol = "Tekirdag"
  etd = "24-06-2026"   ← ETD from Tekirdag
  loaded_vessel = "MSC FABIENNE"
  loaded_voyage = "NM626R"
  pod = "Rotterdam"
  eta = "12-07-2026"   ← Arrival at Rotterdam of MSC ANSHIKA VI (NOT 07/07 at Antwerp)
  arrival_vessel = "MSC ANSHIKA VI"   ← the vessel that arrives at POD Rotterdam
  arrival_voyage = "NH628A"
  direct = false   ← MSC FABIENNE ≠ MSC ANSHIKA VI
  transshipments = [
    {"port": "Antwerp",
     "eta": "07-07-2026",    ← MSC FABIENNE arrives Antwerp 07/07
     "etd": "12-07-2026",    ← MSC ANSHIKA VI departs Antwerp 12/07
     "vessel_in": "MSC FABIENNE",   "voyage_in":  "NM628A",
     "vessel_out": "MSC ANSHIKA VI", "voyage_out": "NH628A"}
  ]
 
WRONG: eta="07-07-2026" (that is MSC FABIENNE arriving at Antwerp, not Rotterdam)
WRONG: arrival_vessel="MSC FABIENNE" (never reaches Rotterdam; MSC ANSHIKA VI does)
WRONG: direct=true (two different vessel names = transshipment)"""
 
 
# ══════════════════════════════════════════════════════════════════════
#  MAERSK
# ══════════════════════════════════════════════════════════════════════
 

CARRIER_PROMPT_MAERSK = """You are extracting tracking data from a Maersk container tracking screenshot.
 
── MAERSK PAGE LAYOUT ──
TOP BAR: Container number | Size/Type | "Last updated"
INFO ROW: Estimated arrival date | Latest event description
TIMELINE: Vertical dotted-line layout, each event block:
  LOCATION NAME (right-aligned, bold)        Event description (VESSEL / VOYAGE)
  TERMINAL NAME (smaller, below location)    DD Mon YYYY HH:MM
 
Vessel+voyage appear inline in event text:
  "Vessel departure (MAERSK PUELO / 624W)" → vessel="MAERSK PUELO", voyage="624W"
  "Load on HAI XIA FANG ZHOU / 403Q" → vessel="HAI XIA FANG ZHOU", voyage="403Q"
  "Vessel arrival (HAMBURG EXPRESS / 624W)" → vessel="HAMBURG EXPRESS", voyage="624W"
 
── MAERSK KEY EVENTS ──
  "Gate out Empty"    → container released from depot — NOT departure
  "Gate In"           → entered terminal — NOT departure
  "Gate out"          → left terminal for next leg — NOT ocean departure
  "Load on [VESSEL]"  → loaded onto vessel
  "Discharge ([VESSEL])" → discharged from vessel
  "Vessel departure ([VESSEL])" → ocean vessel departs (THIS is ETD/transshipment ETD)
  "Vessel arrival ([VESSEL])"   → ocean vessel arrives (THIS is ETA/transshipment ETA)

MAERSK DATE FORMAT: "DD Mon YYYY HH:MM"
  "06 Jun 2026 13:49" → "06-06-2026"
  "25 Jul 2026 07:00" → "25-07-2026" (Jul=07)
  "31 May 2026 21:09" → "31-05-2026" (May=05)
  "16 May 2026 13:47" → "16-05-2026" (May=05)
 
═══════════════════════════════════════════════════════════════
ETD AT POL — DATE PRECEDENCE (MOST COMMON EXTRACTION BUG)
═══════════════════════════════════════════════════════════════
 
At the POL, Maersk shows multiple events with DIFFERENT dates.
The FIRST event ("Gate in") has the EARLIEST date — DO NOT USE IT.
 
STRICT PRIORITY:
  1st choice: "Vessel departure (VESSEL / VOYAGE)" date  ← ALWAYS use this
  2nd choice: "Load on VESSEL / VOYAGE" date             ← ONLY if no Vessel departure
  NEVER:      "Gate in" date                              ← ALWAYS IGNORE
  NEVER:      "Gate out Empty" / "Gate out" date          ← ALWAYS IGNORE
 
REAL EXAMPLE — Manila POL:
  MANILA / LA INTL CONTAINER TMNL NORTH
    Gate in                                     → 16 May 2026 13:47  ← IGNORE THIS DATE
    Load on SEASPAN GUAYAQUIL / 619S            → 31 May 2026 10:44  ← fallback only
    Vessel departure (SEASPAN GUAYAQUIL / 619S) → 31 May 2026 21:09  ← THIS IS THE ETD
 
  CORRECT: etd = "31-05-2026" (from "Vessel departure")
  WRONG:   etd = "16-05-2026" (from "Gate in" — this is 15 days too early!)
 
  WHY THIS MATTERS: Gate in = the container entered the terminal yard.
  The vessel may not depart for DAYS or WEEKS after Gate in.
  16 May (Gate in) vs 31 May (Vessel departure) = 15 day gap.
  Using Gate in gives a completely wrong departure date.

═══════════════════════════════════════════════════════════════
CRITICAL RULE: POD = LAST OCEAN VESSEL PORT (NOT the last event)
═══════════════════════════════════════════════════════════════
 
Maersk timelines often show events AFTER the last ocean vessel arrival:
  "Gate out" at the same port → local delivery (NOT a new port)
  "Gate in" at a DIFFERENT city → ON-CARRIAGE inland delivery
 
YOU MUST STOP at the last "Vessel arrival" event to determine POD.
Any events after that with NO vessel name are post-discharge logistics.
 
HOW TO FIND POD:
  1. Scan events BOTTOM to TOP
  2. Find the LAST event that contains a real vessel name in parentheses
     (e.g., "Vessel arrival (HAMBURG EXPRESS / 624W)")
  3. The LOCATION of that event = POD
  4. Everything after that at a DIFFERENT city = on-carriage
 
═══════════════════════════════════════════════════════════════
ON-CARRIAGE DETECTION (CRITICAL FOR MAERSK)
═══════════════════════════════════════════════════════════════
 
After the last ocean vessel arrival (POD), Maersk may show:
  "Gate out" at POD city       → local port operation, NOT on-carriage
  "Gate in" at DIFFERENT city  → THIS IS ON-CARRIAGE
 
ON-CARRIAGE PATTERN:
  [POD] Vessel arrival (VESSEL)  ← last ocean event = POD
  [POD] Gate out                 ← leaving POD terminal (ignore)
  [NEW CITY] Gate in             ← arriving at inland destination = ON-CARRIAGE
 
RULES:
  - "Gate out" at POD = ignore (same city as POD)
  - "Gate in" at a DIFFERENT city after POD = on-carriage
  - Transport mode: if terminal name contains "BARGE" → "Barge"
    if no vessel name and inland → "Truck" or "Waterway"
  - The on-carriage city is NOT the POD. POD remains the last ocean vessel port.
 
═══════════════════════════════════════════════════════════════
 
── MAERSK REAL EXAMPLE 1 (Transshipment + On-Carriage) ──
Container: MSKU1234567 | 40' Dry High | ETA 25 Jul 2026
Events:
  NINGBO / NINGBO MEISHAN TERMINAL            → Gate in                   → 04 Jun 2026 15:54
  (same location)                              → Load on MAJESTIC MAERSK / 624W → 16 Jun 2026 06:29
  (same location)                              → Vessel departure (MAJESTIC MAERSK / 624W) → 17 Jun 2026 09:15
  TANJUNG PELEPAS / PELABUHAN TPT TERMINAL     → Vessel arrival (MAJESTIC MAERSK / 624W) → 22 Jun 2026 14:30
  (same location)                              → Vessel departure (HAMBURG EXPRESS / 624W) → 26 Jun 2026 23:00
  ROTTERDAM / APM 2 TERMINAL MAASVLAKTE II     → Vessel arrival (HAMBURG EXPRESS / 624W) → 25 Jul 2026 07:00
  (same location)                              → Gate out → 28 Jul 2026 03:00
  TILBURG / BTT BARGE TERMINAL TILBURG         → Gate in → 29 Jul 2026 03:00
 
STEP-BY-STEP EXTRACTION:
  1. FIND POL: First "Load on [VESSEL]" → Load on MAJESTIC MAERSK at NINGBO
     → pol = "Ningbo pt" (Chinese port), loaded_vessel = "MAJESTIC MAERSK", loaded_voyage = "624W"
  2. FIND ETD: "Vessel departure (MAJESTIC MAERSK)" at Ningbo = 17-06-2026
     → etd = "17-06-2026"
  3. FIND POD: Scan bottom-to-top for last event with vessel name in parentheses
     → "Vessel arrival (HAMBURG EXPRESS / 624W)" at ROTTERDAM
     → pod = "Rotterdam", arrival_vessel = "HAMBURG EXPRESS", arrival_voyage = "624W"
     → eta = "25-07-2026"
     CRITICAL: "Gate in" at TILBURG has NO vessel — it is NOT the POD!
  4. TRANSSHIPMENT: MAJESTIC MAERSK ≠ HAMBURG EXPRESS → vessel change at Tanjung Pelepas
     → transshipments = [{"port": "Tanjung Pelepas",
        "terminal": "PELABUHAN TANJUNG PELEPAS TERMINAL",
        "eta": "22-06-2026", "etd": "26-06-2026",
        "vessel_in": "MAJESTIC MAERSK", "voyage_in": "624W",
        "vessel_out": "HAMBURG EXPRESS", "voyage_out": "624W"}]
  5. ON-CARRIAGE: After Rotterdam vessel arrival, "Gate in" at TILBURG
     → Tilburg ≠ Rotterdam → THIS IS ON-CARRIAGE
     → carrier_on_carriage = [{"arrival_place": "Tilburg",
        "arrival_date": "29-07-2026", "transport_mode": "Barge"}]
  6. PRE-CARRIAGE: "Gate in" at Ningbo = same city as POL → pre_carriage = []
  7. direct = false (two different vessels)
  8. status = "In Transit"
 
CORRECT extraction:
  pol = "Ningbo pt"
  pol_terminal = "NINGBO MEISHAN TERMINAL"
  etd = "17-06-2026"
  loaded_vessel = "MAJESTIC MAERSK"
  loaded_voyage = "624W"
  pod = "Rotterdam"           ← NOT Tilburg!
  pod_terminal = "APM 2 TERMINAL MAASVLAKTE II"
  eta = "25-07-2026"
  arrival_vessel = "HAMBURG EXPRESS"
  arrival_voyage = "624W"
  direct = false
  transshipments = [{port: "Tanjung Pelepas", ...}]
  pre_carriage = []
  carrier_on_carriage = [{"arrival_place": "Tilburg", "arrival_date": "29-07-2026", "transport_mode": "Barge"}]
 
WRONG: pod="Tilburg" (Tilburg is inland — no vessel arrives there)
WRONG: carrier_on_carriage=[] (Tilburg ≠ Rotterdam, cargo moves there after POD)
WRONG: eta="29-07-2026" at Tilburg (ETA is vessel arrival at POD = 25-07-2026)
At transshipment ports, apply the SAME date precedence as POL:
  Transshipment ETA = "Vessel arrival (VESSEL_A)" date
  Transshipment ETD = "Vessel departure (VESSEL_B)" date
  NEVER: "Gate out" / "Gate in" / "Discharge" dates for ETA or ETD
 
INTER-TERMINAL TRANSFER (SAME CITY, DIFFERENT TERMINALS):
  Some transshipment ports have multiple terminals. The container
  arrives at one terminal and departs from another. Maersk shows
  this as TWO location blocks with the SAME city name but different
  terminal names, connected by "Gate out" → "Gate in".
 
  This is ONE transshipment, not two. The city is the same.
 
REAL EXAMPLE — Shanghai inter-terminal transfer:
 
  SHANGHAI / SHANGHAI EAST CONTAINER TERMINAL
    Vessel arrival (AS SIMONE / 619N)           → 29 May 2026  ← TS ETA
    Discharge (AS SIMONE / 619N)                → 29 May 2026
    Gate out                                    → 01 Jun 2026  ← IGNORE (truck to other terminal)
 
  SHANGHAI / YANGSHAN SGH GUANDONG TERMINAL
    Gate in                                     → 03 Jun 2026  ← IGNORE (arrived at new terminal)
    Load on ROTTERDAM EXPRESS / 623W            → 05 Jun 2026
    Vessel departure (ROTTERDAM EXPRESS / 623W) → 06 Jun 2026  ← TS ETD
 
CORRECT transshipment extraction:
  port = "Shanghai pt"  ← Chinese port, add "pt"
  terminal = "YANGSHAN SGH GUANDONG TERMINAL"  ← departure terminal
  eta = "29-05-2026"  ← Vessel arrival (AS SIMONE) date
  etd = "06-06-2026"  ← Vessel departure (ROTTERDAM EXPRESS) date
  vessel_in = "AS SIMONE"
  voyage_in = "619N"
  vessel_out = "ROTTERDAM EXPRESS"
  voyage_out = "623W"
 
  This is ONE transshipment (Shanghai = Shanghai, same city).
 
WRONG: etd = "01-06-2026" (Gate out is inter-terminal truck move, NOT vessel departure)
WRONG: etd = "03-06-2026" (Gate in at new terminal, NOT vessel departure)
WRONG: etd = "05-06-2026" (Load on date — Vessel departure exists, use THAT)
WRONG: Two transshipments for Shanghai (same city = one transshipment)
 
KEY RULE: "Gate out" and "Gate in" between two terminal blocks at the
SAME CITY are inter-terminal transfers. They are NEVER used for:
  - Transshipment ETA (use Vessel arrival instead)
  - Transshipment ETD (use Vessel departure instead)
  - On-carriage (same city = not on-carriage)
 
── MAERSK REAL EXAMPLE 2 (Multi-Transshipment with Feeder) ──
Container: CAAU5763410 | 40' Dry High | ETA 25 Jul 2026
Events:
  Fuzhou / Fuzhou Singamas Jiangyin Depot     → Gate out Empty           → 06 Jun 2026 13:49
  FUZHOU / FUZHOU-JIANGYIN INT CONTAINER TERM → Gate In                  → 07 Jun 2026 11:22
  (same location)                              → Load on HAI XIA FANG ZHOU / 403Q → 11 Jun 2026 13:28
  Xiamen / Xiamen Ocean Gate CNTR TML Co.,Ltd → Discharge (HAI XIA FANG ZHOU / 403Q) → 12 Jun 2026 13:31
  (same location)                              → Gate out                → 13 Jun 2026 17:25
  XIAMEN / XIAMEN SONGYU CONTAINER TERMINAL   → Gate In                  → 13 Jun 2026 22:19
  (same location)                              → Load on X-PRESS PISCES / 625S → 16 Jun 2026 04:27
  (same location)                              → Vessel departure (X-PRESS PISCES / 625S) → 17 Jun 2026 10:54
  TANJUNG PELEPAS / PELABUHAN TPT             → Vessel arrival (X-PRESS PISCES / 625S) → 22 Jun 2026 13:30
  (same location)                              → Vessel departure (HAMBURG EXPRESS / 624W) → 26 Jun 2026 20:00
  ROTTERDAM / APM 2 TERMINAL MAASVLAKTE II   → Vessel arrival (HAMBURG EXPRESS / 624W) → 25 Jul 2026 07:00
 
CORRECT extraction:
  pol = "Fuzhou pt"  ← first load on real vessel (HAI XIA FANG ZHOU) is at Fuzhou. Chinese port → "pt"
  pol_terminal = "FUZHOU-JIANGYIN INT CONTAINER TERM"
  etd = "11-06-2026"  ← Load on HAI XIA FANG ZHOU (no explicit vessel departure at Fuzhou)
  loaded_vessel = "HAI XIA FANG ZHOU"
  loaded_voyage = "403Q"
  pod = "Rotterdam"
  pod_terminal = "APM 2 TERMINAL MAASVLAKTE II"
  eta = "25-07-2026"  ← Vessel arrival (HAMBURG EXPRESS) at Rotterdam
  arrival_vessel = "HAMBURG EXPRESS"
  arrival_voyage = "624W"
  direct = false  ← HAI XIA FANG ZHOU ≠ HAMBURG EXPRESS
  transshipments = [
    {"port": "Xiamen pt", "terminal": "XIAMEN SONGYU CONTAINER TERMINAL",
     "eta": "12-06-2026", "etd": "17-06-2026",
     "vessel_in": "HAI XIA FANG ZHOU", "voyage_in": "403Q",
     "vessel_out": "X-PRESS PISCES", "voyage_out": "625S"},
    {"port": "Tanjung Pelepas", "terminal": "PELABUHAN TANJUNG PELEPAS TERMINAL",
     "eta": "22-06-2026", "etd": "26-06-2026",
     "vessel_in": "X-PRESS PISCES", "voyage_in": "625S",
     "vessel_out": "HAMBURG EXPRESS", "voyage_out": "624W"}
  ]
  pre_carriage = []  ← "Gate out Empty" at Fuzhou = same city as POL
  carrier_on_carriage = []  ← no events after Rotterdam vessel arrival at different city
  status = "In Transit"
  3 vessels (HAI XIA FANG ZHOU → X-PRESS PISCES → HAMBURG EXPRESS) = 2 transshipments ✓
 
WRONG: etd="06-06-2026" or "07-06-2026" (Gate out Empty / Gate In are yard events)
WRONG: pol="Xiamen" (HAI XIA FANG ZHOU loaded at Fuzhou first)"""
 
 
 
# ══════════════════════════════════════════════════════════════════════
#  ONE (Ocean Network Express)
# ══════════════════════════════════════════════════════════════════════
 
CARRIER_PROMPT_ONE = """You are extracting tracking data from a ONE (Ocean Network Express) tracking screenshot.
 
── ONE PAGE LAYOUT ──
TOP RESULT ROW: Booking Ref | Container No. | Latest Place | Latest Event Status/Time | POD/Vessel Arrival
SAILING INFORMATION TABLE (key summary — extract from here FIRST):
  Vessel | Port of Loading | Departure Date | Port of Discharging | Arrival Time
 
Then below, a vertical EVENT TIMELINE with each block:
  LOCATION, COUNTRY          Event description               YYYY-MM-DD HH:MM
  TERMINAL NAME              (vessel name appears as a link)
 
EVENT TIMELINE shows Actual (A) and Estimate (E) schedule badges.
 
── ONE KEY EVENTS ──
  "Empty Container Release to Shipper" → released — NOT departure
  "Gate In to Outbound Terminal"       → terminal entry — NOT departure
  "Loaded on Vessel at Port of Loading" → loaded (vessel name shown as clickable link below)
  "Vessel Departure from Port of Loading" → ETD
  "Vessel Arrival at Port of Discharge"  → ETA at POD
  "Unloaded from Vessel at Port of Discharging" → discharged
  "Gate Out from Inbound Terminal for Delivery to Consignee" → delivery
  "Empty Container Returned from Customer" → returned empty
  "Loaded on Vessel at Transshipment Port" → transshipment loading
  "Unloaded from Vessel at Transshipment Port" → transshipment discharge
 
ONE VESSEL FORMAT: The Sailing Information table shows "ONE OLYMPUS 081W (OOLT)"
  → vessel = "ONE OLYMPUS", voyage = "081W"
  The "(OOLT)" is the vessel operator code — ignore it.
In the timeline, the vessel appears as a clickable link: "ONE OLYMPUS 081W"
 
ONE DATE FORMAT: "YYYY-MM-DD HH:MM" → convert to DD-MM-YYYY
  "2026-06-22 18:00" → "22-06-2026"
  "2026-07-30 21:00" → "30-07-2026"
 
── ONE REAL EXAMPLE (Direct Sailing) ──
Sailing Information:
  ONE OLYMPUS 081W (OOLT) | LAEM CHABANG, THAILAND | 2026-06-22 18:00 | ROTTERDAM, NETHERLANDS | 2026-07-30 21:00
 
Event Timeline:
  LAEM CHABANG, THAILAND / MATCHBOX RE-USE YARD
    Empty Container Release to Shipper                     2026-06-18 13:11 (A)
 
  HUTCHISON LAEMCHABANG TML C1C2 (2836)
    Gate In to Outbound Terminal                           2026-06-20 12:11 (E)
    Loaded on Vessel at Port of Loading / ONE OLYMPUS 081W 2026-06-22 16:19 (E)
    Vessel Departure from Port of Loading                  2026-06-22 18:00 (E)
 
  ROTTERDAM, NETHERLANDS / RWG (ROTTERDAM WORLD GATEWAY)
    Vessel Arrival at Port of Discharge                    2026-07-30 21:00 (E)
    Unloaded from Vessel at Port of Discharging            2026-07-30 21:45 (E)
    Gate Out from Inbound Terminal for Delivery             2026-07-31 00:00 (E)
 
  ROTTERDAM, NETHERLANDS
    Empty Container Returned from Customer                  2026-07-31 06:00 (E)
 
CORRECT extraction:
  tracking_number = "NYKU0777520"
  container_type = "40' DRY HC"
  pol = "Laem Chabang"
  pol_terminal = "HUTCHISON LAEMCHABANG TML C1C2 (2836)"
  etd = "22-06-2026"  ← "Vessel Departure from Port of Loading"
  loaded_vessel = "ONE OLYMPUS"
  loaded_voyage = "081W"
  pod = "Rotterdam"
  pod_terminal = "RWG (ROTTERDAM WORLD GATEWAY)"
  eta = "30-07-2026"  ← "Vessel Arrival at Port of Discharge"
  arrival_vessel = "ONE OLYMPUS"
  arrival_voyage = "081W"
  direct = true  ← same vessel
  transshipments = []
  pre_carriage = []  ← MATCHBOX RE-USE YARD is in Laem Chabang = same as POL
  carrier_on_carriage = []  ← Gate Out + Empty Return at Rotterdam = same as POD
  status = "Delivered"  ← Empty Container Returned = delivered
 
WRONG: etd="18-06-2026" (Empty Container Release) or "20-06-2026" (Gate In)
WRONG: Two separate entries for Rotterdam events as on-carriage (same city as POD)
 
═══════════════════════════════════════════════════════════════
ETD — USE SAILING INFORMATION TABLE (MOST COMMON BUG)
═══════════════════════════════════════════════════════════════

The Sailing Information table at the TOP of the page shows the CORRECT ETD.
The event timeline below shows ALL events including yard operations.
Gemini often grabs the FIRST date from the timeline — DO NOT DO THIS.

STRICT RULE: ETD = Departure Date from the Sailing Information table.
  If not available there, use "Vessel Departure from Port of Loading" from the timeline.
  NEVER use "Empty Container Release" or "Gate In" dates as ETD.

REAL EXAMPLE — Davao POL:
  Sailing Information table:
    KOTA HAKIM 2396W | DAVAO | 2026-06-14 06:50 (A) | SINGAPORE | 2026-06-22  ← ETD HERE

  Event Timeline:
    Empty Container Release to Shipper           → 2026-06-06  ← IGNORE (8 days early!)
    Gate In to Outbound Terminal                  → 2026-06-09  ← IGNORE (5 days early!)
    Loaded on Vessel at Port of Loading           → 2026-06-13  ← fallback only
    Vessel Departure from Port of Loading         → 2026-06-14  ← confirms Sailing table

  CORRECT: etd = "14-06-2026" (from Sailing Information table or Vessel Departure)
  WRONG:   etd = "06-06-2026" (Empty Container Release — NOT a departure!)
  WRONG:   etd = "09-06-2026" (Gate In to Outbound Terminal — NOT a departure!)
  WRONG:   etd = "13-06-2026" (Loaded date — Vessel Departure exists, use THAT)

STRATEGY: Extract vessel, POL, ETD, POD, ETA from the Sailing Information table FIRST.
The Sailing Information table is the AUTHORITATIVE source for ETD and ETA.
Then verify and enrich with terminal names and event details from the timeline below.
Only override the Sailing table date if the timeline shows a LATER actual Vessel Departure."""
 
 
# ══════════════════════════════════════════════════════════════════════
#  HAPAG-LLOYD
# ══════════════════════════════════════════════════════════════════════
 
CARRIER_PROMPT_HAPAG = """You are extracting tracking data from a Hapag-Lloyd tracking screenshot.
 
── HAPAG-LLOYD PAGE LAYOUT ──
PAGE TITLE: "Tracing by Container"
CONTAINER INFO BAR: Container No. | Type | Description | Dimension
LAST MOVEMENT: text description (e.g. "The vessel departed from NHAVA SHEVA on 2026-06-09")
EVENT TABLE columns: Status | Place of Activity | Date | Time | Transport | Voyage No.
 
The "Transport" column shows EITHER:
  • "Truck" — inland transport (NOT a vessel, NOT an ocean event)
  • "Rail"  — inland transport (NOT a vessel, NOT an ocean event)
  • "CAT LAI EXPRESS" — real vessel name (ocean event)
  • "TAYMA EXPRESS"   — real vessel name (ocean event)
 
The "Voyage No." column is SEPARATE (e.g. "2622S", "622W").
So vessel and voyage are already split into two columns.
 
Bold rows = actual data. Non-bold/grey rows = planned/estimated.
 
═══════════════════════════════════════════════════════════════
CRITICAL RULE #1: HOW TO FIND POL (Port of Loading)
═══════════════════════════════════════════════════════════════
 
POL is NOT the first place in the event list.
POL is NOT where "Gate out empty" happens.
POL is NOT where Truck or Rail events happen.
 
POL = the place where the FIRST "Loaded" event with a REAL VESSEL
      (not Truck, not Rail) occurs.
 
MANDATORY METHOD — scan the Transport column top-to-bottom:
  Row 1: Transport = "Truck"         → SKIP (inland, not a vessel)
  Row 2: Transport = "Truck"         → SKIP
  Row 3: Transport = "Rail"          → SKIP (inland, not a vessel)
  Row 4: Transport = "Rail"          → SKIP
  Row 5: Transport = "TAYMA EXPRESS" → STOP! This is the FIRST real vessel.
         Place of Activity on this row = POL.
 
Everything BEFORE this row at a DIFFERENT city = PRE-CARRIAGE.
Everything BEFORE this row at the SAME city = local yard operations (ignore).
 
═══════════════════════════════════════════════════════════════
CRITICAL RULE #2: PRE-CARRIAGE DETECTION
═══════════════════════════════════════════════════════════════
 
Pre-carriage = inland movement from a DIFFERENT city to the POL city,
using Truck, Rail, or Barge (NOT a vessel).
 
STEP-BY-STEP:
  1. Find POL using Rule #1 above (first vessel load location)
  2. Look at ALL events BEFORE the first vessel load
  3. If any of those events are at a DIFFERENT city → that is pre-carriage
  4. If all events before vessel load are at the SAME city → no pre-carriage
 
For the pre-carriage departure_date: use the "Departure from" event date
at the pre-carriage origin. If no explicit departure, use the last event
date at that origin city.
 
═══════════════════════════════════════════════════════════════
 
── HAPAG-LLOYD KEY EVENTS ──
  "Gate out empty"    → Truck → container released — NOT departure
  "Arrival in"        → Truck/Rail → arrived at location — NOT vessel departure
  "Departure from"    → Rail/Truck → departed inland (pre-carriage departure)
  "Loaded"            → [VESSEL] → loaded onto ocean vessel
  "Vessel departed"   → [VESSEL] → vessel departs (THIS is ETD)
  "Vessel arrived"    → [VESSEL] → vessel arrives
  "Discharged"        → [VESSEL] → unloaded from vessel
 
HAPAG DATE FORMAT: "YYYY-MM-DD HH:MM" → convert to DD-MM-YYYY
  "2026-05-23 17:26" → "23-05-2026"
  "2026-07-10 01:00" → "10-07-2026"
 
── HAPAG-LLOYD REAL EXAMPLE 1 (Pre-Carriage + Direct Sailing) ──
Container: TCNU1234567 | 22GP | GENERAL PURPOSE CONT. | 20' X 8' X 8'6"
Last Movement: The vessel departed from NHAVA SHEVA on 2026-06-09
 
Events:
  Gate out empty  | HYDERABAD   | 2026-05-23 | 17:26 | Truck          |
  Arrival in      | HYDERABAD   | 2026-05-26 | 18:10 | Truck          |
  Departure from  | HYDERABAD   | 2026-05-30 | 22:15 | Rail           |
  Arrival in      | NHAVA SHEVA | 2026-06-01 | 12:05 | Rail           |
  Loaded          | NHAVA SHEVA | 2026-06-08 | 12:59 | TAYMA EXPRESS  | 622W
  Vessel departed | NHAVA SHEVA | 2026-06-09 | 13:25 | TAYMA EXPRESS  | 622W
  Vessel arrival  | ROTTERDAM   | 2026-07-10 | 01:00 | TAYMA EXPRESS  | 622W
 
STEP-BY-STEP EXTRACTION:
  1. SCAN TRANSPORT COLUMN for first real vessel:
     Row 1: Truck → skip
     Row 2: Truck → skip
     Row 3: Rail → skip
     Row 4: Rail → skip
     Row 5: TAYMA EXPRESS → FOUND! Place = NHAVA SHEVA
     → POL = "Nhava Sheva" (NOT Hyderabad!)
 
  2. PRE-CARRIAGE CHECK: Events before row 5 are at HYDERABAD.
     Hyderabad ≠ Nhava Sheva → DIFFERENT city → pre-carriage exists
     → pre_carriage = [{"receipt_place": "Hyderabad",
        "departure_date": "30-05-2026",
        "departure_terminal": null,
        "transport_mode": "Rail"}]
 
  3. ETD: "Vessel departed" at NHAVA SHEVA = 09-06-2026
     (NOT "Loaded" 08-06 — "Vessel departed" takes priority)
     (NOT "Departure from" 30-05 at Hyderabad — that is Rail inland, not ocean)
     → etd = "09-06-2026"
 
  4. POD: Last event with real vessel = "Vessel arrival" TAYMA EXPRESS at ROTTERDAM
     → pod = "Rotterdam", eta = "10-07-2026"
 
  5. DIRECT: loaded_vessel = "TAYMA EXPRESS", arrival_vessel = "TAYMA EXPRESS"
     → Same vessel → direct = true, transshipments = []
 
CORRECT extraction:
  pol = "Nhava Sheva"         ← where TAYMA EXPRESS loads (NOT Hyderabad!)
  pol_terminal = null
  etd = "09-06-2026"          ← "Vessel departed" (NOT "Loaded" 08-06, NOT Rail departure 30-05)
  loaded_vessel = "TAYMA EXPRESS"
  loaded_voyage = "622W"
  pod = "Rotterdam"
  pod_terminal = null
  eta = "10-07-2026"
  arrival_vessel = "TAYMA EXPRESS"
  arrival_voyage = "622W"
  direct = true
  transshipments = []
  pre_carriage = [{"receipt_place": "Hyderabad", "departure_date": "30-05-2026",
                   "departure_terminal": null, "transport_mode": "Rail"}]
  carrier_on_carriage = []
  status = "In Transit"
 
WRONG: pol="Hyderabad" (NO vessel loads at Hyderabad — only Truck/Rail there!)
WRONG: etd="23-05-2026" or "30-05-2026" (Truck/Rail events, not ocean vessel)
WRONG: pre_carriage=[] (Hyderabad ≠ Nhava Sheva, cargo moved by Rail)
WRONG: etd="08-06-2026" (Loaded date — "Vessel departed" exists, use THAT)
 
── HAPAG-LLOYD REAL EXAMPLE 2 (Transshipment, No Pre-Carriage) ──
Container: HLXU 1131080 | 22GP | GENERAL PURPOSE CONT. | 20' X 8' X 8'6"
Last Movement: The vessel departed from TANJUNG PELEPAS on 2026-06-12
 
Events:
  Gate out empty  | HO CHI MINH CITY  | 2026-05-29 | 03:57 | Truck       |
  Arrival in      | HO CHI MINH CITY  | 2026-05-29 | 22:24 | Truck       |
  Loaded          | HO CHI MINH CITY  | 2026-05-31 | 23:08 | CAT LAI EXPRESS | 2622S
  Vessel departed | HO CHI MINH CITY  | 2026-06-01 | 07:30 | CAT LAI EXPRESS | 2622S
  Vessel arrived  | TANJUNG PELEPAS   | 2026-06-03 | 07:31 | CAT LAI EXPRESS | 2622S
  Discharged      | TANJUNG PELEPAS   | 2026-06-03 | 14:17 | CAT LAI EXPRESS | 2622S
  Loaded          | TANJUNG PELEPAS   | 2026-06-11 | 08:22 | GDANSK EXPRESS  | 622W
  Vessel departed | TANJUNG PELEPAS   | 2026-06-12 | 19:13 | GDANSK EXPRESS  | 622W
  Vessel arrival  | ROTTERDAM         | 2026-07-11 | 07:00 | GDANSK EXPRESS  | 622W
 
STEP-BY-STEP:
  1. SCAN TRANSPORT for first vessel → "CAT LAI EXPRESS" at HO CHI MINH CITY
     → POL = "Ho Chi Minh City"
  2. PRE-CARRIAGE: Events before first vessel are at HO CHI MINH CITY
     → Same city as POL → pre_carriage = []
  3. ETD: "Vessel departed" at HCM = "01-06-2026"
  4. POD: Last vessel event = GDANSK EXPRESS at ROTTERDAM
  5. DIRECT: CAT LAI EXPRESS ≠ GDANSK EXPRESS → false, transshipment at Tanjung Pelepas
 
CORRECT extraction:
  pol = "Ho Chi Minh City"
  etd = "01-06-2026"  ← "Vessel departed" (NOT "Loaded" 31-05, NOT "Gate out" 29-05)
  loaded_vessel = "CAT LAI EXPRESS"
  loaded_voyage = "2622S"
  pod = "Rotterdam"
  eta = "11-07-2026"
  arrival_vessel = "GDANSK EXPRESS"
  arrival_voyage = "622W"
  direct = false
  transshipments = [
    {"port": "Tanjung Pelepas", "terminal": null,
     "eta": "03-06-2026", "etd": "12-06-2026",
     "vessel_in": "CAT LAI EXPRESS", "voyage_in": "2622S",
     "vessel_out": "GDANSK EXPRESS", "voyage_out": "622W"}
  ]
  pre_carriage = []  ← Gate out at HCM = same city as POL
  status = "In Transit"
 
WRONG: etd="29-05-2026" (Gate out empty / Truck)
WRONG: etd="31-05-2026" (Loaded — "Vessel departed" exists, use that)
 
── HAPAG-LLOYD REAL EXAMPLE 3 (Pre-Carriage via Rail + Direct) ──
Container: FANU 5028645 | 45GP | HIGH CUBE CONT. | 40' X 8' X 9'6"
Last Movement: The vessel departed from MUNDRA on 2026-06-16
 
Events:
  Gate out empty   | DADRI     | 2026-06-03 | 08:04 | Truck              |
  Arrival in       | DADRI     | 2026-06-06 | 23:00 | Truck              |
  Departure from   | DADRI     | 2026-06-09 | 23:50 | Rail               |
  Arrival in       | MUNDRA    | 2026-06-12 | 08:15 | Rail               |
  Loaded           | MUNDRA    | 2026-06-15 | 08:20 | VANCOUVER EXPRESS  | 625W
  Vessel departed  | MUNDRA    | 2026-06-16 | 12:39 | VANCOUVER EXPRESS  | 625W
  Vessel arrival   | ROTTERDAM | 2026-07-23 | 00:01 | VANCOUVER EXPRESS  | 625W
 
STEP-BY-STEP:
  1. Scan Transport for first vessel → "VANCOUVER EXPRESS" at MUNDRA
     → POL = "Mundra" (NOT Dadri)
  2. Events before vessel: DADRI (Truck, Rail) → Dadri ≠ Mundra → pre-carriage
  3. ETD: "Vessel departed" at Mundra = "16-06-2026"
 
CORRECT extraction:
  pol = "Mundra"
  etd = "16-06-2026"
  loaded_vessel = "VANCOUVER EXPRESS"
  loaded_voyage = "625W"
  pod = "Rotterdam"
  eta = "23-07-2026"
  arrival_vessel = "VANCOUVER EXPRESS"
  direct = true
  pre_carriage = [{"receipt_place": "Dadri", "departure_date": "09-06-2026",
                   "departure_terminal": null, "transport_mode": "Rail"}]
 
WRONG: pol="Dadri" (no vessel loads at Dadri)
WRONG: pre_carriage=[] (Dadri ≠ Mundra)
WRONG: etd="03-06-2026" (Truck at Dadri, not ocean vessel)
"""
# ══════════════════════════════════════════════════════════════════════
#  ZIM
# ══════════════════════════════════════════════════════════════════════
 
CARRIER_PROMPT_ZIM = """You are extracting tracking data from a ZIM tracking screenshot.
 
── ZIM PAGE LAYOUT ──
HEADER ROW: Container | Date | Last Activity | Location | Vessel / Voyage
  Shows: container number, latest event date, last activity description,
  current location, and vessel/voyage.
 
EVENT CARDS below, each card:
  Date              Activity                    Location           Vessel / Voyage
  DD-Mon-YYYY       Full event description      CITY, COUNTRY      VESSEL/VOYAGE
  HH:MM AM/PM
 
CRITICAL: ZIM shows events in REVERSE chronological order (newest FIRST, oldest LAST).
Read from BOTTOM to TOP to get chronological order.
 
ZIM VESSEL FORMAT: "ZIM AMERICA/41/E"
  → vessel = "ZIM AMERICA", voyage = "41E"
  ZIM uses slashes in voyage codes. Strip the middle slash: "41/E" → "41E"
 
ZIM DATE FORMAT: "DD-Mon-YYYY" → convert to DD-MM-YYYY
  "02-Jun-2026" → "02-06-2026"
  "28-May-2026" → "28-05-2026"
  "17-Jun-2026" → "17-06-2026"
 
── ZIM KEY EVENTS ──
  "Empty container dispatched from inland point to Customer" → released — NOT departure
  "Export gate-in from Customer to Port of Loading"          → gate in — NOT departure
  "Container was loaded at Port of Loading"                  → loaded on vessel
  "Vessel departure from Port of Loading to Port of Discharge" → ETD
  "Vessel arrival to Port of Discharge"                      → ETA
  "Carrier Release"                                          → container released at POD (= Delivered)
 
── ZIM REAL EXAMPLE (Direct Sailing) ──
Header: ZMOU8860468 | 17-Jun-2026 | Carrier Release | ROTTERDAM, NETHERLANDS | N/A
 
Event cards (shown newest-first on screen, listed here chronologically):
  26-May-2026 08:45 AM | Empty container dispatched from inland point to Customer | ASHDOD, ISRAEL | ZIM AMERICA/41/E
  28-May-2026 09:16 AM | Export gate-in from Customer to Port of Loading           | ASHDOD, ISRAEL | ZIM AMERICA/41/E
  02-Jun-2026 11:41 AM | Container was loaded at Port of Loading to POD            | ASHDOD, ISRAEL | ZIM AMERICA/41/E
  02-Jun-2026 19:57 PM | Vessel departure from Port of Loading to POD              | ASHDOD, ISRAEL | ZIM AMERICA/41/E
 
  (Header shows Carrier Release at Rotterdam on 17-Jun-2026 — arrival event)
 
CORRECT extraction:
  tracking_number = "ZMOU8860468"
  pol = "Ashdod"
  pol_terminal = null
  etd = "02-06-2026"  ← "Vessel departure from Port of Loading" (NOT loaded 02-Jun, NOT gate-in 28-May)
  loaded_vessel = "ZIM AMERICA"
  loaded_voyage = "41E"  ← from "ZIM AMERICA/41/E", strip slashes
  pod = "Rotterdam"  ← from header "Carrier Release" location
  pod_terminal = null
  eta = "17-06-2026"  ← Carrier Release date at Rotterdam (no explicit vessel arrival shown)
  arrival_vessel = "ZIM AMERICA"
  arrival_voyage = "41E"
  direct = true  ← same vessel
  transshipments = []
  pre_carriage = []  ← empty dispatched at Ashdod = same city as POL
  status = "Delivered"  ← "Carrier Release" = delivered
 
WRONG: Reading events top-to-bottom as chronological (they are REVERSE on ZIM)
WRONG: etd="28-05-2026" (Export gate-in is a yard event)
WRONG: etd="02-06-2026 11:41" using the loaded time instead of departure time (both same day, use departure)"""
 
 
 
# ══════════════════════════════════════════════════════════════════════
#  GENERIC PROMPTS (carriers without real screenshot examples)
# ══════════════════════════════════════════════════════════════════════
 
CARRIER_PROMPT_EVERGREEN = """You are extracting tracking data from an Evergreen container tracking screenshot (via ShipmentLink).

═══════════════════════════════════════════════════════════════
EVERGREEN PAGE LAYOUT — TWO POSSIBLE VIEWS
═══════════════════════════════════════════════════════════════

Evergreen tracking uses ShipmentLink (ct.shipmentlink.com).
Depending on whether the user searched by BL or Container, you'll see
one of two page layouts. BOTH may appear in the same screenshot.

────────────────────────────────────────────────────────
VIEW A: BL (Bill of Lading) TRACKING PAGE
────────────────────────────────────────────────────────

SECTION 1 — HEADER BAR:
  "Estimated Date of Arrival at Destination: AUG-05-2026"
  This is the ETA at the FINAL destination (may be Place of Delivery, not POD).

SECTION 2 — "Basic Information: Original B/L" TABLE:
  Place of Receipt      | MANILA (NORTH PORT) (PH)
  Port of Loading       | MANILA (NORTH PORT) (PH)
  Port of Discharge     | ROTTERDAM (NL)
  Place of Delivery     | ROTTERDAM (NL)
  OCP Final Destination | (may be blank)
  Service Mode          | PORT/PORT or CY/CY or DOOR/PORT etc.
  Container Count       | 1
  Gross Weight          | 25,809.000 KGS
  Measurement           | 45.0000 CBM
  Manifest Quantity     | 1,016 BAGS
  Estimated On Board Date | JUL-02-2026
  Price Calculation Date  | JUN-20-2026

  KEY FIELDS TO EXTRACT:
    pol = Port of Loading city (strip terminal name and country code)
    pod = Port of Discharge city (strip country code)
    etd = Estimated On Board Date (this is the loading/departure date)
    Place of Receipt = potential pre-carriage origin (compare with POL)
    Place of Delivery = potential on-carriage destination (compare with POD)

SECTION 3 — "Container(s) information on B/L and Current Status" TABLE:
  Container No. | Size/Type | Seal No. | Service Type | Quantity | Method | VGM | Current Status | Date
  EGSU5033847   | 40'(RH)   | EMCSCP2014| FCL/FCL      | 1,016   |        |30210| [STATUS TEXT]  | JUL-04-2026

  The "Current Status" column is CRITICAL. It contains:
    - The CURRENT vessel name and voyage
    - Transshipment information (if applicable)
    - Current location and state

  STATUS TEXT PATTERNS (extract vessel, transshipment, status from these):
    "Discharged from EVER VERT 2080-019N and waiting for transshipping at KAOHSIUNG (TW)"
      → loaded_vessel = "EVER VERT 2080", loaded_voyage = "019N"
      → transshipment port = "Kaohsiung"
      → status = "In Transit" (waiting for next vessel)

    "Loaded on EVER GLORY 2080-020N at KAOHSIUNG (TW)"
      → vessel currently loaded on = EVER GLORY 2080, voyage = 020N
      → status = "Loaded" or "In Transit"

    "Vessel EVER ART 1407-015W departed from KAOHSIUNG (TW)"
      → vessel = EVER ART 1407, voyage = 015W
      → status = "In Transit"

    "Discharged from EVER ART 1407-015W at ROTTERDAM (NL)"
      → arrival_vessel = EVER ART 1407, arrival_voyage = 015W
      → status = "Discharged"

    "Gate out at ROTTERDAM (NL)"
      → status = "Delivered"

    "On board EVER VERT 2080-019N at MANILA (PH)"
      → loaded_vessel = EVER VERT 2080, loaded_voyage = 019N
      → status = "Loaded"

  CONTAINER SIZE/TYPE MAPPING:
    "40'(RH)"  → "40RH" (40' Reefer High Cube)
    "40'(HC)"  → "40HC" (40' High Cube)
    "40'(GP)"  → "40GP" (40' General Purpose)
    "20'(GP)"  → "20GP" (20' General Purpose)
    "20'(RF)"  → "20RF" (20' Reefer)
    "40'(RF)"  → "40RF" (40' Reefer)
    "45'(HC)"  → "45HC" (45' High Cube)

SECTION 4 — "Plan Moves" TABLE:
  Estimated Arrival Date | Location        | Estimated Arrival Vessel/Voyage
  AUG-05-2026            | ROTTERDAM (NL)  | EVER ART 1407-015W

  THIS IS THE MOST IMPORTANT SECTION FOR:
    - arrival_vessel and arrival_voyage (the vessel arriving at POD)
    - eta (Estimated Arrival Date at POD)
    - Confirming POD location

  If there are MULTIPLE rows in Plan Moves, each row is a future port call:
    JUL-15-2026 | SINGAPORE (SG) | EVER ART 1407-015W
    AUG-05-2026 | ROTTERDAM (NL) | EVER ART 1407-015W
    → The LAST row's location = final POD, its date = ETA
    → Intermediate rows may be transshipment ports or port calls

SECTION 5 — "Container Moves" (expandable, may or may not be visible):
  If expanded, shows a detailed event timeline similar to other carriers:
    Date          | Location              | Status              | Vessel/Voyage    | Mode
    JUN-28-2026   | MANILA (PH)           | Gate in             |                  | Truck
    JUL-02-2026   | MANILA (PH)           | Loaded on board     | EVER VERT 2080-019N | Vessel
    JUL-04-2026   | KAOHSIUNG (TW)        | Discharged          | EVER VERT 2080-019N | Vessel
    JUL-08-2026   | KAOHSIUNG (TW)        | Loaded on board     | EVER ART 1407-015W  | Vessel
    AUG-05-2026   | ROTTERDAM (NL)        | Arrival             | EVER ART 1407-015W  | Vessel

  If Container Moves is visible, use it for all_events and to confirm vessel details.
  If NOT visible, extract from Sections 2-4 above.

────────────────────────────────────────────────────────
VIEW B: CONTAINER TRACKING PAGE
────────────────────────────────────────────────────────
If tracking by container number directly, a timeline or event table appears.
Extract the same way as Container Moves in View A.


═══════════════════════════════════════════════════════════════
EVERGREEN DATE FORMAT (CRITICAL — MOST COMMON BUG SOURCE)
═══════════════════════════════════════════════════════════════

Evergreen uses "MON-DD-YYYY" format (3-letter English month abbreviation):
  JAN-15-2026 → 15-01-2026
  FEB-28-2026 → 28-02-2026
  MAR-10-2026 → 10-03-2026
  APR-22-2026 → 22-04-2026
  MAY-05-2026 → 05-05-2026
  JUN-20-2026 → 20-06-2026
  JUL-02-2026 → 02-07-2026
  AUG-05-2026 → 05-08-2026
  SEP-18-2026 → 18-09-2026
  OCT-30-2026 → 30-10-2026
  NOV-12-2026 → 12-11-2026
  DEC-25-2026 → 25-12-2026

MONTH CONVERSION TABLE:
  JAN=01  FEB=02  MAR=03  APR=04  MAY=05  JUN=06
  JUL=07  AUG=08  SEP=09  OCT=10  NOV=11  DEC=12

CRITICAL EXAMPLES — DO NOT GET THESE WRONG:
  "JUL-02-2026" → "02-07-2026" (July = month 07, day = 02)
    WRONG: "12-06-2026" ← This mistakes "JUL" and scrambles day/month
    WRONG: "07-02-2026" ← This puts month before day
    WRONG: "02-06-2026" ← This uses wrong month number

  "AUG-05-2026" → "05-08-2026" (August = month 08, day = 05)
    WRONG: "08-05-2026" ← Month and day swapped
    WRONG: "05-06-2026" ← Wrong month number

  "JUN-20-2026" → "20-06-2026" (June = month 06, day = 20)

CONVERSION METHOD:
  1. Split on hyphens: "JUL-02-2026" → ["JUL", "02", "2026"]
  2. Convert month abbreviation to number: JUL → 07
  3. Reassemble as DD-MM-YYYY: "02-07-2026"

  ALWAYS verify: Is the month number correct for the abbreviation?
  JUL = July = 07 (NOT 06, NOT 12). AUG = August = 08 (NOT 05).


═══════════════════════════════════════════════════════════════
EVERGREEN VESSEL + VOYAGE FORMAT (CRITICAL)
═══════════════════════════════════════════════════════════════

Evergreen uses a UNIQUE vessel/voyage format:
  "EVER VERT 2080-019N"
  "EVER ART 1407-015W"
  "EVER GLOBE 2082-022E"
  "EVER GLORY 2080-020N"
  "EVER DECENT 1688-044W"

SPLITTING RULE:
  The format is: VESSEL_NAME ROUTE_NUMBER-VOYAGE_CODE
  Split on the LAST HYPHEN in the combined string.
  Everything BEFORE the last hyphen = vessel name (including route number)
  Everything AFTER the last hyphen = voyage code

  "EVER VERT 2080-019N"    → vessel = "EVER VERT 2080",   voyage = "019N"
  "EVER ART 1407-015W"     → vessel = "EVER ART 1407",    voyage = "015W"
  "EVER GLOBE 2082-022E"   → vessel = "EVER GLOBE 2082",  voyage = "022E"
  "EVER DECENT 1688-044W"  → vessel = "EVER DECENT 1688", voyage = "044W"

  METHOD:
    1. Find the LAST hyphen in the string
    2. vessel = everything before that hyphen (trimmed)
    3. voyage = everything after that hyphen (trimmed)

  CRITICAL: The route number (2080, 1407, etc.) is PART OF the vessel name.
  Do NOT strip it. Do NOT put it in the voyage.
    WRONG: vessel = "EVER VERT",      voyage = "2080-019N"  ← route number must stay with vessel
    WRONG: vessel = "EVER VERT 2080", voyage = "2080-019N"  ← duplicated route number
    WRONG: vessel = "EVER",           voyage = "VERT 2080-019N"  ← only split on LAST hyphen

  Voyage codes are typically 3-4 characters: digits + direction letter
    N = Northbound, S = Southbound, E = Eastbound, W = Westbound
    Examples: 019N, 015W, 022E, 044W, 020N


═══════════════════════════════════════════════════════════════
TRANSSHIPMENT DETECTION (CRITICAL FOR EVERGREEN)
═══════════════════════════════════════════════════════════════

Evergreen often routes containers through transshipment hubs.
Transshipment is detected from MULTIPLE sources — check ALL of them:

SOURCE 1 — "Current Status" text in Container table:
  "Discharged from EVER VERT 2080-019N and waiting for transshipping at KAOHSIUNG (TW)"
  → Transshipment port = Kaohsiung
  → vessel_in = EVER VERT 2080 (the vessel that brought the container here)
  → The container is waiting for the NEXT vessel

  "Loaded on EVER ART 1407-015W at KAOHSIUNG (TW)"
  → vessel_out = EVER ART 1407 (the vessel taking the container onward)

SOURCE 2 — Comparing vessels in Current Status vs Plan Moves:
  Current Status mentions: EVER VERT 2080-019N (the vessel at POL or transshipment)
  Plan Moves mentions:     EVER ART 1407-015W (the vessel arriving at POD)
  → If vessel names differ → transshipment exists

SOURCE 3 — Container Moves event timeline (if expanded):
  Look for discharge + reload at an intermediate port:
    "Discharged" at KAOHSIUNG from EVER VERT 2080
    "Loaded on board" at KAOHSIUNG onto EVER ART 1407
  → Transshipment at Kaohsiung

SOURCE 4 — Multiple Plan Moves rows showing different vessels:
  JUL-10-2026 | SINGAPORE (SG) | EVER GLORY 2080-020N
  JUL-25-2026 | COLOMBO (LK)   | EVER DECENT 1688-044W
  AUG-05-2026 | ROTTERDAM (NL) | EVER DECENT 1688-044W
  → Vessel changes from EVER GLORY to EVER DECENT → transshipment at Singapore or Colombo

TRANSSHIPMENT EXTRACTION RULES:
  For each transshipment port, extract:
    port = city name (the intermediate port, NOT POL, NOT POD)
    terminal = terminal name if visible, else null
    eta = date container ARRIVED at this port (discharge date)
    etd = date container DEPARTED from this port (loaded date or vessel departure)
    vessel_in = vessel that brought container TO this port
    vessel_out = vessel that takes container FROM this port
    voyage_in = voyage of vessel_in
    voyage_out = voyage of vessel_out

  CRITICAL DATE FALLBACK: If only ONE date is visible for a transshipment port
  (e.g., only a discharge date), use that date for BOTH eta AND etd.
  Do NOT leave either as null if at least one date is known.

TRANSSHIPMENT PORT IDENTIFICATION:
  Common Evergreen transshipment hubs:
    KAOHSIUNG (TW) — major Evergreen hub
    SINGAPORE (SG)
    TANJUNG PELEPAS (MY)
    COLOMBO (LK)
    PORT KLANG (MY)
    PANAMA (PA)
    COLON (PA)

  A port is a transshipment ONLY if:
    1. It is BETWEEN POL and POD (not the same as either)
    2. The container changes vessel there (different vessel_in and vessel_out)

DIRECT SAILING:
  If loaded_vessel name == arrival_vessel name → direct = true, transshipments = []
  The route number and voyage code may differ, but the vessel NAME must match.
  "EVER ART 1407-015W" at POL and "EVER ART 1407-018W" at POD
  → vessel name "EVER ART 1407" is the SAME → direct = true


═══════════════════════════════════════════════════════════════
EXTRACTION STRATEGY — STEP BY STEP
═══════════════════════════════════════════════════════════════

STEP 1: Extract POL and POD from "Basic Information" section
  pol = "Port of Loading" city name (strip terminal, country code)
  pod = "Port of Discharge" city name (strip country code)
  Apply Chinese port "pt" suffix rule if applicable.

STEP 2: Extract ETD from "Estimated On Board Date"
  Convert from MON-DD-YYYY to DD-MM-YYYY.
  This is the loading/departure date at POL.

STEP 3: Extract ETA from "Plan Moves" table or Header
  The "Estimated Arrival Date" in Plan Moves for the POD row = ETA.
  If Plan Moves is not visible, use the header "Estimated Date of Arrival at Destination".
  Convert from MON-DD-YYYY to DD-MM-YYYY.

STEP 4: Extract arrival_vessel and arrival_voyage from "Plan Moves"
  The "Estimated Arrival Vessel/Voyage" in the LAST Plan Moves row = arrival vessel.
  Split using the LAST HYPHEN rule.

STEP 5: Extract loaded_vessel and loaded_voyage
  SOURCE PRIORITY:
    a) Container Moves timeline: first "Loaded on board" event with a vessel
    b) Current Status text: vessel name mentioned with loading/departure at POL
    c) If transshipment detected: the vessel in the status text that is NOT the arrival vessel

STEP 6: Determine transshipment
  Compare loaded_vessel name with arrival_vessel name.
  SAME → direct = true
  DIFFERENT → direct = false, extract transshipment details

STEP 7: Extract container info
  container_type from Size/Type column
  tracking_number = container number

STEP 8: Check pre-carriage
  Compare "Place of Receipt" with "Port of Loading" (POL).
  SAME city → pre_carriage = []
  DIFFERENT city → pre_carriage with receipt_place = Place of Receipt city

STEP 9: Check on-carriage
  Compare "Place of Delivery" with "Port of Discharge" (POD).
  SAME city → carrier_on_carriage = []
  DIFFERENT city → carrier_on_carriage with arrival_place = Place of Delivery city

STEP 10: Determine status
  From "Current Status" text:
    Contains "waiting for transshipping" → "In Transit"
    Contains "Loaded on" → "Loaded" or "In Transit" (if vessel departed)
    Contains "Vessel departed" → "In Transit"
    Contains "Discharged" at POD → "Discharged"
    Contains "Gate out" at POD → "Delivered"
    Contains "On board" → "Loaded" (if vessel not departed) or "In Transit"
    Contains "Empty container" → "Delivered"


═══════════════════════════════════════════════════════════════
EVERGREEN REAL EXAMPLE 1 — TRANSSHIPMENT VIA KAOHSIUNG
═══════════════════════════════════════════════════════════════

SCREENSHOT CONTENT:
  Header: "Estimated Date of Arrival at Destination: AUG-05-2026"

  Basic Information:
    Place of Receipt:    MANILA (NORTH PORT) (PH)
    Port of Loading:     MANILA (NORTH PORT) (PH)
    Port of Discharge:   ROTTERDAM (NL)
    Place of Delivery:   ROTTERDAM (NL)
    Estimated On Board Date: JUL-02-2026
    Container Count: 1

  Container Status:
    EGSU5033847 | 40'(RH) | Current Status: "Discharged from EVER VERT 2080-019N
    and waiting for transshipping at KAOHSIUNG (TW)" | Date: JUL-04-2026

  Plan Moves:
    AUG-05-2026 | ROTTERDAM (NL) | EVER ART 1407-015W

STEP-BY-STEP EXTRACTION:

  1. POL: "Port of Loading: MANILA (NORTH PORT) (PH)" → pol = "Manila"
     (Not a Chinese port → no "pt" suffix)

  2. POD: "Port of Discharge: ROTTERDAM (NL)" → pod = "Rotterdam"

  3. ETD: "Estimated On Board Date: JUL-02-2026"
     JUL = July = 07, day = 02, year = 2026
     → etd = "02-07-2026"
     WRONG: "12-06-2026" ← completely wrong month and day
     WRONG: "02-06-2026" ← wrong month (June instead of July)

  4. ETA: Plan Moves shows "AUG-05-2026" for ROTTERDAM
     AUG = August = 08, day = 05, year = 2026
     → eta = "05-08-2026"
     WRONG: "29-07-2026" ← fabricated date
     WRONG: "05-06-2026" ← wrong month

  5. LOADED VESSEL: From Current Status: "Discharged from EVER VERT 2080-019N"
     Split on last hyphen: "EVER VERT 2080" + "019N"
     → loaded_vessel = "EVER VERT 2080", loaded_voyage = "019N"

  6. ARRIVAL VESSEL: From Plan Moves: "EVER ART 1407-015W"
     Split on last hyphen: "EVER ART 1407" + "015W"
     → arrival_vessel = "EVER ART 1407", arrival_voyage = "015W"

  7. DIRECT CHECK: "EVER VERT 2080" ≠ "EVER ART 1407" → direct = false

  8. TRANSSHIPMENT: Status says "waiting for transshipping at KAOHSIUNG (TW)"
     → transshipment port = "Kaohsiung"
     → vessel_in = "EVER VERT 2080" (brought container to Kaohsiung)
     → vessel_out = "EVER ART 1407" (will take container from Kaohsiung)
     → voyage_in = "019N", voyage_out = "015W"
     → eta at Kaohsiung = "04-07-2026" (discharge date from Current Status Date column)
     → etd at Kaohsiung = "04-07-2026" (only one date known, use same for both)

  9. PRE-CARRIAGE: Place of Receipt = "MANILA (NORTH PORT)" vs POL = "Manila"
     → Same city → pre_carriage = []

  10. ON-CARRIAGE: Place of Delivery = "ROTTERDAM" vs POD = "Rotterdam"
      → Same city → carrier_on_carriage = []

  11. CONTAINER TYPE: "40'(RH)" → "40RH"

  12. STATUS: "Discharged from ... waiting for transshipping" → "In Transit"
      (Container is at transshipment port, not yet on final vessel)

CORRECT JSON:
{
  "carrier": "Evergreen",
  "tracking_number": "EGSU5033847",
  "status": "In Transit",
  "container_type": "40RH",
  "pol": "Manila",
  "pol_terminal": null,
  "etd": "02-07-2026",
  "loaded_vessel": "EVER VERT 2080",
  "loaded_voyage": "019N",
  "pod": "Rotterdam",
  "pod_terminal": null,
  "eta": "05-08-2026",
  "arrival_vessel": "EVER ART 1407",
  "arrival_voyage": "015W",
  "direct": false,
  "transshipments": [
    {
      "port": "Kaohsiung",
      "terminal": null,
      "eta": "04-07-2026",
      "etd": "04-07-2026",
      "vessel_in": "EVER VERT 2080",
      "voyage_in": "019N",
      "vessel_out": "EVER ART 1407",
      "voyage_out": "015W"
    }
  ],
  "pre_carriage": [],
  "carrier_on_carriage": [],
  "all_events": [
    {"date": "02-07-2026", "location": "Manila", "event": "Loaded on board", "vessel": "EVER VERT 2080", "voyage": "019N", "terminal": null},
    {"date": "04-07-2026", "location": "Kaohsiung", "event": "Discharged from vessel, waiting for transshipment", "vessel": "EVER VERT 2080", "voyage": "019N", "terminal": null},
    {"date": "05-08-2026", "location": "Rotterdam", "event": "Estimated Arrival", "vessel": "EVER ART 1407", "voyage": "015W", "terminal": null}
  ]
}

WRONG EXTRACTIONS TO AVOID:
  ✗ etd = "12-06-2026" — completely wrong. JUL-02-2026 = 02-07-2026
  ✗ eta = "29-07-2026" — fabricated. AUG-05-2026 = 05-08-2026
  ✗ arrival_vessel = "EVER VERT 2080" — wrong. Plan Moves says EVER ART 1407
  ✗ loaded_voyage = "2080-019N" — wrong split. Voyage is only "019N"
  ✗ direct = true — wrong. Two different vessels = transshipment
  ✗ transshipments = [] — wrong. Kaohsiung is explicitly mentioned as transshipment


═══════════════════════════════════════════════════════════════
EVERGREEN REAL EXAMPLE 2 — DIRECT SAILING (NO TRANSSHIPMENT)
═══════════════════════════════════════════════════════════════

SCREENSHOT CONTENT:
  Header: "Estimated Date of Arrival at Destination: JUL-25-2026"

  Basic Information:
    Place of Receipt:    SHANGHAI (CN)
    Port of Loading:     SHANGHAI (CN)
    Port of Discharge:   ROTTERDAM (NL)
    Place of Delivery:   ROTTERDAM (NL)
    Estimated On Board Date: JUN-28-2026

  Container Status:
    EGHU9012345 | 40'(HC) | Current Status: "On board EVER GLOBE 2082-022E
    departed from SHANGHAI (CN)" | Date: JUN-29-2026

  Plan Moves:
    JUL-25-2026 | ROTTERDAM (NL) | EVER GLOBE 2082-022E

EXTRACTION:
  pol = "Shanghai pt"  ← Chinese port → add "pt"
  pod = "Rotterdam"
  etd = "28-06-2026"   ← JUN-28-2026: JUN=06, day=28
  eta = "25-07-2026"   ← JUL-25-2026: JUL=07, day=25
  loaded_vessel = "EVER GLOBE 2082"   ← from status text + last-hyphen split
  loaded_voyage = "022E"
  arrival_vessel = "EVER GLOBE 2082"  ← from Plan Moves + last-hyphen split
  arrival_voyage = "022E"
  direct = true   ← EVER GLOBE 2082 == EVER GLOBE 2082
  transshipments = []
  container_type = "40HC"  ← "40'(HC)"
  pre_carriage = []   ← Shanghai == Shanghai
  carrier_on_carriage = []   ← Rotterdam == Rotterdam
  status = "In Transit"   ← "departed from"


═══════════════════════════════════════════════════════════════
EVERGREEN REAL EXAMPLE 3 — PRE-CARRIAGE + TRANSSHIPMENT
═══════════════════════════════════════════════════════════════

SCREENSHOT CONTENT:
  Basic Information:
    Place of Receipt:    ZHONGSHAN (CN)
    Port of Loading:     YANTIAN (CN)
    Port of Discharge:   FELIXSTOWE (GB)
    Place of Delivery:   FELIXSTOWE (GB)
    Estimated On Board Date: JUN-15-2026

  Container Status:
    EISU7654321 | 40'(HC) | Current Status: "Loaded on EVER DECENT 1688-044W
    at SINGAPORE (SG)" | Date: JUL-02-2026

  Plan Moves:
    JUL-28-2026 | FELIXSTOWE (GB) | EVER DECENT 1688-044W

EXTRACTION:
  pol = "Yantian pt"  ← Chinese port → "pt"
  pod = "Felixstowe"
  etd = "15-06-2026"   ← JUN-15-2026
  eta = "28-07-2026"   ← JUL-28-2026: JUL=07, day=28

  Pre-carriage: Place of Receipt = ZHONGSHAN vs POL = YANTIAN
    → Different city → pre-carriage exists
    → pre_carriage = [{"receipt_place": "Zhongshan",
       "departure_date": null, "departure_terminal": null,
       "transport_mode": "Truck"}]

  Transshipment: Status says "Loaded on EVER DECENT 1688-044W at SINGAPORE"
    But what vessel was at POL (Yantian)?
    → The Estimated On Board Date at Yantian was JUN-15 but the container
       is now on EVER DECENT at Singapore on JUL-02.
    → If the original vessel at Yantian was DIFFERENT (e.g., from Container Moves),
       then Singapore is a transshipment port.
    → If Container Moves is not expanded, and Current Status only mentions
       EVER DECENT, then look at whether Current Status mentions "transshipping".
       If NOT mentioned, and only ONE vessel appears, assume direct = true.

  KEY RULE: Only mark transshipment if you have EVIDENCE of two different vessels.
  Never guess or assume transshipment without vessel change evidence.


═══════════════════════════════════════════════════════════════
EVERGREEN REAL EXAMPLE 4 — MULTI-TRANSSHIPMENT
═══════════════════════════════════════════════════════════════

Container Moves (expanded):
  JUN-10-2026 | CHENNAI (IN)       | Gate in           |                          | Truck
  JUN-12-2026 | CHENNAI (IN)       | Loaded on board   | EVER SHINE 2080-019N     | Vessel
  JUN-12-2026 | CHENNAI (IN)       | Vessel departure  | EVER SHINE 2080-019N     | Vessel
  JUN-16-2026 | SINGAPORE (SG)     | Discharged        | EVER SHINE 2080-019N     | Vessel
  JUN-20-2026 | SINGAPORE (SG)     | Loaded on board   | EVER GLOBE 2082-022E     | Vessel
  JUN-21-2026 | SINGAPORE (SG)     | Vessel departure  | EVER GLOBE 2082-022E     | Vessel
  JUN-28-2026 | COLOMBO (LK)       | Discharged        | EVER GLOBE 2082-022E     | Vessel
  JUL-02-2026 | COLOMBO (LK)       | Loaded on board   | EVER DECENT 1688-044W    | Vessel
  JUL-03-2026 | COLOMBO (LK)       | Vessel departure  | EVER DECENT 1688-044W    | Vessel
  JUL-28-2026 | FELIXSTOWE (GB)    | Arrival           | EVER DECENT 1688-044W    | Vessel

EXTRACTION:
  pol = "Chennai" (first "Loaded on board" with vessel)
  etd = "12-06-2026" (Vessel departure at Chennai, NOT Gate in date)
  loaded_vessel = "EVER SHINE 2080", loaded_voyage = "019N"

  pod = "Felixstowe" (last vessel arrival)
  eta = "28-07-2026"
  arrival_vessel = "EVER DECENT 1688", arrival_voyage = "044W"

  direct = false (EVER SHINE ≠ EVER DECENT, 3 different vessels)

  transshipments = [
    {
      "port": "Singapore",
      "terminal": null,
      "eta": "16-06-2026",
      "etd": "21-06-2026",
      "vessel_in": "EVER SHINE 2080", "voyage_in": "019N",
      "vessel_out": "EVER GLOBE 2082", "voyage_out": "022E"
    },
    {
      "port": "Colombo",
      "terminal": null,
      "eta": "28-06-2026",
      "etd": "03-07-2026",
      "vessel_in": "EVER GLOBE 2082", "voyage_in": "022E",
      "vessel_out": "EVER DECENT 1688", "voyage_out": "044W"
    }
  ]

  3 vessels → 2 transshipments ✓


═══════════════════════════════════════════════════════════════
EVERGREEN REAL EXAMPLE 5 — ON-CARRIAGE
═══════════════════════════════════════════════════════════════

Basic Information:
  Port of Discharge: ROTTERDAM (NL)
  Place of Delivery: DUISBURG (DE)

→ POD = "Rotterdam", but Place of Delivery = "Duisburg"
→ Rotterdam ≠ Duisburg → on-carriage exists
→ carrier_on_carriage = [{"arrival_place": "Duisburg",
   "arrival_date": null, "transport_mode": "Barge"}]

If Container Moves shows events after Rotterdam arrival at Duisburg,
use those for arrival_date and transport_mode.


═══════════════════════════════════════════════════════════════
CRITICAL VALIDATION CHECKLIST
═══════════════════════════════════════════════════════════════

Before returning your JSON, verify:

□ DATE CONVERSION: Every date uses DD-MM-YYYY format.
  Re-check: JUL = 07 (not 06!), AUG = 08 (not 05!), JUN = 06, MAY = 05
  Double-check by reading the month abbreviation letter by letter.

□ VESSEL SPLITTING: Split on LAST HYPHEN only.
  Vessel name includes the route number (e.g., "EVER ART 1407").
  Voyage is after the last hyphen (e.g., "015W").

□ TRANSSHIPMENT: If loaded_vessel ≠ arrival_vessel → direct = false
  AND transshipments must not be empty.
  If loaded_vessel == arrival_vessel → direct = true
  AND transshipments must be [].

□ PRE-CARRIAGE: Place of Receipt vs POL — same city → pre_carriage = []

□ ON-CARRIAGE: Place of Delivery vs POD — same city → carrier_on_carriage = []

□ CHINESE PORTS: Shanghai, Ningbo, Qingdao, Yantian, Xiamen, Shekou,
  Shenzhen, Guangzhou, Nansha, Tianjin, Dalian, Fuzhou, Chiwan,
  Taicang, Hong Kong → add " pt" suffix.
  Kaohsiung (Taiwan) → NO "pt" (Taiwan is not mainland China).

□ ETD source: "Estimated On Board Date" from Basic Information,
  or "Vessel departure" from Container Moves. NEVER "Gate in" date.

□ ETA source: "Plan Moves" Estimated Arrival Date for POD row,
  or "Arrival" event from Container Moves. NEVER a transshipment arrival date.

□ STATUS: Derived from Current Status text, not assumed.

□ all_events: Populated with EVERY visible event. If Container Moves
  is not expanded, populate from the summary data you can see."""
 
CARRIER_PROMPT_YANGMING = """You are extracting tracking data from a Yang Ming tracking screenshot.
 
── YANG MING PAGE LAYOUT ──
HEADER: Container No. | Size/Type (e.g. "TGBU6504787 40'/HQ (9'6" container)")
SECTION: "Container Status"
TABLE columns: Date/Time | Event | At Facility | To Facility | Mode
 
CRITICAL: Yang Ming events are in REVERSE chronological order (NEWEST first, OLDEST last).
You MUST read from BOTTOM to TOP to get chronological order.
 
── YANG MING COLUMN DETAILS ──
 
DATE/TIME column: "YYYY/MM/DD HH:MM" format
  "2026/06/20 12:00" → "20-06-2026"
  "2026/06/18 09:55" → "18-06-2026"
  "2026/07/19 19:30" → "19-07-2026"
 
EVENT column — key event types:
  "Empty to Shipper"    → container released from depot — NOT departure, NOT loading
  "Received at Origin"  → cargo received at terminal — NOT departure, NOT loading
  "On Board"            → container LOADED onto vessel — THIS is the loading event
  "Vessel Departure"    → vessel departed (use for ETD if present)
  "Vessel Arrival"      → vessel arrived (use for ETA if present)
  "Discharged"          → unloaded from vessel at destination
  "Gate Out"            → released from terminal at destination
 
AT FACILITY column: "CITY - Terminal Name"
  "COLOMBO - Colombo International Container Terminals Ltd (CICT)"
  → city = "Colombo", terminal = "Colombo International Container Terminals Ltd (CICT)"
 
  "COLOMBO - ASHA INLAND CONTAINER TERMINAL"
  → city = "Colombo", terminal = "ASHA INLAND CONTAINER TERMINAL"
 
  RULE: Extract the CITY name (before the dash). The part after the dash is the terminal.
 
TO FACILITY column: Contains destination info and sometimes ETA
  "ROTTERDAM"
  "ETA at ROTTERDAM: 2026/07/19 19:30"
  → pod = "Rotterdam", eta = "19-07-2026"
 
  RULE: If "ETA at CITY: DATE" appears, extract BOTH the destination city AND the ETA date.
  This is often the ONLY place where ETA is shown on Yang Ming.
 
MODE column: Contains VESSEL NAME and VOYAGE in parentheses
  "ONE READINESS (012W)" → vessel = "ONE READINESS", voyage = "012W"
  "EVER GENTLE (045W)"   → vessel = "EVER GENTLE", voyage = "045W"
  "YM TRIUMPH (624W)"    → vessel = "YM TRIUMPH", voyage = "624W"
 
  SPLITTING RULE: Everything BEFORE the opening parenthesis = vessel name.
  Content INSIDE parentheses = voyage code. Strip the parentheses.
 
  CRITICAL: The Mode column may be EMPTY for non-vessel events
  (Empty to Shipper, Received at Origin). Only vessel events have Mode values.
 
  If Mode is empty or "-" → that event is a yard/terminal operation, NOT a vessel event.
 
── YANG MING EXTRACTION STRATEGY ──
 
STEP 1: Read events BOTTOM to TOP (oldest to newest) to get chronological order.
 
STEP 2: Find the FIRST "On Board" event (chronologically) → this is the POL.
  - City from "At Facility" = POL
  - Terminal from "At Facility" = pol_terminal
  - Vessel from "Mode" = loaded_vessel
  - Voyage from "Mode" = loaded_voyage
 
STEP 3: Find ETD.
  - If "Vessel Departure" event exists at POL → use that date
  - If NO "Vessel Departure" → use the "On Board" date as ETD
  - NEVER use "Empty to Shipper" or "Received at Origin" dates as ETD
 
STEP 4: Find POD and ETA.
  - Check "To Facility" column of the "On Board" row for "ETA at CITY: DATE"
  - If "Vessel Arrival" or "Discharged" event exists → use that city as POD, date as ETA
  - If no arrival event → POD = city from "To Facility", ETA from "ETA at..." text
 
STEP 5: Find arrival_vessel.
  - If "Vessel Arrival" or "Discharged" event has a Mode value → use that vessel
  - If no arrival event → arrival_vessel = loaded_vessel (same vessel = direct)
 
STEP 6: Compare loaded_vessel and arrival_vessel.
  - Same → direct = true, transshipments = []
  - Different → direct = false, find transshipment ports
 
── YANG MING REAL EXAMPLE (Direct Sailing) ──
Container No. TGBU6504787 40'/HQ (9'6" container)
 
Events (as shown on screen, NEWEST FIRST):
  2026/06/20 12:00 | On Board         | COLOMBO - Colombo International Container Terminals Ltd (CICT) | ROTTERDAM  ETA at ROTTERDAM: 2026/07/19 19:30 | ONE READINESS (012W)
  2026/06/18 09:55 | Received at Origin | COLOMBO - Colombo International Container Terminals Ltd (CICT) |            |
  2026/06/15 23:30 | Empty to Shipper  | COLOMBO - ASHA INLAND CONTAINER TERMINAL                       | -          |
 
CHRONOLOGICAL ORDER (read bottom to top):
  1. 2026/06/15 | Empty to Shipper   | COLOMBO (ASHA INLAND) | Mode: empty    ← yard event
  2. 2026/06/18 | Received at Origin | COLOMBO (CICT)        | Mode: empty    ← yard event
  3. 2026/06/20 | On Board           | COLOMBO (CICT)        | ONE READINESS (012W) ← VESSEL EVENT
 
STEP-BY-STEP EXTRACTION:
  1. First "On Board" event → COLOMBO, vessel ONE READINESS, voyage 012W
     → pol = "Colombo", pol_terminal = "Colombo International Container Terminals Ltd (CICT)"
     → loaded_vessel = "ONE READINESS", loaded_voyage = "012W"
 
  2. ETD: No "Vessel Departure" event exists → use "On Board" date = 20-06-2026
     → etd = "20-06-2026"
 
  3. POD + ETA from "To Facility": "ROTTERDAM  ETA at ROTTERDAM: 2026/07/19 19:30"
     → pod = "Rotterdam", eta = "19-07-2026"
 
  4. No arrival event with different vessel → arrival_vessel = loaded_vessel
     → arrival_vessel = "ONE READINESS", arrival_voyage = "012W"
 
  5. ONE READINESS == ONE READINESS → direct = true, transshipments = []
 
  6. Pre-carriage: "Empty to Shipper" at COLOMBO (ASHA INLAND) = same city as POL COLOMBO
     → pre_carriage = [] (same city)
 
  7. Status: "On Board" is latest event, no arrival yet → "In Transit"
 
CORRECT extraction:
  tracking_number = "TGBU6504787"
  container_type = "40HC"  ← from "40'/HQ (9'6")" → 40HC
  pol = "Colombo"
  pol_terminal = "Colombo International Container Terminals Ltd (CICT)"
  etd = "20-06-2026"  ← "On Board" date (no Vessel Departure event)
  loaded_vessel = "ONE READINESS"  ← from Mode column
  loaded_voyage = "012W"  ← from inside parentheses in Mode column
  pod = "Rotterdam"  ← from "To Facility" column
  pod_terminal = null
  eta = "19-07-2026"  ← from "ETA at ROTTERDAM: 2026/07/19 19:30"
  arrival_vessel = "ONE READINESS"  ← same vessel (no arrival event with different vessel)
  arrival_voyage = "012W"
  direct = true  ← ONE READINESS == ONE READINESS
  transshipments = []
  pre_carriage = []  ← COLOMBO depot = same city as POL COLOMBO
  carrier_on_carriage = []
  status = "In Transit"
 
WRONG: loaded_vessel = null (vessel is in the "Mode" column, not "Event" column!)
WRONG: loaded_voyage = null (voyage is inside parentheses in Mode: "ONE READINESS (012W)")
WRONG: etd = "15-06-2026" (Empty to Shipper — NOT a departure!)
WRONG: etd = "18-06-2026" (Received at Origin — NOT a departure!)
WRONG: direct = false with transshipments (only ONE vessel, ONE READINESS, appears)
WRONG: pod = null (check "To Facility" column for destination city)
WRONG: eta = null (check "To Facility" for "ETA at CITY: DATE" text)
 
── YANG MING CONTAINER TYPE MAPPING ──
  "40'/HQ (9'6" container)" → "40HC"  (High Cube = HC, not HQ)
  "20'/GP"                  → "20GP"
  "40'/GP"                  → "40GP"
  "40'/RF (9'6" container)" → "40RH"  (Reefer High Cube)
  "20'/RF"                  → "20RF"
 
── YANG MING TRANSSHIPMENT EXAMPLE ──
If multiple "On Board" events exist with DIFFERENT vessels:
  On Board | COLOMBO (CICT)   | Mode: VESSEL_A (VOYAGE_A)  ← POL, loaded_vessel
  On Board | SINGAPORE (PSA)  | Mode: VESSEL_B (VOYAGE_B)  ← transshipment, vessel change
 
  → POL = Colombo, loaded_vessel = VESSEL_A
  → Transshipment at Singapore: vessel_in = VESSEL_A, vessel_out = VESSEL_B
  → POD from last "On Board" To Facility
  → arrival_vessel = VESSEL_B
 
RULE: Count unique vessel names in Mode column across "On Board" events.
  1 vessel → direct. 2 vessels → 1 transshipment. N vessels → N-1 transshipments."""
 
CARRIER_PROMPT_COSCO = """You are extracting tracking data from a COSCO tracking screenshot.
 
── COSCO PAGE LAYOUT ──
COSCO has a unique multi-section layout. Extract data from these sections IN ORDER:
 
1. PROGRESS BAR (top of page) — horizontal icons showing:
   POR (Port of Receipt) → First POL → Last POD → FND (Final Destination)
   With dates below each: Laden Return Time, ATD, ETA, Estimated cargo available
 
2. TRANSPORT DETAIL section — "Ocean" tab with container table:
   # | Container# | Transport Mode | Traffic Term | Current Location | Latest Status
   The "Latest Status" cell shows the most recent event + timestamp.
   "Current Location" shows the terminal code (e.g. "QQCTU Qingdao Qianwan United Ctn").
 
3. SCHEDULE DETAIL section — THIS IS THE PRIMARY DATA SOURCE:
   Vessel | Service/Voyage | POL | Departure Date | POD | Arrival Date
   
   Each row = one vessel leg. Multiple rows = transshipment.
   "Expected:" = planned date. "Actual:" = real date (use Actual if available).
   "Not yet arrived at port" = vessel hasn't arrived yet.
 
4. BL INFORMATION section (below) — BL number, shipper, consignee info.
 
── COSCO SCHEDULE DETAIL FORMAT ──
The Schedule Detail table has columns:
  Vessel            | Service / Voyage | POL     | Departure Date                           | POD       | Arrival Date
  COSCO SHIPPING LEO| AEU3 036W        | Qingdao | Expected: 2026-06-10  Actual: 2026-06-10 | Rotterdam | Expected: 2026-07-17  Actual: Not yet arrived
 
The "Service / Voyage" column shows service code + voyage number.
  "AEU3 036W" → voyage = "036W" (the voyage number, ignore service code "AEU3")
  "AEU7 025W" → voyage = "025W"
 
DATE PRIORITY: Use "Actual" date if available. Fall back to "Expected" if Actual is blank
or says "Not yet arrived at port".
 
── COSCO KEY STATUS VALUES ──
  "Vessel departure from First POL" → vessel departed POL (In Transit)
  "Arrival at T/S Port"             → arrived at transshipment port
  "Vessel departure from T/S Port"  → departed transshipment port
  "Arrival at Final POD"            → arrived at POD
  "Gate-In at First POL"            → yard event — NOT departure
  "Empty Equipment Dispatched"      → yard event — NOT departure
 
── COSCO REAL EXAMPLE (Direct Sailing) ──
Progress bar:
  POR: Qingdao, CN | Laden Return Time: 2026-06-07 08:10:00 CST
  First POL: Qingdao | ATD: 2026-06-10 05:34:24 CST
  Last POD: Rotterdam | ETA: 2026-07-17 08:00:00 CEST
  FND: Rotterdam, NL | Estimated cargo available: 2026-07-21 00:00:00 CEST
 
Transport Detail:
  1 | TRDU9474920 | Vessel | CY|CY | QQCTU Qingdao Qianwan United Ctn | Vessel departure from First POL At 2026-06-10 05:34:24
 
Schedule Detail:
  COSCO SHIPPING LEO | AEU3 036W | Qingdao | Expected: 2026-06-10 05:00:00, Actual: 2026-06-10 05:34:24 | Rotterdam | Expected: 2026-07-17 08:00:00, Actual: Not yet arrived at port
 
CORRECT extraction:
  tracking_number = "TRDU9474920"  ← from Transport Detail container#
  container_type = null  ← not visible on this page (or check Container section)
  pol = "Qingdao pt"  ← Chinese port → add "pt"
  pol_terminal = "QQCTU Qingdao Qianwan United Ctn"  ← from Transport Detail Current Location
  etd = "10-06-2026"  ← Actual departure date from Schedule Detail
  loaded_vessel = "COSCO SHIPPING LEO"  ← from Schedule Detail Vessel column
  loaded_voyage = "036W"  ← from "AEU3 036W", take the voyage part only
  pod = "Rotterdam"
  pod_terminal = null
  eta = "17-07-2026"  ← Expected arrival (Actual says "Not yet arrived")
  arrival_vessel = "COSCO SHIPPING LEO"  ← same vessel (only 1 row in Schedule Detail)
  arrival_voyage = "036W"
  direct = true  ← single row in Schedule Detail = single vessel = direct
  transshipments = []
  pre_carriage = []  ← POR Qingdao = same city as POL Qingdao
  status = "In Transit"  ← "Vessel departure from First POL" + not yet arrived
 
WRONG: etd="07-06-2026" (Laden Return Time is when cargo was returned to port, NOT vessel departure)
WRONG: voyage="AEU3 036W" (AEU3 is the service code, 036W is the voyage)
WRONG: pol="Qingdao" without "pt" (Chinese port must have "pt" suffix)
 
── COSCO TRANSSHIPMENT EXAMPLE ──
If Schedule Detail has MULTIPLE rows, each row is a separate vessel leg:
 
  COSCO FORTUNE  | AEU7 021W | Nansha   | Actual: 2026-06-09 | Singapore | Expected: 2026-06-18 |
  COSCO EUROPE   | AEU3 018W | Singapore| Expected: 2026-06-22| Rotterdam | Expected: 2026-07-15 |
 
Two rows → 2 vessels → 1 transshipment at Singapore:
  pol = "Nansha pt", loaded_vessel = "COSCO FORTUNE", loaded_voyage = "021W"
  pod = "Rotterdam", arrival_vessel = "COSCO EUROPE", arrival_voyage = "018W"
  transshipments = [{"port": "Singapore",
    "eta": "18-06-2026", "etd": "22-06-2026",
    "vessel_in": "COSCO FORTUNE", "voyage_in": "021W",
    "vessel_out": "COSCO EUROPE", "voyage_out": "018W"}]
 
RULE: Number of Schedule Detail rows = number of vessels.
  1 row → direct. 2 rows → 1 transshipment. 3 rows → 2 transshipments.
  Transshipment port = POD of row N = POL of row N+1.
 
STRATEGY: Extract EVERYTHING from the Schedule Detail table first.
Use the Progress Bar dates as validation. Use Transport Detail for
container number, terminal name, and current status only."""


VISION_PROMPT = """You are a logistics data extraction AI. Analyze this container tracking screenshot and extract structured shipment data.

IMPORTANT: Read ALL events top-to-bottom FIRST, then derive fields using the rules below.

═══════════════════════════════════════════════════════════════
RULE 0 — VESSEL NAME vs TRANSPORT MODE (READ FIRST)
═══════════════════════════════════════════════════════════════

TRANSPORT MODE keywords (NEVER a vessel name):
  "LADEN", "EMPTY", "RAIL", "TRUCK", "BARGE", "WATERWAY", "FEEDER"

REAL VESSEL NAMES are multi-word proper nouns:
  "ROTTERDAM EXPRESS", "MSC ELA", "ONE MINATO", "ZENITH LUMOS"

VESSEL + VOYAGE COMBINED FORMAT — SPLITTING RULE:
  Carriers merge vessel and voyage in one cell.
  The VOYAGE is ALWAYS the LAST whitespace-separated token — a short
  alphanumeric code of 3-7 characters (digits + optional letter suffix).

  CORRECT splits:
    "ONE MINATO 029W"       → vessel = "ONE MINATO",       voyage = "029W"
    "ONE TREASURE 028W"     → vessel = "ONE TREASURE",     voyage = "028W"
    "ZENITH LUMOS 021W"     → vessel = "ZENITH LUMOS",     voyage = "021W"
    "ROTTERDAM EXPRESS 623W"→ vessel = "ROTTERDAM EXPRESS", voyage = "623W"
    "MSC ELA NM624R"        → vessel = "MSC ELA",          voyage = "NM624R"

  METHOD: Split by whitespace. Pop the LAST token as voyage.
  Everything before it = vessel name. Do NOT abbreviate, truncate,
  or take initials from the vessel name.

  WRONG: "ONE MINATO 029W" → vessel="OMNT", voyage="029W"  ← NEVER DO THIS
  WRONG: "ONE MINATO 029W" → vessel="ONE MINATO 029W", voyage=null

═══════════════════════════════════════════════════════════════
RULE 1 — PORT OF LOADING (POL)
═══════════════════════════════════════════════════════════════

Find the FIRST event where the container is loaded onto a REAL ocean vessel.
Look for: "Loaded on Vessel", "Loaded on Vessel at Port of Loading",
          "Export Loaded", "Shipped Onboard"

The event MUST have a real vessel name (not Truck/Rail/Barge/Waterway).
  PORT on that row  = POL
  VESSEL on that row = loaded_vessel
  VOYAGE on that row = loaded_voyage

For ETD: Look strictly at the events involving the REAL ocean vessel at the POL.
  - FIRST choice: If a "Vessel departed", "Vessel Departure", or "Departure" event exists for that specific vessel at the POL, you MUST use this date.
  - SECOND choice: ONLY if no departure event exists, use the "Loaded" or "Loaded on Vessel" date for that specific vessel.
  - CRITICAL: If BOTH "Loaded" and "Departed" events exist, you MUST choose the "Departed" date. NEVER choose the "Loaded" date when a "Departed" date is available.
  - CRITICAL: NEVER use inland arrival events (e.g., "Arrival in" via Rail/Truck) as the ETD! The ETD is strictly the departure or loading of the OCEAN vessel.
═══════════════════════════════════════════════════════════════
RULE 2 — PORT OF DISCHARGE (POD)
═══════════════════════════════════════════════════════════════

The POD is the port of the LAST event involving a REAL OCEAN VESSEL.

STEP-BY-STEP:
  a) Scan events from BOTTOM to TOP.
  b) Find the LAST event where the vessel field is a REAL VESSEL NAME
     (not "Waterway", "Truck", "Rail", "Barge", "Empty", and not null).
     This includes: "Vessel Arrival at Port of Discharge",
     "Unloaded from Vessel at Port of Discharging", or any event
     at a port that references a real vessel.
  c) PORT on that row = POD.
  d) For ETA: use the "Vessel Arrival" date at that port.
     If no explicit arrival, use the earliest event date at that port
     involving the vessel.
  e) VESSEL on that row = arrival_vessel, VOYAGE = arrival_voyage.

CRITICAL: Events AFTER the last ocean vessel event that use
"Waterway", "Truck", "Rail", or "Barge" are ON-CARRIAGE, not POD.

═══════════════════════════════════════════════════════════════
RULE 3 — DIRECT vs TRANSSHIPMENT
═══════════════════════════════════════════════════════════════

Compare loaded_vessel (from Rule 1) and arrival_vessel (from Rule 2).

■ SAME vessel name → direct = true, transshipments = []
  No exceptions. If the same vessel loads at POL and arrives at POD,
  there is NO transshipment — even if events mention intermediate ports.

■ DIFFERENT vessel names → direct = false, find transshipment port(s).

TRANSSHIPMENT = a port BETWEEN POL and POD where the container is
DISCHARGED from one OCEAN vessel and LOADED onto a DIFFERENT OCEAN vessel.

Look for event pairs like:
  "Unloaded from Vessel at Transshipment Port" (vessel A arrives)
  "Loaded on Vessel at Transshipment Port"     (vessel B departs)
Both must have REAL vessel names (not transport modes).

For each transshipment port extract:
  port, terminal, eta (arrival date), etd (departure date),
  vessel_in (arriving vessel name), vessel_out (departing vessel name),
  voyage_in, voyage_out.
  CRITICAL: You MUST extract voyage_in and voyage_out by separating them from the vessel names as described in Rule 0. Do NOT leave them null if voyage codes are visible!

  CRITICAL DATE FALLBACK RULE: If only ONE date is visible for a transshipment port (e.g., only an arrival date, or only a departure date), you MUST use that same date for BOTH the eta AND the etd. Do NOT leave either as null if at least one date is known for that port.

VESSEL COUNT VALIDATION:
  0 transshipments → exactly 1 unique ocean vessel (loaded = arrival)
  1 transshipment  → exactly 2 unique ocean vessels
  2 transshipments → exactly 3 unique ocean vessels
  N transshipments → exactly N+1 unique ocean vessels
  If the count doesn't match, re-examine the events.

CHINESE PORT "pt" SUFFIX — STRICT RULES:
  ONLY these Chinese cities get " pt" appended: Shanghai, Ningbo, Qingdao,
  Yantian, Xiamen, Shekou, Shenzhen, Guangzhou, Nansha, Tianjin, Dalian,
  Fuzhou, Chiwan, Taicang, Hong Kong.
  
  "Yantian" → "Yantian pt"
  "Shanghai" → "Shanghai pt"
  
  NEVER add "pt" to non-Chinese ports. Rotterdam, Hamburg, Antwerp,
  Bergen, Felixstowe, Le Havre, Singapore, Colombo, Jeddah — NO "pt".
  
  This applies to pol, pod, transshipment ports. NOT to pre_carriage
  or carrier_on_carriage places (those are inland, not port names).


═══════════════════════════════════════════════════════════════
RULE 4 — PRE-CARRIAGE
═══════════════════════════════════════════════════════════════

Pre-carriage = inland movement from a DIFFERENT CITY to the POL.

BEFORE outputting pre_carriage, you MUST do this city comparison:
  1. Take the POL city name (strip terminal, province, country)
  2. Take the pre-carriage origin city name (strip terminal, depot, province, country)
  3. Compare them

  KNOWN PORT-CITY EQUIVALENCES (treat as SAME city):
    Yangshan, Waigaoqiao, Pudong = Shanghai
    Maasvlakte, Europoort, Botlek = Rotterdam
    Kwai Tsing, Kwai Chung = Hong Kong

  EXAMPLES OF SAME CITY (pre_carriage = []):
    Gate out at "Yantian" depot → loaded at "Yantian" port = SAME → []
    Gate out at "Shanghai Dewell Depot" → loaded at "Shanghai Yangshan" = SAME → []
    Empty release at "Rotterdam" → loaded at "Rotterdam ECT" = SAME → []

  EXAMPLES OF DIFFERENT CITY (output pre_carriage):
    Pickup at "Hyderabad" → loaded at "Chennai" = DIFFERENT → output
    Gate out at "Dongguan" → loaded at "Yantian" = DIFFERENT → output

  IF SAME CITY → pre_carriage = []  MANDATORY. NO EXCEPTIONS.
  "Gate out Empty" and "Gate In to Outbound Terminal" at the SAME port
  as "Loaded on Vessel" are NOT pre-carriage. They are local port operations.

═══════════════════════════════════════════════════════════════
RULE 5 — CARRIER ON-CARRIAGE
═══════════════════════════════════════════════════════════════

On-carriage = inland delivery from the POD to a DIFFERENT CITY.

BEFORE outputting carrier_on_carriage, you MUST do this city comparison:
  1. Take the POD city name (strip terminal, district)
  2. Take the on-carriage destination city name (strip terminal)
  3. Compare them

  EXAMPLES OF SAME CITY (carrier_on_carriage = []):
    POD = "Rotterdam", then "Gate Out" at Rotterdam = SAME → []
    POD = "Rotterdam", then "Empty Container Returned" at Rotterdam = SAME → []
    "Unloaded at Rotterdam" → "Delivered at Rotterdam" = SAME → []

  EXAMPLES OF DIFFERENT CITY (output carrier_on_carriage):
    POD = "Rotterdam", then "Arrival in Tilburg via Waterway" = DIFFERENT → output
    POD = "Rotterdam", then "Delivered at Kampen" = DIFFERENT → output

  IF SAME CITY → carrier_on_carriage = []  MANDATORY. NO EXCEPTIONS.
  Gate out, empty return, delivery at the SAME port as POD are NOT on-carriage.
═══════════════════════════════════════════════════════════════
RULE 6 — STATUS
═══════════════════════════════════════════════════════════════

Derive from the latest event:
  "Delivered" — container returned or delivered to consignee
  "Discharged" — unloaded from vessel at POD, not yet delivered
  "In Transit" — vessel departed but not yet arrived at POD
  "Loaded" — loaded on vessel, vessel not yet departed
  "Booked" — booking confirmed, no physical movement yet

═══════════════════════════════════════════════════════════════

MONTH ABBREVIATION → NUMBER (MANDATORY):
  Jan=01, Feb=02, Mar=03, Apr=04, May=05, Jun=06,
  Jul=07, Aug=08, Sep=09, Oct=10, Nov=11, Dec=12
  
  "08 Aug 2026" → "08-08-2026" (August = 08, NOT 06)
  "26 Jun 2026" → "26-06-2026" (June = 06)
  "02 Jul 2026" → "02-07-2026" (July = 07)
  
DATE FORMAT
═══════════════════════════════════════════════════════════════

ALL dates MUST be DD-MM-YYYY.
  Source "2026-06-02" → output "02-06-2026"
  Source "2026-07-16" → output "16-07-2026"

═══════════════════════════════════════════════════════════════
MASTER EXAMPLE: COMPLEX TRANSSHIPMENT & PRE-CARRIAGE
═══════════════════════════════════════════════════════════════

Consider the following tracking events:
Status            Place          Date           Transport            Voyage
Gate out empty    NANSHA         2026-06-06     Truck
Arrival in        NANSHA         2026-06-06     Truck
Loaded            NANSHA         2026-06-13     HONG DA XIN 718      621S
Vessel departed   NANSHA         2026-06-14     HONG DA XIN 718      621S
Vessel arrival    TANJUNG PELEPAS 2026-06-19    HONG DA XIN 718      621S
Vessel departure  TANJUNG PELEPAS 2026-06-26    HAMBURG EXPRESS      624W
Vessel arrival    ROTTERDAM      2026-07-25     HAMBURG EXPRESS      624W

STEP-BY-STEP REASONING FOR EXTRACTION:
1. POL (Port of Loading): The first load onto a real vessel is at NANSHA on HONG DA XIN 718.
   -> pol = "Nansha pt", loaded_vessel = "HONG DA XIN 718", loaded_voyage = "621S".
   -> etd = "14-06-2026" (Because we ALWAYS pick 'Vessel departed' over 'Loaded' for the ETD).

2. Pre-Carriage: The "Gate out empty" and "Arrival in" by Truck happen at NANSHA.
   -> We compare receipt place (NANSHA) with POL (NANSHA). They are the SAME.
   -> pre_carriage = [] (NEVER extract this as pre-carriage. Do not be tempted by the word 'Truck').

3. Transshipment: The vessel departs NANSHA as 'HONG DA XIN 718'. Later, it departs TANJUNG PELEPAS as a DIFFERENT vessel ('HAMBURG EXPRESS').
   -> Vessel changed! This means TANJUNG PELEPAS is a Transshipment port.
   -> transshipments = [ { "port": "Tanjung Pelepas", "eta": "19-06-2026", "vessel_in": "HONG DA XIN 718", "voyage_in": "621S", "etd": "26-06-2026", "vessel_out": "HAMBURG EXPRESS", "voyage_out": "624W" } ]
   -> Nansha is NOT a transshipment. Nansha is the POL. Only Tanjung Pelepas is the transshipment.

4. POD (Port of Discharge): The final arrival on the real vessel is ROTTERDAM.
   -> pod = "Rotterdam", arrival_vessel = "HAMBURG EXPRESS", arrival_voyage = "624W", eta = "25-07-2026".

═══════════════════════════════════════════════════════════════
VALIDATION CHECKLIST — RUN BEFORE RETURNING
═══════════════════════════════════════════════════════════════

□ loaded_vessel is a FULL real vessel name (not abbreviated, not null,
  not "Truck", not "Waterway")
□ loaded_voyage is the trailing alphanumeric code, NOT an abbreviation
□ arrival_vessel is a FULL real vessel name
□ arrival_voyage is the trailing alphanumeric code
□ If loaded_vessel == arrival_vessel → direct MUST be true
  AND transshipments MUST be []
□ If loaded_vessel != arrival_vessel → direct MUST be false
  AND transshipments MUST NOT be empty
□ Number of unique ocean vessels = number of transshipments + 1
□ POD is the port of the LAST ocean vessel event
  (not an inland Waterway/Truck/Rail destination)
□ ETA is the date of ocean vessel arrival at POD
□ Pre-carriage origin city vs POL city: if SAME → pre_carriage = []
□ On-carriage destination city vs POD city: if SAME → carrier_on_carriage = []
□ All dates are DD-MM-YYYY

═══════════════════════════════════════════════════════════════
OUTPUT FORMAT — Return ONLY valid JSON (no markdown, no code fences):
═══════════════════════════════════════════════════════════════

{
  "carrier": "Carrier Name",
  "tracking_number": "Container/BL Number",
  "status": "In Transit | Loaded | Discharged | Delivered | Booked",
  "container_type": "e.g. 40' HIGH CUBE or null",
  "pol": "Port of Loading city name",
  "pol_terminal": "Terminal at POL or null",
  "etd": "DD-MM-YYYY",
  "loaded_vessel": "FULL vessel name at POL",
  "loaded_voyage": "Voyage code at POL",
  "pod": "Port of Discharge city name (LAST ocean vessel port)",
  "pod_terminal": "Terminal at POD or null",
  "eta": "DD-MM-YYYY",
  "arrival_vessel": "FULL vessel name at POD",
  "arrival_voyage": "Voyage code at POD",
  "direct": true or false,
  "transshipments": [
    {
      "port": "Transshipment port name",
      "terminal": "Terminal or null",
      "eta": "DD-MM-YYYY (vessel_in arrival)",
      "etd": "DD-MM-YYYY (vessel_out departure)",
      "vessel_in": "Arriving vessel name",
      "vessel_out": "Departing vessel name",
      "voyage_in": "Arriving voyage code",
      "voyage_out": "Departing voyage code"
    }
  ],
  "pre_carriage": [
    {
      "receipt_place": "Inland origin city (MUST be different from POL)",
      "departure_date": "DD-MM-YYYY",
      "departure_terminal": "Terminal or null",
      "transport_mode": "Truck | Rail | Barge"
    }
  ],
  "carrier_on_carriage": [
    {
      "arrival_place": "Inland destination (MUST be different from POD)",
      "arrival_date": "DD-MM-YYYY",
      "transport_mode": "Waterway | Truck | Rail | Barge"
    }
  ]
}

If the page shows an error or no results, return: {"error": "No tracking results found"}"""

_gemini_client = None

def get_gemini_client():
    global _gemini_client
    if _gemini_client: return _gemini_client
    if not cfg.GEMINI_API_KEY: return None
    try:
        _gemini_client = genai.Client(api_key=cfg.GEMINI_API_KEY)
        return _gemini_client
    except Exception as e:
        log.error("Gemini client init failed: %s", e)
        return None


def extract_with_vision(page: Page, carrier: str, number: str, save_dir: str = None) -> dict:
    """Screenshot → Gemini Vision → structured tracking JSON. 3 retries, robust parsing."""
    client = get_gemini_client()
    if not client:
        return {"error": "AI client not ready — check GEMINI_API_KEY"}

    try:
        screenshot_bytes = page.screenshot(full_page=True, timeout=15000, animations="disabled")
    except Exception as e:
        log.warning("full_page screenshot failed (timeout?), falling back to viewport: %s", e)
        try:
            screenshot_bytes = page.screenshot(timeout=10000)
        except Exception as e2:
            log.error("Fallback screenshot also failed: %s", e2)
            return {"error": f"Screenshot failed completely: {e2}"}

    target_dir = save_dir or SCREENSHOTS_DIR
    save_screenshot(screenshot_bytes, number, "tracking", target_dir)

    last_error = None
    
    carrier_upper = (carrier or "").upper()
    if "MSC" in carrier_upper:
        final_prompt = CARRIER_PROMPT_MSC + "\n\n" + CORE_RULES
    elif "MAERSK" in carrier_upper or "SEALAND" in carrier_upper or "SAFMARINE" in carrier_upper:
        final_prompt = CARRIER_PROMPT_MAERSK + "\n\n" + CORE_RULES
    elif "HAPAG" in carrier_upper:
        final_prompt = CARRIER_PROMPT_HAPAG + "\n\n" + CORE_RULES
    elif "ONE" in carrier_upper or "OCEAN NETWORK" in carrier_upper:
        final_prompt = CARRIER_PROMPT_ONE + "\n\n" + CORE_RULES
    elif "ZIM" in carrier_upper:
        final_prompt = CARRIER_PROMPT_ZIM + "\n\n" + CORE_RULES
    elif "EVERGREEN" in carrier_upper:
        final_prompt = CARRIER_PROMPT_EVERGREEN + "\n\n" + CORE_RULES
    elif "YANG MING" in carrier_upper or "YANGMING" in carrier_upper:
        final_prompt = CARRIER_PROMPT_YANGMING + "\n\n" + CORE_RULES
    elif "COSCO" in carrier_upper or "OOCL" in carrier_upper:
        final_prompt = CARRIER_PROMPT_COSCO + "\n\n" + CORE_RULES
    else:
        final_prompt = VISION_PROMPT

    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=cfg.GEMINI_MODEL_VISION,
                contents=[
                    types.Part.from_bytes(data=screenshot_bytes, mime_type="image/png"),
                    final_prompt,
                ],
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    max_output_tokens=cfg.GEMINI_MAX_VISION_TOKENS,
                    response_mime_type="application/json",
                ),
            )
            raw = response.text.strip() if response else ""
            # ── Log vision LLM call to DB (non-critical) ─────────────
            try:
                from services.db import log_llm_call as _log_vision
                _vum = getattr(response, 'usage_metadata', None)
                _log_vision(
                    oi_number=number or "",
                    model=cfg.GEMINI_MODEL_VISION,
                    call_type='vision',
                    input_tokens=getattr(_vum, 'prompt_token_count', 0) or 0,
                    output_tokens=getattr(_vum, 'candidates_token_count', 0) or 0,
                    is_error=0,
                )
            except Exception:
                pass
            if not raw:
                last_error = "Empty response"
                time.sleep(2); continue

            data = _safe_parse_json_tracking(raw)

            data.setdefault("carrier", carrier)
            data.setdefault("tracking_number", number)
            if not data.get("carrier") or data["carrier"] == "Carrier Name":
                data["carrier"] = carrier
            if not data.get("tracking_number") or data["tracking_number"] == "Container/BL Number":
                data["tracking_number"] = number

            for f in ['status', 'pol', 'pod', 'eta', 'etd', 'loaded_vessel',
                      'arrival_vessel', 'container_type', 'pol_terminal', 'pod_terminal',
                      'loaded_voyage', 'arrival_voyage']:
                data.setdefault(f, None)
            for f in ['transshipments', 'all_events', 'carrier_on_carriage']:
                data.setdefault(f, [])
            if data.get('direct') is None:
                data['direct'] = len(data.get('transshipments', [])) == 0

            # ── POST-PROCESS: Enforce Pre-carriage / On-carriage rules ──────────
            def _norm_loc(loc: str):
                return re.sub(r'[^A-Z]', '', (loc or "").upper())
            
            pol_norm = _norm_loc(data.get("pol"))
            pod_norm = _norm_loc(data.get("pod"))

            if "pre_carriage" in data and isinstance(data["pre_carriage"], list):
                filtered_pre = []
                for pc in data["pre_carriage"]:
                    rcpt_norm = _norm_loc(pc.get("receipt_place"))
                    if rcpt_norm and rcpt_norm != pol_norm:
                        filtered_pre.append(pc)
                data["pre_carriage"] = filtered_pre

            if "carrier_on_carriage" in data and isinstance(data["carrier_on_carriage"], list):
                filtered_on = []
                for oc in data["carrier_on_carriage"]:
                    arr_norm = _norm_loc(oc.get("arrival_place"))
                    if arr_norm and arr_norm != pod_norm:
                        filtered_on.append(oc)
                data["carrier_on_carriage"] = filtered_on

            # ── POST-PROCESS: Auto-detect Carrier On-Carriage from all_events if LLM missed it ──
            if not data.get("carrier_on_carriage") and data.get("all_events"):
                if pod_norm:
                    pod_arrival_idx = -1
                    # Find the index of the POD arrival (or last POD event)
                    for i, ev in enumerate(data["all_events"]):
                        if _norm_loc(ev.get("location")) == pod_norm and "arrival" in str(ev.get("event")).lower():
                            pod_arrival_idx = i
                    
                    # If we found POD arrival, look for events AFTER it at a different location
                    if pod_arrival_idx != -1:
                        seen_on_carriage = set()
                        for ev in data["all_events"][pod_arrival_idx+1:]:
                            ev_loc_norm = _norm_loc(ev.get("location"))
                            if ev_loc_norm and ev_loc_norm != pod_norm and ev_loc_norm not in seen_on_carriage:
                                seen_on_carriage.add(ev_loc_norm)
                                
                                tmode = "Truck"
                                term = str(ev.get("terminal")).lower()
                                if "barge" in term: tmode = "Barge"
                                elif "rail" in term or "train" in term: tmode = "Rail"
                                
                                data["carrier_on_carriage"].append({
                                    "arrival_place": ev.get("location"),
                                    "arrival_date": ev.get("date"),
                                    "transport_mode": tmode
                                })

            # ── POST-PROCESS: fix LADEN/EMPTY vessel names ──────────────────
            _STATE_WORDS = {'LADEN', 'EMPTY', 'RAIL', 'TRUCK', 'BARGE', 'WATERWAY'}
            _LOAD_EVENTS = {'export loaded on vessel', 'loaded on vessel', 'shipped onboard',
                            'loaded', 'departure', 'gate in'}

            def _split_vessel_voyage(raw: str):
                """Split 'MSC ELA NM624R' → ('MSC ELA', 'NM624R').
                Returns (vessel, voyage). If no voyage suffix found, returns (raw, None)."""
                if not raw: return raw, None
                parts = raw.strip().split()
                if len(parts) >= 2:
                    # Voyage: last token that looks like alphanumeric code (3-8 chars)
                    last = parts[-1]
                    if re.match(r'^[A-Z0-9]{3,8}$', last) and re.search(r'\d', last):
                        return ' '.join(parts[:-1]), last
                return raw, None

            def _is_state(v: str) -> bool:
                return (v or '').strip().upper() in _STATE_WORDS

            # Fix loaded_vessel if it's a state indicator
            if _is_state(data.get('loaded_vessel')):
                log.warning("Vision: loaded_vessel='%s' is a state — scanning all_events for real vessel",
                            data.get('loaded_vessel'))
                for ev in data.get('all_events', []):
                    ev_name = (ev.get('event') or '').lower()
                    ev_vessel = (ev.get('vessel') or '').strip()
                    if any(kw in ev_name for kw in _LOAD_EVENTS) and not _is_state(ev_vessel) and ev_vessel:
                        vname, vvoy = _split_vessel_voyage(ev_vessel)
                        data['loaded_vessel'] = vname
                        if vvoy and not data.get('loaded_voyage'):
                            data['loaded_voyage'] = vvoy
                        log.info("Vision: corrected loaded_vessel='%s' voyage='%s' from all_events",
                                 vname, vvoy)
                        break

            # Split combined vessel+voyage if not already split
            for fv, fvoy in [('loaded_vessel', 'loaded_voyage'), ('arrival_vessel', 'arrival_voyage')]:
                raw_v = data.get(fv) or ''
                if raw_v and not _is_state(raw_v):
                    vname, vvoy = _split_vessel_voyage(raw_v)
                    data[fv] = vname
                    if vvoy and not data.get(fvoy):
                        data[fvoy] = vvoy

            # Fix transshipment vessel_in/vessel_out splitting
            for ts in data.get('transshipments', []):
                for vk, vyk in [('vessel_in', 'voyage_in'), ('vessel_out', 'voyage_out')]:
                    raw = (ts.get(vk) or '').strip()
                    if raw and not _is_state(raw):
                        vname, vvoy = _split_vessel_voyage(raw)
                        ts[vk] = vname
                        if vvoy and not ts.get(vyk):
                            ts[vyk] = vvoy
            # ─────────────────────────────────────────────────────────────────

            return data

        except ValueError as ve:
            last_error = str(ve)
            log.warning("Vision attempt %d parse failed: %s", attempt + 1, str(ve)[:200])
            time.sleep(2)
        except Exception as e:
            last_error = str(e)
            log.error("Vision attempt %d error: %s", attempt + 1, e)
            time.sleep(2)

    return {"error": f"Vision extraction failed after 3 attempts: {last_error}"}


# ══════════════════════════════════════════════════════════════════════
#  CORE TRACKING FUNCTIONS
# ══════════════════════════════════════════════════════════════════════
def _try_console_extract(page, carrier_key: str, tracking_number: str,
                         save_dir: str = None) -> dict | None:
    """
    Try console JS extraction → Python normalizer.
    Takes screenshot for records. Zero Gemini calls.
    Returns standard tracking dict on success, None on failure.
    """
    from tracking.console_parser import parse_console, CONSOLE_JS, CONSOLE_CARRIERS
 
    if carrier_key not in CONSOLE_CARRIERS:
        return None
 
    js_code = CONSOLE_JS.get(carrier_key)
    if not js_code:
        return None
 
    try:
        # Take screenshot for records (no Gemini call)
        try:
            screenshot_bytes = page.screenshot(full_page=True, timeout=15000,
                                               animations="disabled")
        except:
            screenshot_bytes = page.screenshot(timeout=10000)
 
        target_dir = save_dir or SCREENSHOTS_DIR
        save_screenshot(screenshot_bytes, tracking_number, "tracking", target_dir)
        log.info("[CONSOLE] Screenshot saved for %s / %s", carrier_key, tracking_number)
 
        # Run console JS to scrape structured data from DOM
        raw_json = page.evaluate(js_code)
 
        if not raw_json:
            log.warning("[CONSOLE] %s JS returned empty for %s", carrier_key, tracking_number)
            return None
 
        log.info("[CONSOLE] %s JS returned %s item(s) for %s",
                 carrier_key,
                 len(raw_json) if isinstance(raw_json, list) else 1,
                 tracking_number)
 
        # ── MSC: also scrape "Shipped To" for on-carriage detection ──
        extra_kwargs = {}
        if carrier_key == "MSC":
            delivery_js = CONSOLE_JS.get("MSC_delivery")
            if delivery_js:
                try:
                    delivery_place = page.evaluate(delivery_js)
                    if delivery_place:
                        log.info("[CONSOLE] MSC Shipped To: '%s'", delivery_place)
                        extra_kwargs["delivery_place"] = delivery_place
                    else:
                        log.info("[CONSOLE] MSC Shipped To: not found on page")
                except Exception as e:
                    log.warning("[CONSOLE] MSC delivery place scrape failed: %s", e)

        # Parse with deterministic Python normalizer
        result = parse_console(carrier_key, raw_json, tracking_number, **extra_kwargs)
 
        if result and "error" not in result:
            log.info("[CONSOLE] %s parse SUCCESS: %s → %s, vessel=%s %s",
                     carrier_key, result.get("pol"), result.get("pod"),
                     result.get("loaded_vessel"), result.get("loaded_voyage"))
            save_result_json(tracking_number, result, save_dir)
            return result
 
        log.warning("[CONSOLE] %s parse returned error/None — will fall back to vision",
                    carrier_key)
        return None
 
    except Exception as e:
        log.warning("[CONSOLE] %s extraction failed: %s — will fall back to vision",
                    carrier_key, e)
        return None
 
# def track_on_page(page: Page, carrier_name: str, tracking_number: str, save_dir: str = None) -> dict:
#     code = find_carrier_code(carrier_name) or carrier_name.upper()
#     carrier_key = CODE_TO_CARRIER_KEY.get(code)
#     if not carrier_key:
#         carrier_key = next((k for k in CARRIERS if k.upper() == carrier_name.upper()), None)
#     if not carrier_key:
#         return {"error": f"Carrier '{carrier_name}' not supported"}

#     url = CARRIERS.get(carrier_key)
#     nav_func = NAV_REGISTRY.get(carrier_key)
#     if not nav_func:
#         return {"error": f"Navigation not implemented for '{carrier_key}'"}

#     tracking_number = (tracking_number or "").strip().upper()

#     for attempt in range(1, 4):
#         try:
#             if carrier_key == "Hapag-Lloyd":
#                 result = hapaglloyd_stealth_search(tracking_number, save_dir=save_dir)
#                 if result and "error" not in result:
#                     save_result_json(tracking_number, result, save_dir); return result
#                 continue
#             if carrier_key == "HMM":
#                 result = hmm_stealth_search(tracking_number, save_dir=save_dir)
#                 if result and "error" not in result:
#                     save_result_json(tracking_number, result, save_dir); return result
#                 continue

#             nav_func(page, tracking_number)
#             RESULT_SELECTORS = {
#                 "MSC":       '[class*="tracking-results"], [class*="shipment-result"]',
#                 "Maersk":    '[class*="tracking-result"], [class*="shipment-details"], [data-test="tracking-result"]',
#                 "ONE":       '.tnt-result-list, .tnt-no-data',
#                 "Yang Ming": '[class*="tracking-result"], table.tracking',
#                 "Evergreen": '#resultTable, .tracking-result',
#                 "OOCL":      '[class*="result"], table[summary*="tracking"]',
#                 "COSCO":     '[class*="tracking"], .result-container',
#                 "ZIM":       '[class*="tracking-result"], .shipment-details',
#             }
#             try:
#                 page.wait_for_selector(
#                     RESULT_SELECTORS.get(carrier_key, "body"),
#                     timeout=25000,
#                     # NO state="visible" — matches old code behavior
#                 )
#             except:
#                 pass
#             page.wait_for_timeout(1500)
#             if page.is_closed(): return {"error": "Browser page closed"}

#             # Resize iframe for COSCO so full_page screenshot captures everything
#             if carrier_key == "COSCO":
#                 try:
#                     page.evaluate('''() => {
#                         const iframe = document.querySelector("#scctCargoTracking") || document.querySelector("iframe");
#                         if (iframe) { iframe.style.height = "3000px"; }
#                     }''')
#                     page.wait_for_timeout(1000)
#                 except:
#                     pass

#             result = extract_with_vision(page, carrier_key, tracking_number, save_dir=save_dir)
#             if "error" not in result:
#                 save_result_json(tracking_number, result, save_dir); return result
#         except Exception as e:
#             if "browser has been closed" in str(e): return {"error": "Browser closed"}
#             log.error("Tracking attempt %d: %s", attempt, e)

#         if attempt < 3:
#             page.wait_for_timeout(5000 * attempt)
#             try: page.goto(url, timeout=30000)
#             except: pass

#     return {"error": "Tracking failed after 3 attempts"}

def track_on_page(page, carrier_name: str, tracking_number: str, save_dir: str = None) -> dict:
    code = find_carrier_code(carrier_name) or carrier_name.upper()
    carrier_key = CODE_TO_CARRIER_KEY.get(code)
    if not carrier_key:
        carrier_key = next((k for k in CARRIERS if k.upper() == carrier_name.upper()), None)
    if not carrier_key:
        return {"error": f"Carrier '{carrier_name}' not supported"}
 
    url = CARRIERS.get(carrier_key)
    nav_func = NAV_REGISTRY.get(carrier_key)
    if not nav_func:
        return {"error": f"Navigation not implemented for '{carrier_key}'"}
 
    tracking_number = (tracking_number or "").strip().upper()
 
    for attempt in range(1, 4):
        try:
            # ── Hapag-Lloyd: stealth bypass ──
            if carrier_key == "Hapag-Lloyd":
                result = hapaglloyd_stealth_search(tracking_number, save_dir=save_dir)
                if result and "error" not in result:
                    save_result_json(tracking_number, result, save_dir)
                    return result
                else:
                    log.warning(f"Hapag-Lloyd stealth bypass failed: {result.get('error', 'Unknown')}. Falling back to standard navigation...")
 
            # ── HMM: stealth bypass ──
            elif carrier_key == "HMM":
                result = hmm_stealth_search(tracking_number, save_dir=save_dir)
                if result and "error" not in result:
                    save_result_json(tracking_number, result, save_dir)
                    return result
                else:
                    log.warning(f"HMM stealth bypass failed: {result.get('error', 'Unknown')}. Falling back to standard navigation...")
 
            # ── All other carriers: navigate normally ──
            nav_func(page, tracking_number)
 
            RESULT_SELECTORS = {
                "MSC":       '[class*="tracking-results"], [class*="shipment-result"]',
                "Maersk":    '[class*="tracking-result"], [class*="shipment-details"], [data-test="tracking-result"]',
                "ONE":       '.tnt-result-list, .tnt-no-data',
                "Yang Ming": '[class*="tracking-result"], table.tracking, table tbody',
                "Evergreen": '#resultTable, .tracking-result',
                "OOCL":      '[class*="result"], table[summary*="tracking"]',
                "COSCO":     '[class*="tracking"], .result-container',
                "ZIM":       '[class*="tracking-result"], .shipment-details',
                "Hapag-Lloyd": '.hal-event, [class*="hal-event__col"], [class*="tracking-result"]',
            }
            try:
                page.wait_for_selector(
                    RESULT_SELECTORS.get(carrier_key, "body"),
                    timeout=25000,
                )
            except:
                pass
            page.wait_for_timeout(1500)
            if page.is_closed():
                return {"error": "Browser page closed"}
 
            # Resize iframe for COSCO
            if carrier_key == "COSCO":
                try:
                    page.evaluate('''() => {
                        const iframe = document.querySelector("#scctCargoTracking") || document.querySelector("iframe");
                        if (iframe) { iframe.style.height = "3000px"; }
                    }''')
                    page.wait_for_timeout(1000)
                except:
                    pass
 
            # ═══════════════════════════════════════════════════════════
            #  TRY CONSOLE EXTRACTION FIRST (no Gemini, pure Python)
            # ═══════════════════════════════════════════════════════════
            console_result = _try_console_extract(page, carrier_key, tracking_number, save_dir)
            if console_result:
                return console_result
 
            # ═══════════════════════════════════════════════════════════
            #  FALLBACK: Vision extraction (Gemini) for unsupported
            #  carriers or when console extraction fails
            # ═══════════════════════════════════════════════════════════
            log.info("[TRACKING] Console not available/failed for %s, falling back to vision",
                     carrier_key)
            result = extract_with_vision(page, carrier_key, tracking_number, save_dir=save_dir)
            if "error" not in result:
                save_result_json(tracking_number, result, save_dir)
                return result
 
        except Exception as e:
            if "browser has been closed" in str(e):
                return {"error": "Browser closed"}
            log.error("Tracking attempt %d: %s", attempt, e)
 
        if attempt < 3:
            page.wait_for_timeout(5000 * attempt)
            try:
                page.goto(url, timeout=30000)
            except:
                pass
 
    return {"error": "Tracking failed after 3 attempts"}
 

def track_shipment_thread_safe(carrier_code: str, container_no: str,
                               folder_to_save: str, log_cb=None) -> dict:
    """Thread-safe entry point. Spawns its own Playwright browser."""
    if log_cb: log_cb(f"[TRACKING] Starting {carrier_code} / {container_no}")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800}, locale="en-US", timezone_id="America/New_York")
        context.add_init_script(STEALTH_SCRIPT)
        page = context.new_page()
        try:
            result = track_on_page(page, carrier_code, container_no, save_dir=folder_to_save)
            if log_cb:
                status = "Done" if "error" not in result else f"Failed: {result['error']}"
                log_cb(f"[TRACKING] {status}: {container_no}")
            return result
        except Exception as e:
            if log_cb: log_cb(f"[TRACKING] Exception: {e}")
            return {"error": str(e)}
        finally:
            browser.close()


def run_tracking_for_folder(folder_name: str, shipments_dir: str, add_log_fn=None) -> dict:
    """Load extraction JSONs, resolve carrier, track primary container."""
    def _log(msg):
        log.info(msg)
        if add_log_fn: add_log_fn("TRACKING", msg)

    folder_path = Path(shipments_dir) / folder_name
    json_path = folder_path / "json"
    tracking_path = folder_path / "tracking"
    tracking_path.mkdir(parents=True, exist_ok=True)

    if not json_path.exists():
        _log(f"{folder_name}: No json/ folder"); return {}

    mbl_data = hbl_data = None
    for jf in json_path.glob("*.json"):
        try:
            with open(jf) as f: d = json.load(f)
            dt = (d.get("document_type") or "").upper()
            if "MASTER" in dt and not mbl_data: mbl_data = d
            elif "HOUSE" in dt and not hbl_data: hbl_data = d
        except: pass

    carrier_raw = (mbl_data or {}).get("carrier_name") or (mbl_data or {}).get("carrier_code")
    if not carrier_raw:
        carrier_raw = (hbl_data or {}).get("carrier_name") or (hbl_data or {}).get("carrier_code")

    if not carrier_raw:
        _log(f"{folder_name}: No carrier found in MBL or HBL"); return {}

    carrier_code = find_carrier_code(carrier_raw)
    if not carrier_code:
        _log(f"{folder_name}: Cannot map carrier '{carrier_raw}'"); return {}

    _log(f"{folder_name}: Carrier → '{carrier_code}' (from '{carrier_raw}')")

    containers = []
    source = hbl_data or mbl_data
    if source:
        for c in source.get("containers", []):
            cno = (c.get("container_no") or "").strip().upper()
            if cno and re.match(r'^[A-Z]{4}\d{6,7}$', cno):
                containers.append(cno)

    if not containers:
        _log(f"{folder_name}: No valid containers"); return {}

    primary = containers[0]
    
    # Use MBL instead of Container for Evergreen and COSCO tracking
    if carrier_code in ["EVERGREEN", "COSCO"]:
        mbl_source = mbl_data or {}
        mbl_no = (mbl_source.get("reference_number") or mbl_source.get("bl_no") or mbl_source.get("master_bl_no") or mbl_source.get("mbl_number") or "").strip()
        if mbl_no:
            primary = mbl_no
            _log(f"{folder_name}: Using MBL {primary} instead of Container for {carrier_code} tracking")

    _log(f"{folder_name}: Tracking {primary}")

    results = {}
    try:
        result = track_shipment_thread_safe(carrier_code, primary, str(tracking_path), _log)
        results[primary] = result
    except Exception as e:
        _log(f"{folder_name}: {primary} exception: {e}")
        results[primary] = {"error": str(e)}

    return results