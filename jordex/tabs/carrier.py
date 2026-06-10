"""
jordex/tabs/carrier.py — Carrier tab: scrape, vessel, update
==============================================================
"""

import re
from playwright.sync_api import Page

from config import get_logger
from jordex.helpers import (
    read_by_id, fill_text_by_id, fill_dropdown_by_label,
    fill_search_select, is_empty_value, BL_TYPE_MAP,
)
from jordex.browser import click_save , apply_zoom

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  VESSEL AUTOCOMPLETE (clear + type + pick from dropdown)
# ══════════════════════════════════════════════════════════════════════

def _select_vessel_dom(page: Page, vessel_value: str):
    """DOM-based vessel autocomplete: clear existing → type → pick from dropdown."""
    safe_val = vessel_value.replace('"', '\\"').replace("'", "\\'").upper()

    # Step 0: Hover to reveal clear icon
    page.evaluate("""() => {
        const item = [...document.querySelectorAll('.el-form-item')]
            .find(el => el.innerText.includes('Vessel name'));
        if (!item) return;
        const input = item.querySelector('input');
        if (!input || !input.value.trim()) return;
        input.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
        input.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
    }""")
    page.wait_for_timeout(500)

    # Clear existing vessel
    cleared = page.evaluate("""() => {
        const item = [...document.querySelectorAll('.el-form-item')]
            .find(el => el.innerText.includes('Vessel name'));
        if (!item) return false;
        const close = item.querySelector('.el-icon-circle-close') || item.querySelector('.el-input__clear');
        if (close) { close.click(); return true; }
        const suffixIcon = item.querySelector('.el-input__suffix-inner > i:nth-child(2)');
        if (suffixIcon) { suffixIcon.click(); return true; }
        const input = item.querySelector('input');
        if (input) {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(input, '');
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        }
        return false;
    }""")
    if cleared:
        page.wait_for_timeout(1000)

    # Reset component state
    page.evaluate("""() => {
        const item = [...document.querySelectorAll('.el-form-item')]
            .find(el => el.innerText.includes('Vessel name'));
        if (item) document.body.click();
    }""")
    page.wait_for_timeout(500)

    # Type character-by-character and select from dropdown
    script = f"""
    (() => {{
        const vesselValue = "{safe_val}";
        const vesselItem = [...document.querySelectorAll('.el-form-item')]
            .find(el => el.innerText.includes('Vessel name'));
        if (!vesselItem) return;
        const input = vesselItem.querySelector('input');
        if (!input) return;
        input.removeAttribute('readonly');
        input.click(); input.focus();
        setTimeout(() => {{
            input.value = '';
            input.dispatchEvent(new Event('input', {{ bubbles: true }}));
            setTimeout(() => {{
                let i = 0;
                const typeInterval = setInterval(() => {{
                    if (i >= vesselValue.length) {{
                        clearInterval(typeInterval);
                        setTimeout(() => {{
                            const selectors = ['.el-autocomplete-suggestion li', '.el-select-dropdown__item'];
                            let options = [];
                            for (const s of selectors) {{
                                const found = Array.from(document.querySelectorAll(s))
                                    .filter(el => el.offsetParent !== null);
                                if (found.length > 0) {{ options = found; break; }}
                            }}
                            if (options.length > 0) {{
                                const search = vesselValue.toUpperCase().trim();
                                const scored = options.map(el => {{
                                    const full = el.innerText.trim().toUpperCase();
                                    const nameOnly = full.split('(')[0].trim();
                                    let score = 0;
                                    if (nameOnly === search) score = 100;
                                    else if (nameOnly.indexOf(search) === 0) score = 80;
                                    else if (nameOnly.indexOf(search) > -1) score = 60;
                                    return {{ el, score }};
                                }});
                                scored.sort((a, b) => b.score - a.score);
                                if (scored[0].score > 0) scored[0].el.click();
                                else options[0].click();
                            }} else {{
                                setTimeout(() => {{
                                    let retryOpts = [];
                                    for (const s of ['.el-autocomplete-suggestion li', '.el-select-dropdown__item']) {{
                                        const found = Array.from(document.querySelectorAll(s))
                                            .filter(el => el.offsetParent !== null);
                                        if (found.length > 0) {{ retryOpts = found; break; }}
                                    }}
                                    if (retryOpts.length > 0) {{
                                        const best = retryOpts.find(el =>
                                            el.innerText.trim().toUpperCase().includes(vesselValue.toUpperCase()));
                                        if (best) best.click(); else retryOpts[0].click();
                                    }}
                                }}, 1500);
                            }}
                        }}, 2000);
                        return;
                    }}
                    input.value += vesselValue[i];
                    input.dispatchEvent(new InputEvent('input', {{
                        bubbles: true, data: vesselValue[i], inputType: 'insertText'
                    }}));
                    i++;
                }}, 80);
            }}, 300);
        }}, 500);
    }})();
    """
    page.evaluate(script)
    page.wait_for_timeout(len(vessel_value) * 80 + 5500)


def _carrier_search_term(carrier_name: str) -> str:
    """Map carrier name to Jordex search code."""
    try:
        from tracking.tracking import CARRIER_NAME_TO_CODE
        name_upper = carrier_name.upper().strip()
        for key, code in CARRIER_NAME_TO_CODE.items():
            if key.upper() in name_upper or name_upper in key.upper():
                return code
    except Exception:
        pass
    return carrier_name


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

def scrape_carrier_tab(page: Page, oi: str) -> dict:
    """Read-only scrape of Carrier tab."""
    try:
        page.get_by_role("tab", name="Carrier").click(timeout=5000)
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except:
        return {}

    carrier = {
        "carrier": read_by_id(page, "carrier"),
        "masterBLNumber": read_by_id(page, "masterBLNumber"),
        "houseBLNumber": read_by_id(page, "houseBLNumber"),
        "vesselName": "",
        "mblType": "",
        "hblType": "",
    }

    carrier["mblType"] = page.evaluate("""() => {
        for (const label of document.querySelectorAll('.el-form-item__label')) {
            const txt = label.textContent.trim().toUpperCase();
            if (txt.startsWith('MB/L TYPE') || txt === 'MBL TYPE') {
                const item = label.closest('.el-form-item');
                if (!item) continue;
                const inp = item.querySelector('input.el-input__inner[readonly]');
                if (inp) return inp.value || '';
            }
        } return '';
    }""") or ""

    carrier["hblType"] = page.evaluate("""() => {
        for (const label of document.querySelectorAll('.el-form-item__label')) {
            const txt = label.textContent.trim().toUpperCase();
            if (txt === 'HB/L TYPE' || txt === 'HBL TYPE') {
                const item = label.closest('.el-form-item');
                if (!item) continue;
                const inp = item.querySelector('input.el-input__inner[readonly]');
                if (inp) return inp.value || '';
            }
        } return '';
    }""") or ""

    carrier["vesselName"] = page.evaluate("""() => {
        const item = [...document.querySelectorAll('.el-form-item')]
            .find(el => el.innerText.includes('Vessel name'));
        return item?.querySelector('input')?.value || '';
    }""") or ""

    return carrier


# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def _click_direct_master(page: Page) -> bool:
    """Click the Direct / Master button for direct shipments."""
    try:
        # The user specified the exact button name: "Direct master   "
        btn = page.get_by_role("button", name=re.compile(r"Direct master", re.IGNORECASE)).first
        if btn.is_visible(timeout=3000):
            btn.click()
            page.wait_for_timeout(1000)
            return True
    except Exception as e:
        log.warning("Failed to click Direct Master button: %s", e)
    return False


def update_carrier(page: Page, folder_name: str, carrier_fields: dict, is_direct: bool = False) -> dict:
    """Fill carrier fields. Returns {"updated": bool, "fields": set}."""
    updated = False
    fields = set()

    if is_direct:
        log.info("%s: Shipment is DIRECT — skipping HBL fields in carrier tab", folder_name)
        carrier_fields.pop("HBL_Type", None)
        carrier_fields.pop("HBL_Number", None)

    log.info("%s: Updating Carrier — %s", folder_name, list(carrier_fields.keys()))
    try:
        page.get_by_role("tab", name="Carrier").click(timeout=5000)
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except:
        return {"updated": False, "fields": set()}

    if is_direct:
        _click_direct_master(page)

    for field_name, value in carrier_fields.items():
        if is_empty_value(value): continue
        ok = False

        if field_name == "Carrier":
            ok = fill_search_select(page, "carrier", _carrier_search_term(value))
        elif field_name == "Vessel_Name":
            _select_vessel_dom(page, value); ok = True
        elif field_name == "MBL_Type":
            mapped = BL_TYPE_MAP.get(value.upper().strip(), value)
            ok = fill_dropdown_by_label(page, "MB/L Type", mapped)
        elif field_name == "MBL_Number":
            ok = fill_text_by_id(page, "masterBLNumber", value)
        elif field_name == "HBL_Type":
            mapped = BL_TYPE_MAP.get(value.upper().strip(), value)
            ok = fill_dropdown_by_label(page, "HB/L Type", mapped)
        elif field_name == "HBL_Number":
            ok = fill_text_by_id(page, "houseBLNumber", value)

        if ok:
            updated = True; fields.add(field_name)
            log.info("  Carrier.%s = '%s'", field_name, value[:50])

    if carrier_fields:
        click_save(page); page.wait_for_timeout(1500)

    return {"updated": updated, "fields": fields}