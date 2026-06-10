"""
jordex/tabs/compliance.py — Compliance tab: scrape + customs agent update
==========================================================================
"""

from playwright.sync_api import Page

from config import get_logger
from jordex.helpers import is_empty_value
from jordex.browser import click_save, dismiss_all_popups,apply_zoom
from jordex.tabs.parties import (
    _open_address_book_and_search,
    _pick_best_match,
    _click_dialog_row,
    _close_address_book,
)

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════
#  SCRAPE
# ══════════════════════════════════════════════════════════════════════

def scrape_compliance_tab(page: Page, oi: str) -> dict:
    """Read-only scrape of Compliance tab."""
    try:
        tab = page.locator(".el-tabs__item", has_text="Compliance").first
        if not tab.is_visible(timeout=3000):
            tab = page.get_by_role("tab", name="Compliance")
        tab.click(); page.wait_for_timeout(3000); apply_zoom(page)
        try:
            page.locator("text=Customs agent").first.wait_for(state="visible", timeout=8000)
        except: pass
    except:
        return {"customs_agent": ""}

    customs_agent = page.evaluate("""() => {
        const allEls = [...document.querySelectorAll('*')];
        const label = allEls.find(el =>
            el.childElementCount === 0 && el.innerText?.trim() === 'Customs agent');
        if (!label) return '';
        const card = label.parentElement;
        if (!card) return '';
        const lines = card.innerText.split('\\n').map(v => v.trim()).filter(Boolean);
        const clean = lines.filter(l => l !== 'Customs agent');
        return clean.join(' ').trim();
    }""") or ""

    return {"customs_agent": customs_agent}


# ══════════════════════════════════════════════════════════════════════
#  UPDATE
# ══════════════════════════════════════════════════════════════════════

def update_compliance(page: Page, folder_name: str, compliance_fields: dict) -> dict:
    """Fill customs agent via address book. Returns {"updated": bool, "fields": set}."""
    customs_val = compliance_fields.get("customs_agent", "")
    if not customs_val or is_empty_value(customs_val):
        return {"updated": False, "fields": set()}

    log.info("%s: Updating Compliance...", folder_name)
    try:
        page.locator(".el-tabs__item", has_text="Compliance").first.click()
        page.wait_for_timeout(3000)
        apply_zoom(page)
        try:
            page.locator("text=Customs agent").first.wait_for(state="visible", timeout=8000)
        except: pass
    except:
        return {"updated": False, "fields": set()}

    existing_agent = page.evaluate("""() => {
        const allEls = [...document.querySelectorAll('*')];
        const label = allEls.find(el =>
            el.childElementCount === 0 && el.innerText?.trim() === 'Customs agent');
        if (!label) return '';
        const card = label.parentElement;
        if (!card) return '';
        const lines = card.innerText.split('\\n').map(v => v.trim()).filter(Boolean);
        return lines.filter(l => l !== 'Customs agent').join(' ').trim();
    }""") or ""

    if "JORDEX" in existing_agent.upper():
        log.info("  Customs agent already JORDEX — skipping")
        return {"updated": False, "fields": set()}

    dismiss_all_popups(page)
    page.wait_for_timeout(500)

    results = _open_address_book_and_search(page, "Customs agent", customs_val)
    if results:
        best = _pick_best_match(results, customs_val)
        if best >= 0:
            _click_dialog_row(page, best)
            page.wait_for_timeout(3000)
            page.wait_for_timeout(1000)
            click_save(page)
            page.wait_for_timeout(1500)
            log.info("  Customs agent → row %d", best)
            return {"updated": True, "fields": {"customs_agent"}}
        else:
            _close_address_book(page)
    else:
        _close_address_book(page)

    return {"updated": False, "fields": set()}