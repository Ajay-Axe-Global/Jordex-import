"""
jordex/helpers.py — DOM interaction primitives and data normalization
=====================================================================
Low-level helpers for reading/writing Jordex form fields.
All functions take a Playwright Page as first argument.

Also contains all data normalization and mapping constants used
across tab modules.

Usage:
    from jordex.helpers import (
        read_by_id, fill_text_by_id, fill_dropdown_by_label,
        fill_search_select, pick_dropdown_option, fill_text_by_label_dom,
        norm, values_match, is_empty_value, field_status,
        strip_units, normalize_pkg_type, normalize_container_type,
        BL_TYPE_MAP, PACKAGE_TYPE_MAP, CONTAINER_TYPE_MAP,
    )
"""

import re
from playwright.sync_api import Page

from config import get_logger

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  NORMALIZATION HELPERS
# ══════════════════════════════════════════════════════════════════════

def norm(val: str) -> str:
    if not val: return ""
    return val.strip().upper().replace("\u2019", "").replace("'", "").replace("-", "").replace(" ", "")


def values_match(existing: str, expected: str) -> bool:
    if not expected: return True
    if not existing: return False
    return norm(existing) == norm(expected)


def prefix_match(existing: str, expected: str) -> bool:
    if not expected: return True
    if not existing: return False
    return norm(existing).startswith(norm(expected))


def is_empty_value(val) -> bool:
    if val is None: return True
    return str(val).strip().upper() in ("", "NONE", "NULL", "N/A", "--")


def field_status(existing: str, expected: str, is_goods: bool = False, is_num: bool = False) -> str:
    """Returns 'MATCH', 'ADDED', or 'UPDATED'."""
    if not expected: return "MATCH"
    ext = str(existing or "").strip().upper()
    exp = str(expected or "").strip().upper()

    if is_goods:
        return "MATCH" if ext[:20] == exp[:20] else "UPDATED"

    if is_num:
        def _to_f(v):
            cleaned = re.sub(r"[^\d.]", "", str(v).replace(",", ""))
            try: return float(cleaned)
            except: return None
        v_ext, v_exp = _to_f(ext), _to_f(exp)
        if v_ext is not None and v_exp is not None:
            if abs(v_ext - v_exp) <= max(v_exp * 0.01, 0.5):
                return "MATCH"

    if ext == exp: return "MATCH"
    if not ext or ext in ("-", "--"): return "ADDED"
    return "UPDATED"


def strip_units(val: str) -> str:
    if not val or str(val).strip() in ("", "--", "\u2014"): return "0"
    return re.sub(r"[^\d.]", "", str(val).strip().replace(",", "")) or "0"


def norm_name(val: str) -> str:
    if not val: return ""
    return re.sub(r'[^A-Z0-9]', '', val.upper())


# ══════════════════════════════════════════════════════════════════════
#  MAPPINGS
# ══════════════════════════════════════════════════════════════════════

BL_TYPE_MAP = {
    "ORIGINAL": "Original",
    "SEA WAYBILL": "Sea Waybill",
    "WAYBILL": "Sea Waybill",
    "NON NEGOTIABLE": "Sea Waybill",
}

JORDEX_PKG_TYPES = [
    "Bag", "Bale compressed", "Bale non-compressed", "Barrel", "Basket",
    "Bin", "Bobbin", "Box", "Bucket", "Bulk container", "Bundle", "Cage",
    "Can cylindrical", "Can rectangular", "Carboy non protected",
    "Carboy protected", "Carton", "Case", "Cask", "Chest", "Coil", "Colli",
    "Cone", "Container", "Crate", "Cylinder", "Drum", "Flask", "Frame",
    "Hamper", "Hogshead", "Intermediate bulk container", "Jar", "Jug",
    "Keg", "Liftvan", "Package", "Pail", "Pallet", "Pieces", "Rack",
    "Reel", "Roll", "Sack", "Set", "Sheet", "Skid", "Spool",
    "Tank cylindrical", "Tank rectangular", "Tray", "Trunk", "Tub",
    "Tubc", "Unit", "Unpacked", "Van pack",
]

PACKAGE_TYPE_MAP = {
    "PKG": "Package", "PKGS": "Package", "PK": "Package",
    "PACKAGE": "Package", "PACKAGES": "Package",
    "CTN": "Carton", "CTNS": "Carton", "CARTONS": "Carton", "CARTON": "Carton", "CARTON(S)": "Carton",
    "PLT": "Pallet", "PLTS": "Pallet", "PALLETS": "Pallet", "PALLET": "Pallet",
    "BOX": "Box", "BOXES": "Box",
    "CRT": "Crate", "CRATES": "Crate", "CRATE": "Crate",
    "DRM": "Drum", "DRUMS": "Drum", "DRUM": "Drum",
    "BAG": "Bag", "BAGS": "Bag", "FLASHBAG": "Bag", "FLASH BAG": "Bag",
    "SKD": "Skid", "SKIDS": "Skid", "SKID": "Skid",
    "UNT": "Unit", "UNITS": "Unit", "UNIT": "Unit",
    "PCS": "Pieces", "PIECES": "Pieces", "PIECE": "Pieces",
    "ROLL": "Roll", "ROLLS": "Roll",
    "BUNDLE": "Bundle", "BUNDLES": "Bundle", "BDL": "Bundle",
    "SET": "Set", "SETS": "Set",
    "COIL": "Coil", "COILS": "Coil",
    "SACK": "Sack", "SACKS": "Sack",
    "BARREL": "Barrel", "BARRELS": "Barrel", "BRL": "Barrel",
    "REEL": "Reel", "REELS": "Reel",
    "CASE": "Case", "CASES": "Case", "CS": "Case",
    "PAIL": "Pail", "PAILS": "Pail",
    "TRAY": "Tray", "TRAYS": "Tray",
    "BALE": "Bale compressed", "BALES": "Bale compressed", "BCL": "Bale compressed",
    "IBC": "Intermediate bulk container",
    "TNK": "Tank cylindrical",
    "CONTAINER": "Container", "CONTAINERS": "Container",
    "COLLI": "Colli",
}

CONTAINER_TYPE_MAP = {
    "20GP": "20' container - 22G0", "20G0": "20' container - 22G0", "20G1": "20' container - 22G0",
    "40GP": "40' container - 42G0", "40G0": "40' container - 42G0", "40G1": "40' container - 42G0",
    "40HC": "40' high cube - 45G0", "40H0": "40' high cube - 45G0", "40HQ": "40' high cube - 45G0",
    "45HC": "45' High Cube",
    "20RF": "20' Reefer", "40RF": "40' Reefer", "40RH": "40' Reefer High Cube",
    "20OT": "20' Open Top", "40OT": "40' Open Top",
    "20FR": "20' Flat Rack", "40FR": "40' Flat Rack",
}


def normalize_pkg_type(raw_val: str) -> str:
    if not raw_val: return "Package"
    v = str(raw_val).strip().upper()
    if v in PACKAGE_TYPE_MAP: return PACKAGE_TYPE_MAP[v]
    for jtype in JORDEX_PKG_TYPES:
        if jtype.upper() == v: return jtype
    for jtype in JORDEX_PKG_TYPES:
        if v in jtype.upper() or jtype.upper() in v: return jtype
    return "Package"


def normalize_container_type(raw_val: str) -> str:
    if not raw_val: return ""
    v = str(raw_val).upper().strip()
    # Strip non-alphanumeric
    v = re.sub(r'[^A-Z0-9]', '', v)
    # Strip leading counts like 1X, 2X
    v = re.sub(r'^[1-9]X', '', v)
    v = re.sub(r'X96', '', v)
    
    if "HQ" in v: v = v.replace("HQ", "HC")
    if "HIGHCUBE" in v: v = v.replace("HIGHCUBE", "HC")
    if "GENERALPURPOSE" in v: v = v.replace("GENERALPURPOSE", "GP")
    
    if v in CONTAINER_TYPE_MAP: return CONTAINER_TYPE_MAP[v]
    
    # Fallback heuristics
    if v.startswith("20"):
        if "RF" in v or "REEFER" in v: return "20' Reefer"
        if "OT" in v: return "20' Open Top"
        if "FR" in v: return "20' Flat Rack"
        return "20' container - 22G0"
    if v.startswith("40"):
        if "RF" in v or "REEFER" in v: return "40' Reefer"
        if "OT" in v: return "40' Open Top"
        if "FR" in v: return "40' Flat Rack"
        if "HC" in v or "H0" in v or "HQ" in v: return "40' high cube - 45G0"
        return "40' container - 42G0"
    return v


# ══════════════════════════════════════════════════════════════════════
#  DOM READ HELPERS
# ══════════════════════════════════════════════════════════════════════

def read_by_id(page: Page, el_id: str) -> str:
    try:
        el = page.locator(f"#{el_id}").first
        if el.is_visible(timeout=2000):
            return (el.input_value(timeout=1000) or "").strip()
    except: pass
    return ""


# ══════════════════════════════════════════════════════════════════════
#  DOM FILL HELPERS
# ══════════════════════════════════════════════════════════════════════

def fill_text_by_id(page: Page, el_id: str, value: str) -> bool:
    if is_empty_value(value): return False
    try:
        inp = page.locator(f"#{el_id}").first
        if not inp.is_visible(timeout=3000): return False
        if inp.get_attribute("readonly") is not None: return False
        inp.click(); inp.fill(""); inp.fill(value)
        page.wait_for_timeout(300); return True
    except Exception as e:
        log.warning("fill_text_by_id #%s failed: %s", el_id, e)
        return False


def pick_dropdown_option(page: Page, value: str) -> bool:
    """Pick option from the currently OPEN dropdown only.
    Waits up to 2s for dropdown to render (fixes popup-context timing)."""
    val_lower = value.strip().lower()

    # Wait for at least one visible dropdown to appear
    for _wait in range(4):
        has_dropdown = page.evaluate("""() => {
            return [...document.querySelectorAll('.el-select-dropdown')]
                .some(d => d.offsetParent !== null);
        }""")
        if has_dropdown:
            break
        page.wait_for_timeout(500)

    clicked = page.evaluate("""(valLower) => {
        const dropdowns = [...document.querySelectorAll('.el-select-dropdown')]
            .filter(d => d.offsetParent !== null);
        if (!dropdowns.length) return false;
        const active = dropdowns[dropdowns.length - 1];
        const items = [...active.querySelectorAll('.el-select-dropdown__item')];
        for (const item of items) {
            const t = (item.querySelector('span') || item).textContent.trim().toLowerCase();
            if (t === valLower) { item.click(); return true; }
        }
        for (const item of items) {
            const t = (item.querySelector('span') || item).textContent.trim().toLowerCase();
            if (t.includes(valLower)) { item.click(); return true; }
        }
        return false;
    }""", val_lower)
    page.wait_for_timeout(500)
    return bool(clicked)


def fill_dropdown_by_id(page: Page, el_id: str, value: str) -> bool:
    if is_empty_value(value): return False
    try:
        inp = page.locator(f"#{el_id}").first
        if not inp.is_visible(timeout=3000): return False
        inp.click(); page.wait_for_timeout(800)
        return pick_dropdown_option(page, value)
    except Exception as e:
        log.warning("fill_dropdown_by_id #%s failed: %s", el_id, e)
        return False


def fill_dropdown_by_label(page: Page, label_text: str, value: str) -> bool:
    """Find readonly dropdown by label text (startsWith match) and pick value."""
    if is_empty_value(value): return False
    try:
        clicked = page.evaluate("""([labelText]) => {
            const target = labelText.toUpperCase().trim();
            for (const label of document.querySelectorAll('.el-form-item__label')) {
                const txt = label.textContent.trim().toUpperCase();
                if (txt === target || txt.startsWith(target)) {
                    const item = label.closest('.el-form-item');
                    if (!item) continue;
                    const inp = item.querySelector('input.el-input__inner[readonly]');
                    if (inp) { inp.click(); return true; }
                }
            }
            return false;
        }""", [label_text])
        if not clicked: return False
        page.wait_for_timeout(800)
        return pick_dropdown_option(page, value)
    except Exception as e:
        log.warning("fill_dropdown_by_label '%s' failed: %s", label_text, e)
        return False


def fill_search_select(page: Page, el_id: str, value: str) -> bool:
    """Fill a search-select (e.g. #carrier) by typing then picking autocomplete."""
    if is_empty_value(value): return False
    try:
        inp = page.locator(f"#{el_id}").first
        if not inp.is_visible(timeout=3000): return False
        inp.click(); page.wait_for_timeout(500)
        inp.click(click_count=3)
        page.keyboard.press("Control+A"); page.keyboard.press("Delete")
        page.wait_for_timeout(300)

        search = value.split("(")[0].strip()
        for ch in search:
            page.keyboard.type(ch, delay=50)
        page.wait_for_timeout(2000)

        search_upper = search.upper()
        clicked = page.evaluate("""(searchUpper) => {
            const pools = [
                '.el-autocomplete-suggestion__list li',
                '.el-autocomplete-suggestion li',
                '.el-select-dropdown__item',
                '.el-scrollbar__view li',
            ];
            for (const sel of pools) {
                const items = [...document.querySelectorAll(sel)];
                if (!items.length) continue;
                const match = items.find(i => i.textContent.trim().toUpperCase().includes(searchUpper));
                if (match) { match.click(); return true; }
                items[0].click(); return true;
            }
            return false;
        }""", search_upper)
        if not clicked: page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        return True
    except Exception as e:
        log.warning("fill_search_select #%s failed: %s", el_id, e)
        return False


def fill_text_by_label_dom(page: Page, label_keywords: list, value: str,
                           exclude_keywords: list = None) -> bool:
    """Fill a non-readonly text input found by form-item label keywords."""
    if is_empty_value(value): return False
    return page.evaluate("""([keywords, val, excludes]) => {
        for (const label of document.querySelectorAll('.el-form-item__label')) {
            const txt = label.textContent.trim().toLowerCase();
            if (excludes && excludes.some(e => txt.includes(e.toLowerCase()))) continue;
            const match = keywords.some(k => txt.includes(k.toLowerCase()));
            if (!match) continue;
            const item = label.closest('.el-form-item');
            if (!item) continue;
            const inp = item.querySelector('input.el-input__inner:not([readonly])');
            if (!inp) continue;
            inp.focus(); inp.click();
            const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, '');
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            setter.call(inp, val);
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            inp.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        }
        return false;
    }""", [label_keywords, str(value), exclude_keywords or []])