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

import os
import re
import json
import time
import logging
import threading

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from playwright.sync_api import sync_playwright, Page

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
    "Hapag-Lloyd": "https://www.hapag-lloyd.com/en/online-business/track/track-by-container-solution.html",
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
    if re.match(r'^[A-Z]{4}\d{7}$', number):
        return "container"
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
    try: page.goto(CARRIERS["COSCO"], wait_until="networkidle", timeout=60000)
    except: pass
    try: page.get_by_role("button", name="Allow All").click(timeout=8000)
    except: pass
    frame = page.frame_locator("#scctCargoTracking")
    try:
        if detect_number_type(number) == "bl":
            frame.get_by_text("Booking No.").click()
        else:
            frame.get_by_text("Container No.").click()
        inp = frame.get_by_role("textbox"); inp.fill(number)
        frame.get_by_role("button", name="Search").click()
    except: pass
    page.wait_for_timeout(8000)


def hapaglloyd_navigate(page: Page, number: str):
    try: page.goto(CARRIERS["Hapag-Lloyd"], wait_until="domcontentloaded", timeout=60000)
    except: pass
    page.wait_for_timeout(3000)
    try: page.locator('button:has-text("Confirm my choices"), button:has-text("Accept all")').first.click(timeout=5000)
    except: pass
    try:
        tab = page.locator('span:has-text("by Container")').first
        if tab.is_visible(timeout=3000): tab.click(); page.wait_for_timeout(1500)
    except: pass
    try:
        inp = page.locator('input[maxlength="13"]').first
        if inp.is_visible(timeout=5000):
            inp.click(); inp.fill(number); page.wait_for_timeout(500)
            page.locator('button:has-text("Find"), button:has-text("Track")').first.click()
            page.wait_for_timeout(8000)
        else:
            page.locator('input[type="text"]:visible').first.fill(number)
            page.keyboard.press("Enter"); page.wait_for_timeout(8000)
    except: pass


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
            final_result = extract_with_vision(page, "HMM", tracking_number, save_dir=save_dir)
        except Exception as e:
            final_result = {"error": str(e)}

    def _run():
        nonlocal final_result
        try:
            chrome = cfg.BROWSER_CHROME_PATH
            StealthyFetcher.fetch(
                CARRIERS["HMM"], headless=False, solve_cloudflare=True,
                executable_path=chrome, block_webrtc=True, hide_canvas=True,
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

            # ── Cookie consent ──
            for sel in [
                'button:has-text("Confirm my choices")',
                'button:has-text("Accept all")',
                'button:has-text("I agree")',
            ]:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible():
                        btn.click()
                        time.sleep(1.5)
                        break
                except:
                    pass

            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except:
                pass
            time.sleep(3)

            # ── Switch to "by Container" tab ──
            tab = page.locator(
                'span.bs-sidebar-nav__sublink-label:has-text("by Container")'
            ).first
            tab.wait_for(state="visible", timeout=10000)
            tab.click()
            time.sleep(1.5)

            # ── Fill container number ──
            inp = page.locator('input.hal-olb-input[maxlength="13"]').first
            inp.wait_for(state="visible", timeout=15000)
            inp.click()
            time.sleep(0.3)
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            inp.fill(tracking_number)
            time.sleep(0.5)

            page.locator('button.hal-button--primary:has-text("Find")').first.click()

            # ── Wait for tracking results to fully render ──
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except:
                pass

            # Wait for table or result indicator
            result_appeared = False
            for _ in range(15):
                has_table  = page.locator("table").count() > 0
                has_result = False
                try:
                    has_result = page.locator(
                        '.hal-table, .hal-tracking-result, [class*="tracking"]'
                    ).is_visible(timeout=500)
                except:
                    pass
                if has_table or has_result:
                    result_appeared = True
                    break
                time.sleep(1)

            if not result_appeared:
                time.sleep(5)  # hard fallback wait

            time.sleep(3)  # let JS finish rendering events table

            # ── Screenshot + Vision extraction for container tracking ──
            final_result = extract_with_vision(
                page, "Hapag-Lloyd", tracking_number, save_dir=save_dir
            )

            if "error" in final_result:
                log.warning("Hapag-Lloyd: Vision extraction failed: %s", final_result["error"])
                return

            # ── Vessel Tracker: get terminal info ──
            arrival_place = final_result.get("pod") or ""
            vessel_name   = final_result.get("arrival_vessel") or ""

            if not (arrival_place and vessel_name):
                log.info("Hapag-Lloyd: No POD/vessel for terminal lookup — skipping.")
                return

            log.info("Hapag-Lloyd: Opening Vessel Tracker for '%s' → '%s'",
                     vessel_name, arrival_place)

            try:
                # Navigate to Vessel Tracker sub-tab
                vtab = page.locator(
                    'span.bs-sidebar-nav__sublink-label:has-text("Vessel Tracker")'
                ).first
                vtab.wait_for(state="visible", timeout=8000)
                vtab.click()
                time.sleep(4)

                # Find vessel input
                vinput = None
                for sel in [
                    'input.inputCombo.sizeGiganticCombo',
                    'input.inputCombo',
                    'div.x-form-field-wrap input[type="text"]',
                ]:
                    try:
                        loc = page.locator(sel).first
                        loc.wait_for(state="visible", timeout=5000)
                        vinput = loc
                        break
                    except:
                        continue

                if not vinput:
                    log.warning("Hapag-Lloyd: Vessel input not found — skipping terminal.")
                    return

                vinput.click()
                time.sleep(0.3)
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                vinput.type(vessel_name, delay=80)
                time.sleep(2)

                # Pick from autocomplete
                try:
                    page.locator(
                        f'.x-combo-list-item:has-text("{vessel_name}")'
                    ).first.click()
                    time.sleep(1)
                except:
                    try:
                        page.get_by_text(vessel_name, exact=False).first.click()
                    except:
                        vinput.press("Enter")
                time.sleep(1)

                # Click Find on vessel tracker
                try:
                    page.locator('button.hal-button--primary:has-text("Find")').first.click()
                except:
                    page.locator('button:has-text("Find")').first.click()

                # ── Wait for vessel schedule table to load ──
                time.sleep(3)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except:
                    pass

                # Poll until the vessel schedule table appears
                schedule_ready = False
                for _ in range(12):
                    if page.locator("table").count() > 0:
                        schedule_ready = True
                        break
                    time.sleep(1)

                if not schedule_ready:
                    time.sleep(5)
                time.sleep(2)  # let rows render fully

                # ── Find arrival place row and click Terminal ──
                ap_upper = arrival_place.strip().upper()
                cells = page.locator(f'td:has-text("{ap_upper}")')

                if cells.count() > 0:
                    cells.first.scroll_into_view_if_needed()
                    cells.first.click()
                    time.sleep(1.5)
                else:
                    log.warning(
                        "Hapag-Lloyd: Arrival place '%s' not found in vessel schedule.", ap_upper
                    )

                terminal_clicked = False
                for sel in [
                    'button:has-text("Terminal")',
                    'span.x-btn-text:has-text("Terminal")',
                ]:
                    try:
                        btn = page.locator(sel).first
                        btn.wait_for(state="visible", timeout=4000)
                        btn.click()
                        terminal_clicked = True
                        time.sleep(4)  # wait for terminal popup/table to render
                        break
                    except:
                        continue

                if not terminal_clicked:
                    log.warning("Hapag-Lloyd: Terminal button not found.")
                    return

                # ── Screenshot after terminal table is visible ──
                terminal_table_ready = False
                for _ in range(10):
                    if page.locator("table[id*='schedules_vessel_tracing']").count() > 0:
                        terminal_table_ready = True
                        break
                    time.sleep(1)
                if not terminal_table_ready:
                    time.sleep(3)

                save_screenshot(
                    page.screenshot(full_page=True),
                    tracking_number + "_terminal",
                    "vessel_terminal",
                    save_dir,
                )

                # ── Extract terminal + ETA from the schedules table ──
                
                try:
                    tables = page.locator("table[id*='schedules_vessel_tracing']")
                    tc = tables.count()
                    if tc > 0:
                        spans = tables.nth(tc - 1).locator(
                            "tbody > tr > td > span.nonEditableContent"
                        )
                        sc = spans.count()
                        if sc >= 2:
                            final_result["pod_terminal"] = spans.nth(0).inner_text().strip()
                            tdate = spans.nth(1).inner_text().strip()
                            m = re.match(r'(\d{4})-(\d{2})-(\d{2})', tdate)
                            if m:
                                tdate = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                            if re.match(r'\d{2}-\d{2}-\d{4}', tdate):
                                final_result["eta"] = tdate
                            log.info(
                                "Hapag-Lloyd: terminal='%s' eta='%s'",
                                final_result.get("pod_terminal"), final_result.get("eta"),
                            )
                except Exception as e:
                    log.warning("Hapag-Lloyd: Terminal extraction error: %s", e)

                # ── Screenshot AFTER terminal data is extracted ──
                save_screenshot(
                    page.screenshot(full_page=True),
                    tracking_number + "_terminal",
                    "vessel_terminal",
                    save_dir,
                )

            except Exception as e:
                log.warning("Hapag-Lloyd: Vessel tracker section failed: %s", e)

        except Exception as e:
            final_result = {"error": str(e)}
            log.error("Hapag-Lloyd stealth_action failed: %s", e)

    def _run():
        nonlocal final_result
        try:
            chrome = cfg.BROWSER_CHROME_PATH
            StealthyFetcher.fetch(
                CARRIERS["Hapag-Lloyd"],
                headless=False,
                solve_cloudflare=True,
                browser_type="chromium",
                executable_path=chrome,
                block_webrtc=True,
                hide_canvas=True,
                network_idle=True,
                google_search=True,
                wait=3,
                page_action=stealth_action,
            )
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
    vtab = page.locator('span.bs-sidebar-nav__sublink-label:has-text("Vessel Tracker")').first
    vtab.wait_for(state="visible", timeout=8000); vtab.click(); time.sleep(4)

    vinput = None
    for sel in ['input.inputCombo.sizeGiganticCombo', 'input.inputCombo',
                'div.x-form-field-wrap input[type="text"]']:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=5000); vinput = loc; break
        except: continue
    if not vinput: return

    vinput.click(); time.sleep(0.3)
    page.keyboard.press("Control+A"); page.keyboard.press("Delete")
    vinput.type(vessel_name, delay=80); time.sleep(2)

    try:
        page.locator(f'.x-combo-list-item:has-text("{vessel_name}")').first.click(); time.sleep(1)
    except:
        try: page.get_by_text(vessel_name, exact=False).first.click()
        except: vinput.press("Enter")
    time.sleep(1)

    try: page.locator('button.hal-button--primary:has-text("Find")').first.click()
    except: page.locator('button:has-text("Find")').first.click()
    time.sleep(8)

    # Find arrival place row and click Terminal
    ap_upper = arrival_place.strip().upper()
    cells = page.locator(f'td:has-text("{ap_upper}")')
    if cells.count() > 0:
        cells.first.scroll_into_view_if_needed(); cells.first.click(); time.sleep(1.5)

    terminal_clicked = False
    for sel in ['button:has-text("Terminal")', 'span.x-btn-text:has-text("Terminal")']:
        try:
            btn = page.locator(sel).first
            btn.wait_for(state="visible", timeout=4000); btn.click()
            terminal_clicked = True; time.sleep(4); break
        except: continue

    if terminal_clicked:
        try:
            tables = page.locator("table[id*='schedules_vessel_tracing']")
            tc = tables.count()
            if tc > 0:
                spans = tables.nth(tc - 1).locator("tbody > tr > td > span.nonEditableContent")
                sc = spans.count()
                if sc >= 2:
                    final_result["pod_terminal"] = spans.nth(0).inner_text().strip()
                    tdate = spans.nth(1).inner_text().strip()
                    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', tdate)
                    if m:
                        tdate = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                    if re.match(r'\d{2}-\d{2}-\d{4}', tdate):
                        final_result["eta"] = tdate
        except Exception as e:
            log.warning("Terminal extraction error: %s", e)

    save_screenshot(page.screenshot(full_page=True),
                    tracking_number + "_terminal", "vessel_terminal", save_dir)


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


# ══════════════════════════════════════════════════════════════════════
#  VISION EXTRACTION (with retries + robust parsing)
# ══════════════════════════════════════════════════════════════════════

VISION_PROMPT = """You are a logistics data extraction AI. Analyze this container tracking screenshot and extract structured shipment data.

IMPORTANT RULES:

1. PORT OF LOADING (POL): Find where the container was FIRST loaded onto a vessel.
   - Look for events like "Export Loaded on Vessel", "Loaded", "Shipped Onboard", "Departure"
   - The PORT on that row = POL
   - The DATE on that row = ETD
   - The VESSEL on that row = loaded_vessel. Separate vessel name and voyage number.
   - The VOYAGE NUMBER on that row = loaded_voyage

2. PORT OF DISCHARGE (POD): Find the FINAL OCEAN destination port.
   - Ignore inland delivery legs that use "Waterway", "Barge", "Truck", or "Rail".
   - Look for the last "Estimated Time of Arrival", "Arrival", or "Discharged" event at an OCEAN PORT.
   - The PORT on that row = POD
   - The DATE on that row = ETA
   - The VESSEL on that row = arrival_vessel. Separate vessel and voyage. Ensure the vessel name is the OCEAN vessel (e.g. "MSC MUGE", not "Waterway").
   - The VOYAGE NUMBER on that row = arrival_voyage

3. CARRIER ON-CARRIAGE (INLAND TRACKING):
   - If there are inland delivery legs ("Waterway", "Truck", "Rail") occurring AFTER the final ocean POD arrival, capture them in the carrier_on_carriage array.
   - Extract the arrival_place (e.g. KAMPEN) and arrival_date.

3. TRANSSHIPMENT DETECTION (CRITICAL):
   Compare loaded_vessel and arrival_vessel.
   - If loaded_vessel == arrival_vessel → direct = true, transshipments = []
   - If loaded_vessel != arrival_vessel → direct = false, AND you MUST populate transshipments.

   HOW TO FIND TRANSSHIPMENT DATA:
   Scan all_events between the POL loading event and the POD arrival event.
   Any port that is NOT the POL and NOT the POD is a transshipment port.

   For EACH transshipment port, look for TWO types of events at that port:
     a) ARRIVAL event ("Discharged", "Arrival", "Unloaded") → this gives the transshipment ETA
     b) DEPARTURE event ("Loaded", "Departure", "Shipped") → this gives the transshipment ETD

   Extract for each transshipment stop:
     - port: Full port name (e.g. "Antwerp, Belgium")
     - terminal: Terminal name if visible, otherwise null
     - eta: Date the container ARRIVED at this transshipment port (from discharge/arrival event)
     - etd: Date the container DEPARTED from this transshipment port (from loaded/departure event)
     - vessel_in: The vessel that BROUGHT the container TO this port (= the previous leg's vessel)
     - vessel_out: The vessel that TAKES the container FROM this port (= the next leg's vessel)
     - voyage_in: Voyage number of vessel_in, or null
     - voyage_out: Voyage number of vessel_out, or null

   RULE: If loaded_vessel != arrival_vessel but transshipments array is empty,
   you have MISSED the transshipment port. Go back and scan all_events again.
   There MUST be at least one intermediate port where the vessel changed.

   RULE: If transshipments has entries but all eta/etd are null → scan all_events for dates at those ports.

   RULE: If only one date is visible for a transshipment port, use it for
   whichever event it corresponds to (eta or etd) and set the other to null.

   RULE (CHINESE PORTS): If a transshipment port is a Chinese harbour like "Shanghai", "Ningbo", "Qingdao", "Yantian", "Xiamen", "Shekou", etc., append " pt" to the port name (e.g., return "Shanghai pt" or "Ningbo pt").

   RULE (COSCO): If tracking a COSCO shipment, specifically focus on the "Schedule Detail" and "Booking information" sections to extract the terminal, ETA, and ETD.

5. STATUS: "Delivered", "Discharged", "In Transit", "Loaded", or "Booked"

6. ALL EVENTS: Extract EVERY row from the tracking table as all_events, oldest first.
   Each event must have: date, location, event, vessel, voyage, terminal.
   These events are the SOURCE for all other fields. Extract them FIRST,
   then derive POL, POD, transshipments, and carrier_on_carriage from them.

CRITICAL DATE FORMAT: ALL DATES must be returned strictly in DD-MM-YYYY format (e.g., 01-06-2026).

Return ONLY valid JSON (no markdown, no code fences):
{
  "carrier": "Carrier Name",
  "tracking_number": "Container/BL Number",
  "status": "In Transit",
  "container_type": "20' DRY VAN or null",
  "pol": "Port of Loading name",
  "pol_terminal": "Terminal at POL or null",
  "etd": "DD-MM-YYYY",
  "loaded_vessel": "Vessel name at loading",
  "loaded_voyage": "Voyage number at loading or null",
  "pod": "Port of Discharge name",
  "pod_terminal": "Terminal at POD or null",
  "eta": "DD-MM-YYYY",
  "arrival_vessel": "Vessel name for arrival",
  "arrival_voyage": "Voyage number for arrival or null",
  "direct": true or false,
  "transshipments": [
    {
      "port": "Transshipment port name",
      "terminal": "Terminal name or null",
      "eta": "DD-MM-YYYY or null",
      "etd": "DD-MM-YYYY or null",
      "vessel_in": "Vessel that arrived here",
      "vessel_out": "Vessel that departed here",
      "voyage_in": "Voyage of vessel_in or null",
      "voyage_out": "Voyage of vessel_out or null"
    }
  ],
  "carrier_on_carriage": [
    {
      "arrival_place": "Inland arrival place",
      "arrival_date": "DD-MM-YYYY"
    }
  ],
  "all_events": [
    {"date": "DD-MM-YYYY", "location": "Port name", "event": "Event description", "vessel": "Vessel name", "voyage": "Voyage number", "terminal": "Terminal name"}
  ]
}

VALIDATION BEFORE RETURNING:
- If loaded_vessel != arrival_vessel AND transshipments is empty → ERROR. Find the transshipment port.
- If transshipments has entries but all eta/etd are null → scan all_events for dates at those ports.
- Dates should be strictly DD-MM-YYYY format.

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

    screenshot_bytes = page.screenshot(full_page=True)
    target_dir = save_dir or SCREENSHOTS_DIR
    save_screenshot(screenshot_bytes, number, "tracking", target_dir)

    last_error = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=cfg.GEMINI_MODEL_VISION,
                contents=[
                    types.Part.from_bytes(data=screenshot_bytes, mime_type="image/png"),
                    VISION_PROMPT,
                ],
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    max_output_tokens=cfg.GEMINI_MAX_VISION_TOKENS,
                    response_mime_type="application/json",
                ),
            )
            raw = response.text.strip() if response else ""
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

            for f in ["status", "pol", "pod", "eta", "etd", "loaded_vessel",
                      "arrival_vessel", "container_type", "pol_terminal", "pod_terminal",
                      "loaded_voyage", "arrival_voyage"]:
                data.setdefault(f, None)
            for f in ["transshipments", "all_events", "carrier_on_carriage"]:
                data.setdefault(f, [])
            if data.get("direct") is None:
                data["direct"] = len(data.get("transshipments", [])) == 0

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

def track_on_page(page: Page, carrier_name: str, tracking_number: str, save_dir: str = None) -> dict:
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
            if carrier_key == "Hapag-Lloyd":
                result = hapaglloyd_stealth_search(tracking_number, save_dir=save_dir)
                if result and "error" not in result:
                    save_result_json(tracking_number, result, save_dir); return result
                continue
            if carrier_key == "HMM":
                result = hmm_stealth_search(tracking_number, save_dir=save_dir)
                if result and "error" not in result:
                    save_result_json(tracking_number, result, save_dir); return result
                continue

            nav_func(page, tracking_number)
            RESULT_SELECTORS = {
                "MSC":       '[class*="tracking-results"], [class*="shipment-result"]',
                "Maersk":    '[class*="tracking-result"], [class*="shipment-details"], [data-test="tracking-result"]',
                "ONE":       '.tnt-result-list, .tnt-no-data',
                "Yang Ming": '[class*="tracking-result"], table.tracking',
                "Evergreen": '#resultTable, .tracking-result',
                "OOCL":      '[class*="result"], table[summary*="tracking"]',
                "COSCO":     '[class*="tracking"], .result-container',
                "ZIM":       '[class*="tracking-result"], .shipment-details',
            }
            try:
                page.wait_for_selector(
                    RESULT_SELECTORS.get(carrier_key, "body"),
                    timeout=25000,
                    # NO state="visible" — matches old code behavior
                )
            except:
                pass# proceed anyway, screenshot whatever is there
            page.wait_for_timeout(1500)
            if page.is_closed(): return {"error": "Browser page closed"}

            result = extract_with_vision(page, carrier_key, tracking_number, save_dir=save_dir)
            if "error" not in result:
                save_result_json(tracking_number, result, save_dir); return result
        except Exception as e:
            if "browser has been closed" in str(e): return {"error": "Browser closed"}
            log.error("Tracking attempt %d: %s", attempt, e)

        if attempt < 3:
            page.wait_for_timeout(5000 * attempt)
            try: page.goto(url, timeout=30000)
            except: pass

    return {"error": "Tracking failed after 3 attempts"}

# import os
# from playwright.sync_api import sync_playwright

# def track_shipment_thread_safe(carrier_code: str, container_no: str, folder_to_save: str, log_cb=None) -> dict:
#     # Set the path to where you want the browser to save cookies and session data
#     # It will create this folder automatically if it doesn't exist
#     profile_dir = r"C:\Temp\Jordex_Playwright_Profile"
    
#     # Standard installation path for real Google Chrome on Windows
#     chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

#     with sync_playwright() as p:
#         # Switch from launch() to launch_persistent_context()
#         context = p.chromium.launch_persistent_context(
#             user_data_dir=profile_dir,
#             executable_path=chrome_path,  # Forces Playwright to use real Chrome instead of Chromium
#             headless=False,               # Must be False for bot-heavy sites like Maersk
#             args=[
#                 "--disable-blink-features=AutomationControlled", 
#                 "--no-sandbox"
#             ],
#             user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
#                         "AppleWebKit/537.36 (KHTML, like Gecko) "
#                         "Chrome/124.0.0.0 Safari/537.36"),
#             viewport={"width": 1280, "height": 800},
#             locale="en-US", 
#             timezone_id="America/New_York"
#         )
        
#         # Add your stealth script
#         context.add_init_script(STEALTH_SCRIPT)
        
#         # When using persistent context, it usually opens a blank page automatically
#         page = context.pages[0] if context.pages else context.new_page()
        
#         try:
#             # Your existing tracking logic goes here
#             result = track_on_page(page, carrier_code, container_no, save_dir=folder_to_save)
#             return result
#         except Exception as e:
#             return {"error": str(e)}
#         finally:
#             context.close()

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
        _log(f"{folder_name}: No MBL carrier"); return {}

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
        mbl_no = (mbl_data.get("reference_number") or mbl_data.get("bl_no") or mbl_data.get("master_bl_no") or mbl_data.get("mbl_number") or "").strip()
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