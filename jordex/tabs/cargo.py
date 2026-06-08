"""
jordex/tabs/cargo.py — Cargo tab: scrape, packages, goods, customs ref, update
================================================================================
"""

import re
from playwright.sync_api import Page

from config import cfg, get_logger
from jordex.helpers import (
    is_empty_value, fill_text_by_id, fill_dropdown_by_label,
    pick_dropdown_option, normalize_pkg_type, normalize_container_type,
    strip_units,
)
from jordex.browser import click_save, click_popup_save

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  PACKAGE ROW HELPERS
# ══════════════════════════════════════════════════════════════════════

def _read_existing_package_rows(page: Page) -> list:
    return page.evaluate("""() => {
        const rows = document.querySelectorAll('table tbody tr');
        const result = [];
        rows.forEach(row => {
            const cols = row.querySelectorAll('td');
            if (cols.length < 2) return;
            result.push({
                qty:              (cols[0]?.innerText || '').trim(),
                packageType:      (cols[1]?.innerText || '').trim(),
                dimensions:       (cols[2]?.innerText || '').trim(),
                totalVolume:      (cols[3]?.innerText || '').trim(),
                totalWeight:      (cols[4]?.innerText || '').trim(),
                goodsDescription: (cols[5]?.innerText || '').trim(),
            });
        });
        return result;
    }""") or []


def _click_package_row(page: Page, row_index: int):
    page.evaluate(f"""() => {{
        const rows = document.querySelectorAll('table tbody tr');
        if (rows[{row_index}]) rows[{row_index}].click();
    }}""")
    page.wait_for_timeout(1500)


def _fill_package_popup(page: Page, qty: str, pkg_type: str, volume: str, weight: str):
    """Fill Qty / Package Type / Volume / Weight inside the open package popup."""
    page.wait_for_timeout(1500)
    try: page.wait_for_selector(".el-form-item", timeout=5000)
    except: pass

    def _fill_by_label_js(label_keywords, value):
        if is_empty_value(value): return False
        return page.evaluate("""([keywords, val]) => {
            for (const label of document.querySelectorAll('.el-form-item__label')) {
                const t = label.textContent.trim().toLowerCase();
                const match = keywords.some(k => t.includes(k.toLowerCase()));
                if (!match) continue;
                const item = label.closest('.el-form-item');
                if (!item) continue;
                const inp = item.querySelector('input.el-input__inner:not([readonly])');
                if (!inp) continue;
                inp.focus(); inp.click();
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(inp, ''); inp.dispatchEvent(new Event('input', {bubbles:true}));
                setter.call(inp, val); inp.dispatchEvent(new Event('input', {bubbles:true}));
                inp.dispatchEvent(new Event('change', {bubbles:true}));
                return true;
            }
            return false;
        }""", [label_keywords, str(value)])

    def _fill_dropdown_by_label_js(label_keywords, value):
        if is_empty_value(value): return False
        clicked = page.evaluate("""(keywords) => {
            for (const label of document.querySelectorAll('.el-form-item__label')) {
                const t = label.textContent.trim().toLowerCase();
                const match = keywords.some(k => t.includes(k.toLowerCase()));
                if (!match) continue;
                const item = label.closest('.el-form-item');
                if (!item) continue;
                const inp = item.querySelector('input.el-input__inner[readonly]');
                if (inp) { inp.click(); return true; }
            }
            return false;
        }""", label_keywords)
        if clicked:
            page.wait_for_timeout(800)
            return pick_dropdown_option(page, value)
        return False

    # Qty
    if not is_empty_value(qty):
        filled = False
        for sel in ["#qty", "#quantity"]:
            try:
                inp = page.locator(sel).first
                if inp.is_visible(timeout=1500) and inp.get_attribute("readonly") is None:
                    inp.click(); page.wait_for_timeout(200)
                    inp.fill(""); inp.fill(str(qty)); page.wait_for_timeout(300)
                    filled = True; break
            except: continue
        if not filled: _fill_by_label_js(["qty", "quantity", "number of"], qty)

    # Package Type
    if not is_empty_value(pkg_type):
        filled = False
        for sel in ["#packageType", "#unit"]:
            try:
                inp = page.locator(sel).first
                if inp.is_visible(timeout=1500):
                    if inp.get_attribute("readonly") is not None:
                        inp.click(); page.wait_for_timeout(800)
                        pick_dropdown_option(page, pkg_type); filled = True
                    else:
                        inp.click(); inp.fill(""); inp.fill(pkg_type); filled = True
                    break
            except: continue
        if not filled:
            if not _fill_dropdown_by_label_js(["package", "unit", "type"], pkg_type):
                _fill_by_label_js(["package", "unit"], pkg_type)

    # Volume
    if not is_empty_value(volume):
        filled = False
        for sel in ["#volume", "#totalVolume"]:
            try:
                inp = page.locator(sel).first
                if inp.is_visible(timeout=1500) and inp.get_attribute("readonly") is None:
                    inp.click(); inp.fill(""); inp.fill(str(volume)); page.wait_for_timeout(300)
                    filled = True; break
            except: continue
        if not filled: _fill_by_label_js(["volume", "cbm", "measurement"], volume)

    # Weight
    if not is_empty_value(weight):
        filled = False
        for sel in ["#weight", "#grossWeight", "#totalGrossWeight"]:
            try:
                inp = page.locator(sel).first
                if inp.is_visible(timeout=1500) and inp.get_attribute("readonly") is None:
                    inp.click(); inp.fill(""); inp.fill(str(weight)); page.wait_for_timeout(300)
                    filled = True; break
            except: continue
        if not filled: _fill_by_label_js(["weight", "gross"], weight)


def _fill_customs_reference(page: Page, fill_ref: str) -> bool:
    """Fill MBL number into Customs Reference tag-select field."""
    if not fill_ref: return False

    # Ensure Goods sub-tab is active
    try:
        goods_tab = page.locator("#tab-goods, [id*='tab-goods']").first
        if not goods_tab.is_visible(timeout=2000):
            goods_tab = page.get_by_role("tab", name="Goods").first
        if goods_tab.is_visible(timeout=2000):
            goods_tab.click(); page.wait_for_timeout(1500)
    except: pass

    # Read existing tags
    existing_tags = page.evaluate("""() => {
        const section = [...document.querySelectorAll('*')]
            .find(el => el.childElementCount === 0 && el.innerText?.trim() === 'Customs reference');
        if (!section) return [];
        const container = section.closest('div')?.parentElement;
        if (!container) return [];
        return [...container.querySelectorAll('.el-select__tags-text')].map(el => el.innerText.trim());
    }""") or []

    if fill_ref in existing_tags:
        log.info("  Customs ref '%s' already present", fill_ref)
        return False

    # Focus the tag-select input
    input_clicked = page.evaluate("""() => {
        const section = [...document.querySelectorAll('*')]
            .find(el => el.childElementCount === 0 && el.innerText?.trim() === 'Customs reference');
        if (!section) return 'section_not_found';
        const container = section.closest('div')?.parentElement;
        if (!container) return 'container_not_found';
        const input = container.querySelector('.el-select__input');
        if (!input) return 'input_not_found';
        input.focus(); input.click();
        return 'focused';
    }""")

    if input_clicked != 'focused':
        log.warning("  Customs ref input not found: %s", input_clicked)
        return False

    page.wait_for_timeout(500)

    # Type using native keyboard
    page.keyboard.type(fill_ref, delay=30)
    page.wait_for_timeout(1500)

    # Click dropdown option or press Enter
    dropdown_clicked = page.evaluate("""([newValue]) => {
        const items = [...document.querySelectorAll('.el-select-dropdown__item')]
            .filter(el => el.offsetParent !== null);
        const exact = items.find(el => el.innerText.trim() === newValue);
        if (exact) { exact.click(); return 'exact'; }
        const partial = items.find(el => el.innerText.trim().includes(newValue));
        if (partial) { partial.click(); return 'partial'; }
        const create = items.find(el => el.innerText.trim().toLowerCase().includes('create'));
        if (create) { create.click(); return 'create'; }
        return 'no_match';
    }""", [fill_ref])

    if dropdown_clicked == 'no_match':
        page.keyboard.press("Enter")

    page.wait_for_timeout(800)

    # Verify
    verify = page.evaluate("""() => {
        const section = [...document.querySelectorAll('*')]
            .find(el => el.childElementCount === 0 && el.innerText?.trim() === 'Customs reference');
        if (!section) return [];
        const container = section.closest('div')?.parentElement;
        if (!container) return [];
        return [...container.querySelectorAll('.el-select__tags-text')].map(el => el.innerText.trim());
    }""") or []

    return fill_ref in verify


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

def scrape_cargo_tab(page: Page, oi: str) -> list:
    """Read-only scrape of Cargo tab. Clicks each row to read detail form."""
    cargo_opened = False
    for _ in range(3):
        try:
            tab = page.locator(".el-tabs__item", has_text="Cargo").first
            if not tab.is_visible(timeout=2000):
                tab = page.get_by_role("tab", name="Cargo").first
            if tab.is_visible(timeout=3000):
                tab.click(); page.wait_for_timeout(3000); cargo_opened = True; break
        except: pass
        page.wait_for_timeout(1000)
    if not cargo_opened: return []

    try: page.locator(".el-table__body").first.wait_for(state="visible", timeout=10000)
    except: pass

    def _get_rows():
        for sel in [".el-table__body .el-table__row", ".el-table__body tr", "tbody tr"]:
            try:
                rows = [r for r in page.locator(sel).all() if r.is_visible()]
                if rows: return rows
            except: continue
        return []

    def _go_back_to_table():
        back = page.evaluate("""() => {
            const btn = [...document.querySelectorAll('button')]
                .find(b => b.innerText.trim() === 'Back');
            if (btn) { btn.click(); return true; } return false;
        }""")
        if back:
            page.wait_for_timeout(2000)
            try: page.locator(".el-table__body").first.wait_for(state="visible", timeout=8000)
            except: pass
            return True
        try:
            page.locator(".el-tabs__item", has_text="Cargo").first.click()
            page.wait_for_timeout(2000); return True
        except: return False

    rows = _get_rows()
    row_count = len(rows)
    containers = []

    for i in range(row_count):
        try:
            current_rows = _get_rows()
            if i >= len(current_rows): break
            target = current_rows[i]
            try: target.scroll_into_view_if_needed(timeout=3000); target.click(timeout=8000)
            except:
                try: target.evaluate("el => el.click()")
                except: continue
            page.wait_for_timeout(3000)
            try: page.wait_for_selector(".el-form-item__label", timeout=8000)
            except: pass

            container = {"container_no": "", "container_type": "", "qty": "", "package_type": "",
                        "volume": "", "weight": "", "goods_description": "", "customs_reference": ""}

            container["container_type"] = page.evaluate("""() => {
                for (const label of document.querySelectorAll('.el-form-item__label')) {
                    if (label.textContent.trim().toUpperCase() === 'CONTAINER TYPE') {
                        const item = label.closest('.el-form-item');
                        if (item) { const inp = item.querySelector('input.el-input__inner');
                            if (inp && inp.value) return inp.value.trim(); }
                    }
                } return '';
            }""") or ""

            for sel in ["#containerNumber", "#containerNo"]:
                try:
                    inp = page.locator(sel).first
                    if inp.is_visible(timeout=1500):
                        val = (inp.input_value(timeout=1000) or "").strip()
                        if val and val not in ("--", "-"):
                            container["container_no"] = val; break
                except: continue

            existing_pkg = _read_existing_package_rows(page)
            if existing_pkg:
                pkg = existing_pkg[0]
                container["qty"] = pkg.get("qty", "")
                container["package_type"] = pkg.get("packageType", "")
                container["volume"] = pkg.get("totalVolume", "")
                container["weight"] = pkg.get("totalWeight", "")

            # Goods + customs ref from Goods sub-tab
            try:
                goods_tab = page.locator("#tab-goods, [id*='tab-goods']").first
                if not goods_tab.is_visible(timeout=2000):
                    goods_tab = page.get_by_role("tab", name="Goods").first
                if goods_tab.is_visible(timeout=2000):
                    goods_tab.click(); page.wait_for_timeout(1000)
                    ta = page.locator("textarea:visible").first
                    if ta.is_visible(timeout=2000):
                        container["goods_description"] = (ta.input_value(timeout=1000) or "").strip()

                    customs_tags = page.evaluate("""() => {
                        const section = [...document.querySelectorAll('*')]
                            .find(el => el.childElementCount === 0 && el.innerText?.trim() === 'Customs reference');
                        if (!section) return [];
                        const container = section.closest('div')?.parentElement;
                        if (!container) return [];
                        return [...container.querySelectorAll('.el-select__tags-text')]
                            .map(el => el.innerText.trim()).filter(Boolean);
                    }""") or []
                    container["customs_reference"] = ", ".join(customs_tags)
            except: pass

            _go_back_to_table()
            containers.append(container)
        except Exception as e:
            log.warning("%s: Cargo row %d error: %s", oi, i + 1, e)
            _go_back_to_table()

    return containers


# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def update_cargo(page: Page, folder_name: str, cargo_containers: dict, mbl_number: str) -> dict:
    """
    Fill cargo fields per container.
    cargo_containers = {"CNTR_NO": {"Qty": "10", "Container_Type": "40HC", ...}, ...}
    Returns {"updated": bool, "fields": set}.
    """
    updated = False
    fields = set()

    log.info("%s: Updating Cargo — %d container(s)", folder_name, len(cargo_containers))

    # Open Cargo tab
    cargo_ready = False
    for attempt in range(3):
        try:
            tab = page.locator(".el-tabs__item", has_text="Cargo").first
            if tab.is_visible(timeout=3000):
                tab.click(); page.wait_for_timeout(2000)
                if page.locator(".el-table__body, .mf-table").first.is_visible(timeout=8000):
                    cargo_ready = True; break
        except: pass
        page.wait_for_timeout(2000)

    if not cargo_ready:
        page.evaluate("""() => {
            const t = [...document.querySelectorAll('.el-tabs__item')]
                .find(t => t.textContent.trim().includes('Cargo'));
            if (t) t.click();
        }""")
        page.wait_for_timeout(5000)

    def _get_cargo_rows():
        for sel in [".el-table__body .el-table__row", ".el-table__body tr", "tbody tr"]:
            try:
                rows = [r for r in page.locator(sel).all() if r.is_visible()]
                if rows: return rows
            except: continue
        return []

    for ci, (cno, updates) in enumerate(cargo_containers.items()):
        log.info("  Container %d/%d [%s] — %s", ci + 1, len(cargo_containers), cno, list(updates.keys()))

        # Re-click Cargo tab for 2nd+ containers
        if ci > 0:
            try:
                page.locator(".el-tabs__item", has_text="Cargo").first.click()
                page.wait_for_timeout(2000)
                try: page.locator(".el-table__body").first.wait_for(state="visible", timeout=8000)
                except: pass
            except: pass

        # Find row
        target_row = None
        rows = _get_cargo_rows()
        if cno and not is_empty_value(cno):
            for r in rows:
                try:
                    if cno in (r.inner_text(timeout=1000) or ""):
                        target_row = r; break
                except: continue
        if not target_row and ci < len(rows):
            target_row = rows[ci]

        if not target_row:
            log.warning("    No row for [%s]", cno); continue

        # Click row
        try:
            target_row.scroll_into_view_if_needed(timeout=3000)
            target_row.click(timeout=8000); page.wait_for_timeout(3000)
        except:
            try: target_row.evaluate("el => el.click()"); page.wait_for_timeout(3000)
            except: continue

        try: page.wait_for_selector(".el-form-item__label", timeout=8000)
        except: pass

        # Container No
        cno_val = updates.get("Container_No", "")
        if cno_val and not is_empty_value(cno_val):
            current = ""
            for sel in ["#containerNumber", "#containerNo"]:
                try:
                    inp = page.locator(sel).first
                    if inp.is_visible(timeout=1500):
                        current = (inp.input_value(timeout=1000) or "").strip(); break
                except: pass
            if not current or current in ("--", "-", ""):
                ok = fill_text_by_id(page, "containerNumber", cno_val) or fill_text_by_id(page, "containerNo", cno_val)
                if ok: updated = True; fields.add("Container_No")

        # Container Type
        ctype_val = updates.get("Container_Type", "")
        if ctype_val and not is_empty_value(ctype_val):
            mapped = normalize_container_type(ctype_val)
            if mapped:
                ok = fill_dropdown_by_label(page, "Container Type", mapped)
                if ok: updated = True; fields.add("Container_Type")

        # Packages
        pkg_fields = {k: v for k, v in updates.items()
                      if k in ("Qty", "Package_Type", "Total_Gross_Weight", "Volume") and not is_empty_value(v)}
        if pkg_fields:
            existing_pkg = _read_existing_package_rows(page)
            if existing_pkg:
                _click_package_row(page, 0); page.wait_for_timeout(1500)
            else:
                add_clicked = False
                for btn_text in ["Add package", "Add Package"]:
                    try:
                        btn = page.locator(f"button:has-text('{btn_text}')").first
                        if btn.is_visible(timeout=2000): btn.click(); page.wait_for_timeout(2000); add_clicked = True; break
                    except: continue
                if not add_clicked:
                    page.evaluate("""() => {
                        const b = [...document.querySelectorAll('button')]
                            .find(b => b.textContent.trim().toLowerCase().includes('add package'));
                        if (b) b.click();
                    }""")
                    page.wait_for_timeout(2000)

            try: page.wait_for_selector(".mf-form__footer-buttons, .el-form-item", timeout=5000)
            except: pass

            _fill_package_popup(
                page,
                pkg_fields.get("Qty", ""),
                normalize_pkg_type(pkg_fields.get("Package_Type", "")),
                strip_units(pkg_fields.get("Volume", "")),
                strip_units(pkg_fields.get("Total_Gross_Weight", "")),
            )
            click_popup_save(page); page.wait_for_timeout(1500)
            updated = True
            fields.update(pkg_fields.keys())

        # Goods Description
        goods_val = updates.get("Goods_Description", "")
        if goods_val and not is_empty_value(goods_val):
            try:
                goods_tab = page.locator("#tab-goods, [id*='tab-goods']").first
                if not goods_tab.is_visible(timeout=2000):
                    goods_tab = page.get_by_role("tab", name="Goods").first
                if goods_tab.is_visible(timeout=2000):
                    goods_tab.click(); page.wait_for_timeout(1500)
                    ta = page.locator("textarea:visible").first
                    if ta.is_visible(timeout=2000):
                        existing = (ta.input_value(timeout=1000) or "").strip()
                        if not existing or existing in ("--", "-", ""):
                            ta.click(); ta.fill(goods_val); page.wait_for_timeout(300)
                            updated = True; fields.add("Goods_Description")
            except Exception as e:
                log.warning("    Goods fill error: %s", e)

        # Customs Reference
        customs_ref_val = updates.get("Customs_Reference", "")
        fill_ref = customs_ref_val if (customs_ref_val and not is_empty_value(customs_ref_val)) else mbl_number
        if fill_ref:
            if _fill_customs_reference(page, fill_ref):
                updated = True; fields.add("Customs_Reference")
                log.info("    Customs ref added: '%s'", fill_ref)

        # Save this container
        click_save(page); page.wait_for_timeout(2000)

    return {"updated": updated, "fields": fields}