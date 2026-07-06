"""
jordex/tabs/parties.py — Parties tab: scrape, address book, update
===================================================================

FIXES (Jun 2026):
  1. Address book button: use JS `button:nth-of-type(2)` on the ID container
     (exact codegen-console-proven selector).
  2. Search fill: Vue-aware — prototype setter + bubbling input/change events.
     Shipper/Consignee: input[placeholder="Search"] + direct .value assignment.
     Notify Party:      dialog.querySelector("input") + prototype setter.
  3. Row read/click:    .el-dialog tbody tr  (standard, no over-engineering).
  4. Home button:       innerHTML.includes('icon-house') — actual SVG class name.
  5. Timings:           reduced where console code proved lower delays work.
"""

import re
from playwright.sync_api import Page

from config import get_logger
from jordex.helpers import is_empty_value, norm_name
from jordex.browser import click_save, dismiss_all_popups, apply_zoom
from jordex.scraper import _load_extraction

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
        if re.match(r'^[A-Z]{2,3}$', line.strip()):
            country = line.strip()
        if re.match(r'^\d{4,6}(-\d{4})?$', line.strip()):
            zipcode = line.strip()

    return {"name": name, "country": country, "zip": zipcode, "lines": clean}


def _is_party_empty(card: dict) -> bool:
    name = card.get("name", "").strip()
    if not name:
        return True
    lower = name.lower()
    if "no address" in lower or "no data" in lower:
        return True
    return lower in ("--", "-", "", "n/a", "none", "not available", "na")


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — OPEN
#  Uses console-proven: document.querySelector("#xxxAddress button:nth-of-type(2)")
# ══════════════════════════════════════════════════════════════════════

# Map label → container ID
_LABEL_TO_ID = {
    "Shipper":      "shipperAddress",
    "Consignee":    "consigneeAddress",
    "Notify party": "notifyPartyAddress",
}


def _open_address_book(page: Page, label: str) -> bool:
    """Click the address-book icon button. Returns True if dialog appears."""
    addr_id = _LABEL_TO_ID.get(label)

    if addr_id:
        # Primary: exact console-proven selector
        clicked = page.evaluate(f"""() => {{
            const btn = document.querySelector("#{addr_id} button:nth-of-type(2)");
            if (btn) {{ btn.click(); return true; }}
            return false;
        }}""")

        if not clicked:
            # Fallback: find by icon-address-book SVG href
            clicked = page.evaluate(f"""() => {{
                const container = document.querySelector("#{addr_id}");
                if (!container) return false;
                const btns = [...container.querySelectorAll("button")];
                const btn = btns.find(b =>
                    b.innerHTML.includes("address-book") ||
                    b.innerHTML.includes("icon-address")
                );
                if (btn) {{ btn.click(); return true; }}
                return false;
            }}""")

        if clicked:
            log.info("Address book opened for [%s] via #%s", label, addr_id)
        else:
            log.warning("Address book button not found for [%s]", label)
            return False
    else:
        # Generic JS traversal from label text
        clicked = page.evaluate("""(labelText) => {
            const header = [...document.querySelectorAll('*')]
                .find(el => el.childElementCount === 0 && el.innerText?.trim() === labelText);
            if (!header) return false;
            let el = header;
            for (let i = 0; i < 10; i++) {
                el = el.parentElement;
                if (!el) break;
                const btns = [...el.querySelectorAll('button')];
                const btn = btns.find(b =>
                    b.innerHTML.includes('address-book') ||
                    b.innerHTML.includes('icon-address')
                );
                if (btn) { btn.click(); return true; }
            }
            return false;
        }""", label)

        if not clicked:
            log.warning("Could not open address book for [%s]", label)
            return False

    # Wait for dialog — poll max 3s (6 × 500ms)
    for _ in range(6):
        page.wait_for_timeout(500)
        visible = page.evaluate("""() =>
            [...document.querySelectorAll('.el-dialog')]
                .some(d => d.offsetParent !== null)
        """)
        if visible:
            log.info("Dialog visible for [%s]", label)
            return True

    log.warning("Dialog never appeared for [%s]", label)
    return False


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — SEARCH
#  Key difference:
#    Shipper / Consignee  → input[placeholder="Search"] + direct .value =
#    Notify Party         → dialog.querySelector("input") + prototype setter
# ══════════════════════════════════════════════════════════════════════

def _search_in_dialog(page: Page, label: str, term: str) -> bool:
    """
    Fill search input inside the visible dialog.
    Uses Vue-reactive native events — Playwright .fill() alone doesn't trigger Vue watchers.
    """
    if label == "Notify party":
        # Notify Party: no placeholder="Search" — use first input + prototype setter
        ok = page.evaluate("""(term) => {
            const dialog = [...document.querySelectorAll('.el-dialog')]
                .find(d => d.offsetParent !== null);
            if (!dialog) return false;

            const input = dialog.querySelector('input');
            if (!input) return false;

            input.focus();
            const setter = Object.getOwnPropertyDescriptor(
                HTMLInputElement.prototype, 'value'
            ).set;
            setter.call(input, term);
            input.dispatchEvent(new Event('input',  { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
        }""", term)
    else:
        # Shipper / Consignee: has placeholder="Search" — direct .value assignment
        ok = page.evaluate("""(term) => {
            const dialog = [...document.querySelectorAll('.el-dialog')]
                .find(d => d.offsetParent !== null);
            if (!dialog) return false;

            const searchBox = dialog.querySelector('input[placeholder="Search"]')
                           || dialog.querySelector('input');
            if (!searchBox) return false;

            searchBox.click();
            searchBox.focus();
            searchBox.value = term;
            searchBox.dispatchEvent(new Event('input',  { bubbles: true }));
            searchBox.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
        }""", term)

    if ok:
        page.wait_for_timeout(1500)   # let Vue filter the table
        log.info("Search filled [%s]: '%s'", label, term)
    else:
        log.warning("Search input not found [%s] for term '%s'", label, term)

    return bool(ok)


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — READ ROWS
#  Console-proven: .el-dialog tbody tr
# ══════════════════════════════════════════════════════════════════════

def _read_dialog_rows(page: Page) -> list:
    return page.evaluate("""() => {
        const dialog = [...document.querySelectorAll('.el-dialog')]
            .find(d => d.offsetParent !== null);
        if (!dialog) return [];
        const rows = [...dialog.querySelectorAll('tbody tr')];
        return rows.map((row, idx) => ({
            index:   idx,
            name:    (row.children[0]?.innerText || '').trim(),
            street:  (row.children[1]?.innerText || '').trim(),
            postal:  (row.children[2]?.innerText || '').trim(),
            city:    (row.children[3]?.innerText || '').trim(),
            country: (row.children[4]?.innerText || '').trim(),
        })).filter(r => r.name);
    }""") or []


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — PICK BEST MATCH
# ══════════════════════════════════════════════════════════════════════

def _pick_best_match(results: list, search_name: str) -> int:
    target = norm_name(search_name)
    # Exact match first
    for i, row in enumerate(results):
        rn = norm_name(row.get("name", ""))
        if rn == target:
            return i
    # Contains match
    for i, row in enumerate(results):
        rn = norm_name(row.get("name", ""))
        if target and rn and (target[:6] == rn[:6] or target in rn or rn in target):
            return i
    return 0 if results else -1


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — CLICK ROW
#  Console-proven: rows[n].click() inside visible .el-dialog tbody
# ══════════════════════════════════════════════════════════════════════

def _click_dialog_row(page: Page, row_index: int):
    page.evaluate(f"""() => {{
        const dialog = [...document.querySelectorAll('.el-dialog')]
            .find(d => d.offsetParent !== null);
        if (!dialog) return;
        const rows = [...dialog.querySelectorAll('tbody tr')];
        if (rows[{row_index}]) rows[{row_index}].click();
    }}""")
    page.wait_for_timeout(1500)


# ══════════════════════════════════════════════════════════════════════
#  ADDRESS BOOK — CLOSE
# ══════════════════════════════════════════════════════════════════════

def _close_address_book(page: Page):
    closed = False

    # 1: Header X button inside visible dialog
    closed = page.evaluate("""() => {
        const dialog = [...document.querySelectorAll('.el-dialog')]
            .find(d => d.offsetParent !== null);
        if (!dialog) return true;  // nothing to close
        const x = dialog.querySelector('.el-dialog__headerbtn');
        if (x) { x.click(); return true; }
        const closeBtn = [...dialog.querySelectorAll('button')]
            .find(b => b.textContent.trim() === 'Close');
        if (closeBtn) { closeBtn.click(); return true; }
        return false;
    }""")

    if not closed:
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        except Exception:
            pass

    page.wait_for_timeout(400)

    # Verify
    still_open = page.evaluate("""() =>
        [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)
    """)
    if still_open:
        log.warning("_close_address_book: dialog still open, forcing Escape")
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
        except Exception:
            pass


def _wait_for_dialog_close(page: Page, timeout_ms: int = 5000) -> bool:
    for _ in range(timeout_ms // 300):
        still_open = page.evaluate("""() =>
            [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)
        """)
        if not still_open:
            return True
        page.wait_for_timeout(300)
    return False


# ══════════════════════════════════════════════════════════════════════
#  FULL SEARCH FLOW — open + search + read
# ══════════════════════════════════════════════════════════════════════

def _open_address_book_and_search(page: Page, label: str, search_name: str) -> list:
    """Open address book, search, return result rows. Does NOT select a row."""

    page.wait_for_timeout(300)

    if not _open_address_book(page, label):
        return []

    # Build smart search terms
    skip_words = {"PVT", "LTD", "LIMITED", "INC", "CORP", "CO", "THE", "AND", "&",
                  "BV", "NV", "GMBH", "SA", "SRL", "AG", "LLC", "LP", "OF"}
    words = [w for w in search_name.upper().split() if w not in skip_words and len(w) > 1]
    term_full  = " ".join(words[:2]) if len(words) >= 2 else (words[0] if words else search_name[:10])
    term_short = words[0] if words else search_name[:10]

    log.info("Address book search [%s]: full='%s' short='%s'", label, term_full, term_short)

    # Try full term
    searched = _search_in_dialog(page, label, term_full)
    results  = _read_dialog_rows(page) if searched else []

    # Retry with short term
    if not results and term_full != term_short:
        log.info("[%s] no results for '%s', retrying '%s'", label, term_full, term_short)
        _search_in_dialog(page, label, term_short)
        results = _read_dialog_rows(page)

    log.info("[%s] address book rows: %d", label, len(results))
    return results


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

def scrape_parties_tab(page: Page, oi: str) -> dict:
    """Read-only scrape of Parties tab."""
    try:
        tab = page.locator(".el-tabs__item", has_text="Parties").first
        if not tab.is_visible(timeout=3000):
            tab = page.get_by_role("tab", name="Parties")
        tab.click()
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except Exception as e:
        log.warning("%s: Parties tab not found — %s", oi, e)
        return {}

    result = {}
    for label in ["Shipper", "Consignee", "Notify party"]:
        card = _read_party_card(page, label)
        key  = label.replace(" ", "_").lower()
        result[key] = {
            "name":  card.get("name", ""),
            "lines": card.get("lines", []),
            "full":  ", ".join(card.get("lines", [])),
            "empty": _is_party_empty(card),
        }
    return result


# ══════════════════════════════════════════════════════════════════════
#  ENRICH (read-only, just records best match for AI comparison)
# ══════════════════════════════════════════════════════════════════════

def enrich_empty_parties(page: Page, oi: str, parties_data: dict, hbl_data: dict) -> dict:
    label_map = {
        "shipper":      ("Shipper",      "shipper"),
        "consignee":    ("Consignee",    "consignee"),
        "notify_party": ("Notify party", "notify"),
    }

    need_tab = any(
        _is_party_empty(parties_data.get(key, {})) and (hbl_data.get(hbl_key) or "").strip()
        for key, (_, hbl_key) in label_map.items()
    )
    if not need_tab:
        return parties_data

    try:
        tab = page.locator(".el-tabs__item", has_text="Parties").first
        if not tab.is_visible(timeout=3000):
            tab = page.get_by_role("tab", name="Parties")
        tab.click()
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except Exception as e:
        log.warning("%s: Parties tab not found for enrichment — %s", oi, e)
        return parties_data

    for key, (label, hbl_key) in label_map.items():
        party    = parties_data.get(key, {})
        hbl_name = (hbl_data.get(hbl_key) or "").strip()

        if not _is_party_empty(party) or not hbl_name:
            continue

        log.info("%s: %s empty — searching address book for '%s'", oi, label, hbl_name[:40])

        try:
            results = _open_address_book_and_search(page, label, hbl_name)
            if results:
                best = _pick_best_match(results, hbl_name)
                if best >= 0:
                    m = results[best]
                    parts = [p for p in [m.get("name",""), m.get("street",""), m.get("country","")] if p]
                    parties_data[key]["address_book_match"]   = m.get("name", "")
                    parties_data[key]["address_book_address"] = m.get("street", "")
                    parties_data[key]["address_book_country"] = m.get("country", "")
                    parties_data[key]["address_book_full"]    = ", ".join(parts)
                    parties_data[key]["empty"] = True
                    log.info("%s: %s → found: %s", oi, label, m.get("name","")[:50])
        except Exception as e:
            log.warning("%s: %s enrich error: %s", oi, label, e)

        _close_address_book(page)
        page.wait_for_timeout(400)

    return parties_data


# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def update_parties(page: Page, folder_name: str, parties_fields: dict) -> dict:
    """Fill parties from address book. Returns {"updated": bool, "fields": set}.
    NOTE: Consignee is NEVER updated — scrape-only. Only Shipper and Notify_party
    are written back via address book.
    """
    updated = False
    fields  = set()

    log.info("%s: Updating Parties — %s", folder_name, list(parties_fields.keys()))

    try:
        page.locator(".el-tabs__item", has_text="Parties").first.click()
        page.wait_for_timeout(2000)
        apply_zoom(page)
    except Exception:
        return {"updated": False, "fields": set()}

    # Consignee intentionally excluded — scrape only, never update
    label_map = {
        "Shipper":      "Shipper",
        "Notify_party": "Notify party",
    }

    for field_name, search_name in parties_fields.items():
        if is_empty_value(search_name):
            continue

        # Skip Consignee regardless of what caller passes in
        if field_name in ("Consignee", "consignee"):
            log.info("  Consignee — skipped (scrape-only, no update)")
            continue

        label = label_map.get(field_name, field_name)

        # Dismiss any stale dialogs
        dismiss_all_popups(page)
        page.wait_for_timeout(300)

        card = _read_party_card(page, label)
        if not _is_party_empty(card):
            log.info("  %s already filled — skipping", label)
            continue

        # ── Notify Party shortcut: Home button if same as Consignee ──
        if label == "Notify party":
            is_same = False

            # Check 1: extraction flag (most reliable)
            try:
                ext = _load_extraction(folder_name)
                hbl_list = ext.get("hbl") or []
                hbl = hbl_list[0] if hbl_list else (ext.get("mbl") or {})
                if hbl.get("notify_same_as_consignee") is True:
                    is_same = True
                    log.info("  Notify same as Consignee (extraction flag)")
            except Exception:
                pass

            # Check 2: name comparison fallback (if flag missing)
            if not is_same:
                consignee_card = _read_party_card(page, "Consignee")
                consignee_name = consignee_card.get("name", "")
                if consignee_name:
                    cn = norm_name(consignee_name)
                    sn = norm_name(search_name)
                    if cn and sn and (cn in sn or sn in cn):
                        is_same = True
                        log.info("  Notify same as Consignee (name match)")

            if is_same:
                home_clicked = page.evaluate("""() => {
                    const card = document.getElementById('notifyPartyAddress');
                    if (!card) return 'no_card';
                    const btns = [...card.querySelectorAll('button')];
                    if (btns.length < 2) return 'not_found'; // No home button present

                    // Home button is usually present alongside the address book button
                    const iconSelectors = ['icon-house', 'el-icon-house', 'icon-home', 'el-icon-home'];
                    for (const sel of iconSelectors) {
                        const homeBtn = btns.find(b => b.innerHTML.includes(sel));
                        if (homeBtn) { homeBtn.click(); return 'clicked_' + sel; }
                    }
                    
                    // Fallback: find the button that is NOT the address book
                    const homeBtn = btns.find(b => !b.innerHTML.includes('address'));
                    if (homeBtn) { homeBtn.click(); return 'clicked_non_address_btn'; }
                    
                    // Final fallback: just click the first of the two
                    btns[0].click();
                    return 'clicked_first_of_two';
                }""")

                if home_clicked and home_clicked.startswith('clicked'):
                    page.wait_for_timeout(1500)
                    updated = True
                    fields.add(field_name)
                    log.info("  %s → Home button: %s", label, home_clicked)
                    continue
                else:
                    log.warning("  %s → Home button failed (%s), falling back to address book", label, home_clicked)


        # ── Standard address book flow ──
        try:
            results = _open_address_book_and_search(page, label, search_name)

            if results:
                best = _pick_best_match(results, search_name)
                if best >= 0:
                    _click_dialog_row(page, best)
                    dialog_closed = _wait_for_dialog_close(page, timeout_ms=5000)
                    if not dialog_closed:
                        log.warning("  %s: dialog still open after row click — closing", label)
                        _close_address_book(page)
                        page.wait_for_timeout(400)
                    updated = True
                    fields.add(field_name)
                    log.info("  %s → row %d selected", label, best)
                else:
                    log.info("  %s → no match found, closing", label)
                    _close_address_book(page)
                    page.wait_for_timeout(400)
            else:
                log.info("  %s → no results, closing", label)
                _close_address_book(page)
                page.wait_for_timeout(400)

        except Exception as e:
            log.warning("  %s address book error: %s", label, e)
            _close_address_book(page)
            page.wait_for_timeout(400)

    if parties_fields:
        click_save(page)
        page.wait_for_timeout(1500)

    return {"updated": updated, "fields": fields}