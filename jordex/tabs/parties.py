"""
jordex/tabs/parties.py — Parties tab: scrape, address book, update
===================================================================
"""

import re
from playwright.sync_api import Page

from config import get_logger
from jordex.helpers import is_empty_value, norm_name
from jordex.browser import click_save, dismiss_all_popups

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  PARTY CARD READING
# ══════════════════════════════════════════════════════════════════════

def _read_party_card(page: Page, label: str) -> dict:
    lines = page.evaluate("""(labelText) => {
        const title = [...document.querySelectorAll('*')]
            .find(el => el.childElementCount === 0 && el.innerText?.trim() === labelText);
        if (!title) return [];
        const card = title.parentElement;
        if (!card) return [];
        return card.innerText.split('\\n').map(v => v.trim()).filter(Boolean);
    }""", label) or []

    clean = [l for l in lines if l.strip() != label]
    name = clean[0] if clean else ""
    country = ""
    zipcode = ""
    for line in clean:
        if re.match(r'^[A-Z]{2,3}$', line.strip()): country = line.strip()
        if re.match(r'^\d{4,6}(-\d{4})?$', line.strip()): zipcode = line.strip()

    return {"name": name, "country": country, "zip": zipcode, "lines": clean}


def _is_party_empty(card: dict) -> bool:
    name = card.get("name", "").strip()
    if not name: return True
    return name.lower() in ("--", "-", "", "no address", "n/a", "none", "no data",
                            "no address found", "not available", "na")


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK
# ══════════════════════════════════════════════════════════════════════

def _open_address_book_and_search(page: Page, label_text: str, search_name: str) -> list:
    page.wait_for_timeout(500)

    clicked = page.evaluate("""(labelText) => {
        const allEls = [...document.querySelectorAll('*')];
        const header = allEls.find(el => el.childElementCount === 0 && el.innerText?.trim() === labelText);
        if (!header) return 'label_not_found';
        let card = header.parentElement;
        for (let i = 0; i < 8; i++) {
            if (!card) break;
            const buttons = [...card.querySelectorAll('button, [role="button"], .el-button')];
            const addrBtn = buttons.find(btn => {
                const uses = btn.querySelectorAll('use');
                for (const u of uses) {
                    const href = u.getAttribute('xlink:href') || u.getAttribute('href') || '';
                    if (href.includes('address-book')) return true;
                }
                if (btn.innerHTML.includes('address-book') || btn.innerHTML.includes('icon-address')) return true;
                return false;
            });
            if (addrBtn) { addrBtn.click(); return 'clicked'; }
            card = card.parentElement;
        }
        return 'btn_not_found';
    }""", label_text)

    if clicked != 'clicked':
        fallback = page.evaluate("""(labelText) => {
            const labels = [...document.querySelectorAll('*')].filter(el =>
                el.childElementCount === 0 && el.innerText?.trim() === labelText);
            for (const lbl of labels) {
                let el = lbl;
                for (let i = 0; i < 10; i++) {
                    el = el.parentElement; if (!el) break;
                    const btns = el.querySelectorAll('button');
                    for (const b of btns) {
                        if (b.innerHTML.includes('address-book') || b.innerHTML.includes('icon-address')) {
                            b.click(); return 'clicked';
                        }
                    }
                }
            }
            return 'fallback_failed';
        }""", label_text)
        if fallback != 'clicked': return []

    page.wait_for_timeout(2000)

    # Build search terms
    skip_words = {"PVT", "LTD", "LIMITED", "INC", "CORP", "CO", "THE", "AND", "&",
                  "BV", "NV", "GMBH", "SA", "SRL", "AG", "LLC", "LP", "OF"}
    words = [w for w in search_name.upper().split() if w not in skip_words and len(w) > 1]
    term_full = " ".join(words[:2]) if len(words) >= 2 else (words[0] if words else search_name.upper()[:10])
    term_short = words[0] if words else search_name.upper()[:10]

    def _do_search(term):
        for sel in [".el-dialog input[placeholder*='earch']",
                    ".el-dialog input.el-input__inner",
                    "input[placeholder='Search']"]:
            try:
                inp = page.locator(sel).first
                if inp.is_visible(timeout=2000):
                    inp.click(); page.wait_for_timeout(300)
                    inp.fill(""); page.wait_for_timeout(200)
                    inp.fill(term); page.wait_for_timeout(2000)
                    return True
            except: continue
        return False

    def _read_results():
        return page.evaluate("""() => {
            const rows = [...document.querySelectorAll('table tbody tr, .el-table__body tr')];
            return rows.map((row, idx) => {
                const cells = [...row.querySelectorAll('td')];
                return {
                    name: (cells[0]?.innerText || '').trim(),
                    address: (cells[1]?.innerText || '').trim(),
                    country: (cells[2]?.innerText || '').trim(),
                    row_idx: idx,
                };
            }).filter(r => r.name);
        }""") or []

    _do_search(term_full)
    results = _read_results()
    if not results and term_full != term_short:
        _do_search(term_short)
        results = _read_results()

    return results


def _pick_best_address_book_match(results: list, hbl_card: dict) -> int:
    hn = norm_name(hbl_card.get("name", ""))
    for i, row in enumerate(results):
        rn = norm_name(row.get("name", ""))
        if hn and rn and (hn[:6] == rn[:6] or hn in rn or rn in hn):
            return i
    return 0 if results else -1


def _click_address_book_row(page: Page, row_index: int):
    page.evaluate(f"""() => {{
        const dialogs = [...document.querySelectorAll('.el-dialog, .el-dialog__wrapper')]
            .filter(d => d.offsetParent !== null || d.style.display !== 'none');
        for (const dialog of dialogs) {{
            const rows = dialog.querySelectorAll('table tbody tr, .el-table__body tr');
            if (rows.length > 0 && rows[{row_index}]) {{
                rows[{row_index}].click(); return;
            }}
        }}
        const allRows = [...document.querySelectorAll('table tbody tr, .el-table__body tr')]
            .filter(r => r.offsetParent !== null);
        if (allRows[{row_index}]) allRows[{row_index}].click();
    }}""")
    page.wait_for_timeout(1500)


def _close_address_book(page: Page):
    try:
        btn = page.locator("button:has-text('Close'):visible").first
        if btn.is_visible(timeout=2000): btn.click()
        else: page.get_by_role("button", name="Close").click()
        page.wait_for_timeout(500)
    except: pass


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

def scrape_parties_tab(page: Page, oi: str) -> dict:
    """Read-only scrape of Parties tab."""
    try:
        tab = page.locator(".el-tabs__item", has_text="Parties").first
        if not tab.is_visible(timeout=3000): tab = page.get_by_role("tab", name="Parties")
        tab.click(); page.wait_for_timeout(2000)
    except Exception as e:
        log.warning("%s: Parties tab not found — %s", oi, e); return {}

    result = {}
    for label in ["Shipper", "Consignee", "Notify party"]:
        card = _read_party_card(page, label)
        key = label.replace(" ", "_").lower()
        result[key] = {
            "name": card.get("name", ""),
            "lines": card.get("lines", []),
            "full": ", ".join(card.get("lines", [])),
            "empty": _is_party_empty(card),
        }
    return result


def enrich_empty_parties(page: Page, oi: str, parties_data: dict, hbl_data: dict) -> dict:
    """For each empty party, search address book and record the best match."""
    label_map = {
        "shipper":      ("Shipper",      "shipper"),
        "consignee":    ("Consignee",    "consignee"),
        "notify_party": ("Notify party", "notify"),
    }

    need_tab = any(
        _is_party_empty(parties_data.get(key, {})) and (hbl_data.get(hbl_key) or "").strip()
        for key, (_, hbl_key) in label_map.items()
    )
    if not need_tab: return parties_data

    try:
        tab = page.locator(".el-tabs__item", has_text="Parties").first
        if not tab.is_visible(timeout=3000): tab = page.get_by_role("tab", name="Parties")
        tab.click(); page.wait_for_timeout(2000)
    except: return parties_data

    for key, (label, hbl_key) in label_map.items():
        party = parties_data.get(key, {})
        if not _is_party_empty(party): continue
        hbl_name = (hbl_data.get(hbl_key) or "").strip()
        if not hbl_name: continue

        results = _open_address_book_and_search(page, label, hbl_name)
        if results:
            best = _pick_best_address_book_match(results, {"name": hbl_name})
            if best >= 0 and best < len(results):
                m = results[best]
                parts = [p for p in [m.get("name",""), m.get("address",""), m.get("country","")] if p]
                parties_data[key]["address_book_match"] = m.get("name", "")
                parties_data[key]["address_book_full"] = ", ".join(parts)
                parties_data[key]["empty"] = True
        _close_address_book(page)
        page.wait_for_timeout(500)

    return parties_data


# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def update_parties(page: Page, folder_name: str, parties_fields: dict) -> dict:
    """Fill parties from address book. Returns {"updated": bool, "fields": set}."""
    updated = False
    fields = set()

    log.info("%s: Updating Parties — %s", folder_name, list(parties_fields.keys()))
    try:
        page.locator(".el-tabs__item", has_text="Parties").first.click()
        page.wait_for_timeout(2000)
    except:
        return {"updated": False, "fields": set()}

    label_map = {"Shipper": "Shipper", "Consignee": "Consignee", "Notify_party": "Notify party"}

    for field_name, search_name in parties_fields.items():
        if is_empty_value(search_name): continue
        label = label_map.get(field_name, field_name)

        dismiss_all_popups(page); page.wait_for_timeout(500)

        card = _read_party_card(page, label)
        if not _is_party_empty(card):
            log.info("  %s already filled — skipping", label); continue

        results = _open_address_book_and_search(page, label, search_name)
        if results:
            best = _pick_best_address_book_match(results, {"name": search_name})
            if best >= 0:
                _click_address_book_row(page, best)
                page.wait_for_timeout(3000)
                updated = True; fields.add(field_name)
                log.info("  %s → row %d", label, best)
            else:
                _close_address_book(page)
        else:
            _close_address_book(page)

    if parties_fields:
        click_save(page); page.wait_for_timeout(1500)

    return {"updated": updated, "fields": fields}