"""
jordex/tabs/documents.py — Documents tab: upload HBL + MBL PDFs
================================================================
"""

import json
import time
from playwright.sync_api import Page

from jordex.browser import apply_zoom
from config import cfg, get_logger
from jordex.helpers import is_empty_value, pick_dropdown_option

log = get_logger(__name__)


def _load_file_map(folder_name: str) -> dict:
    map_path = cfg.SHIPMENTS_DIR / folder_name / "file_map.json"
    if map_path.exists():
        try:
            with open(map_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return {}


def process_documents_tab(page: Page, oi: str, folder: str, hbl_list: list, mbl: dict, approve_mode: str):
    """Upload HBL and MBL PDFs only if not already present."""
    files_path = cfg.SHIPMENTS_DIR / folder / "files"

    log.info("%s: Opening Documents tab...", oi)
    try:
        tab = page.locator(".el-tabs__item", has_text="Documents").first
        if not tab.is_visible(timeout=3000):
            tab = page.get_by_role("tab", name="Documents")
        tab.click()
        page.wait_for_timeout(3000)
        apply_zoom(page)
    except Exception as e:
        log.warning("%s: Documents tab not found — %s", oi, e)
        return

    # ── Step 1: Read existing documents from table ──
    existing_docs = []
    for wait_attempt in range(6):
        page.wait_for_timeout(1500)
        existing_docs = page.evaluate("""() => {
            const results = [];
            const rows = document.querySelectorAll('table tbody tr, .el-table__body tr');
            for (const row of rows) {
                const cells = row.querySelectorAll('td, [role="cell"]');
                if (cells.length < 2) continue;
                const typeText = (cells[0]?.innerText || '').trim();
                const nameText = (cells[1]?.innerText || '').trim();
                if (!typeText || typeText === 'TYPE' || typeText === 'Type') continue;
                results.push({ type: typeText, name: nameText, type_upper: typeText.toUpperCase() });
            }
            if (!results.length) {
                const allCells = document.querySelectorAll('td, [role="cell"], .cell');
                for (const cell of allCells) {
                    const txt = cell.innerText?.trim() || '';
                    if (txt.includes('House') || txt.includes('Master')) {
                        const nextCell = cell.nextElementSibling;
                        results.push({ type: txt, name: nextCell ? nextCell.innerText?.trim() : '', type_upper: txt.toUpperCase() });
                    }
                }
            }
            return results;
        }""") or []
        if existing_docs:
            break
        if wait_attempt < 5:
            log.info("%s: Documents table empty (attempt %d/6), waiting...", oi, wait_attempt + 1)

    existing_hbl_count = sum(1 for d in existing_docs if 'HOUSE' in d.get('type_upper', ''))
    existing_mbl_count = sum(1 for d in existing_docs if 'MASTER' in d.get('type_upper', ''))
    log.info("%s: Documents — %d existing (HBL=%d, MBL=%d)", oi, len(existing_docs), existing_hbl_count, existing_mbl_count)

    file_map = _load_file_map(folder)
    file_map_lower = {k.lower(): v for k, v in file_map.items()}

    # ── Step 2: Build upload list ──
    uploads = []

    for i, hbl in enumerate(hbl_list):
        pdf_name = "HBL.pdf" if len(hbl_list) == 1 else f"HBL{i+1}.pdf"
        pdf_path = files_path / pdf_name
        if not pdf_path.exists():
            continue
        meta_hbl = file_map_lower.get(pdf_name.lower(), {})
        if isinstance(meta_hbl, dict):
            doc_name = (meta_hbl.get("doc_name") or "").strip()
            display_name = doc_name.rsplit(".", 1)[0] if "." in doc_name else (doc_name or pdf_name.rsplit(".", 1)[0])
        else:
            # legacy flat string
            original = meta_hbl
            if original and original.lower() != pdf_name.lower():
                display_name = original.rsplit(".", 1)[0] if "." in original else original
            else:
                bl_ref = (hbl.get("reference_number") or "").strip()
                display_name = bl_ref if bl_ref else pdf_name.rsplit(".", 1)[0]
        if any('HOUSE' in ed.get('type_upper', '') for ed in existing_docs):
            log.info("  House BL already exists — skipping")
            break
        uploads.append((str(pdf_path), "House BL", display_name, pdf_name, i))

    if mbl:
        for mbl_name in ["MBL.pdf", "MBL.PDF", "MBL1.pdf"]:
            pdf_path = files_path / mbl_name
            if not pdf_path.exists():
                continue
            meta_mbl = file_map_lower.get(mbl_name.lower(), {})
            if isinstance(meta_mbl, dict):
                doc_name = (meta_mbl.get("doc_name") or "").strip()
                display_name = doc_name.rsplit(".", 1)[0] if "." in doc_name else (doc_name or mbl_name.rsplit(".", 1)[0])
            else:
                original = meta_mbl
                if original and original.lower() != mbl_name.lower():
                    display_name = original.rsplit(".", 1)[0] if "." in original else original
                else:
                    display_name = mbl.get("reference_number") or mbl_name.rsplit(".", 1)[0]
            if any('MASTER' in ed.get('type_upper', '') for ed in existing_docs):
                log.info("  Master BL already exists — skipping")
                break
            uploads.append((str(pdf_path), "Master BL", display_name, mbl_name, None))
            break


    KNOWN_DOC_TYPES = {
    "additional files", "agent invoice", "arrival notice",
    "booking confirmation", "carrier documents", "commercial invoice",
    "container release", "email communication", "house bl", "master bl",
    "packing list", "proof of delivery", "shipping instructions",
    "waiver documents",
}
    # Scan for other PDFs
    for pdf_path in files_path.glob("*.[pP][dD][fF]"):
        fname       = pdf_path.name
        fname_lower = fname.lower()

        if "hbl" in fname_lower or "mbl" in fname_lower:
            continue

        meta = file_map_lower.get(fname_lower) or file_map.get(fname)

        if not meta or not isinstance(meta, dict):
            log.info("  Skipping '%s' — not in file_map (likely a duplicate/original file)", fname)
            continue

        raw_doc_type = (meta.get("doc_type") or "").strip()
        doc_name     = (meta.get("doc_name") or "").strip()

        # display_name = doc_name without extension
        display_name = doc_name.rsplit(".", 1)[0] if "." in doc_name else (doc_name or pdf_path.stem)

        # Pick dropdown type — fallback to Additional Files if not in known list
        type_label = raw_doc_type if raw_doc_type.lower() in KNOWN_DOC_TYPES else "Additional Files"

        # Use lowercase for comment text (e.g. "debit note" instead of "DEBIT NOTE")
        comment_text = (raw_doc_type if raw_doc_type else display_name).lower()

        if any(display_name.upper() in ed.get("name", "").upper() for ed in existing_docs):
            log.info("  '%s' already exists — skipping", display_name)
            continue

        log.info("  Queuing: %s → type='%s' name='%s' comment='%s'",
                fname, type_label, display_name, comment_text)
        uploads.append((str(pdf_path), type_label, display_name, pdf_path.name, None, comment_text))

    if not uploads:
        log.info("%s: All documents already present.", oi)
        return

    # ── Step 3: Upload missing documents (with retry) ──
    for upload_item in uploads:
        pdf_path_str  = upload_item[0]
        type_label    = upload_item[1]
        display_name  = upload_item[2]
        pdf_filename  = upload_item[3]
        hbl_index     = upload_item[4]
        extra_comment = upload_item[5] if len(upload_item) > 5 else ""
        log.info("%s: Uploading %s as '%s' name='%s'...", oi, pdf_filename, type_label, display_name)

        upload_success = False
        for attempt in range(1, 4):
            if attempt > 1:
                log.info("%s: Retry %d/3 for %s...", oi, attempt, pdf_filename)
                page.keyboard.press("Escape")
                page.wait_for_timeout(1000)
                try:
                    page.locator(".el-tabs__item", has_text="Documents").first.click(timeout=3000)
                except Exception:
                    pass
                page.wait_for_timeout(2000)

            apply_zoom(page)

            # ── Find + button ──
            plus_btn = None
            for sel in ["button.upload-button", "button:has(.el-icon-plus)"]:
                try:
                    c = page.locator(sel).first
                    if c.is_visible(timeout=2000):
                        plus_btn = c
                        break
                except Exception:
                    continue

            if not plus_btn:
                plus_btn_found = page.evaluate("""() => {
                    const b = document.querySelector('button.upload-button')
                        || [...document.querySelectorAll('button')]
                            .find(b => b.innerHTML.includes('icon-plus') && b.offsetParent !== null);
                    return !!b;
                }""")
                if plus_btn_found:
                    plus_btn = page.locator("button.upload-button").first

            if not plus_btn:
                log.warning("  Upload button not found (attempt %d)", attempt)
                continue

            # ── Intercept file chooser so OS explorer never opens ──
            dialog_appeared = False
            file_set = False

            try:
                with page.expect_file_chooser(timeout=5000) as fc_info:
                    plus_btn.click(timeout=5000)
                fc_info.value.set_files(pdf_path_str)
                page.wait_for_timeout(2000)
                file_set = True
                log.info("  File set via file chooser interceptor.")
                for _dw in range(12):
                    if page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                        dialog_appeared = True
                        break
                    page.wait_for_timeout(800)
            except Exception:
                for _dw in range(8):
                    if page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                        dialog_appeared = True
                        break
                    page.wait_for_timeout(800)

                if dialog_appeared and not file_set:
                    try:
                        page.locator(".el-dialog input[type='file']").last.set_input_files(pdf_path_str)
                        page.wait_for_timeout(1500)
                        file_set = True
                        log.info("  File set via hidden input inside dialog.")
                    except Exception as e:
                        log.warning("  Hidden input set_input_files failed: %s", e)
                        page.keyboard.press("Escape")
                        continue

            if not dialog_appeared:
                log.warning("  Dialog did not appear (attempt %d)", attempt)
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
                continue

            if not file_set:
                log.warning("  File was not set (attempt %d)", attempt)
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
                continue

            # ── Select Type dropdown ──
            page.wait_for_timeout(1000)

            type_opened = page.evaluate("""() => {
                const dialog = [...document.querySelectorAll('.el-dialog')]
                    .find(d => d.offsetParent !== null);
                if (!dialog) return false;
                const select = dialog.querySelector('.el-select');
                if (select) {
                    const inp = select.querySelector('input') || select.querySelector('.el-input');
                    if (inp) { inp.click(); return true; }
                    select.click(); return true;
                }
                const inp = dialog.querySelector('input.el-input__inner[readonly]');
                if (inp) { inp.click(); return true; }
                return false;
            }""")

            if type_opened:
                page.wait_for_timeout(1500)

                type_picked = page.evaluate("""(label) => {
                    const target = label.trim().toLowerCase();

                    // Strategy 1: el-select-dropdown items
                    const allDropdowns = [...document.querySelectorAll('.el-select-dropdown')]
                        .filter(d => d.offsetParent !== null);
                    for (const dd of allDropdowns) {
                        const items = dd.querySelectorAll('.el-select-dropdown__item, li');
                        for (const item of items) {
                            const txt = (item.querySelector('span') || item).textContent.trim().toLowerCase();
                            if (txt === target) { item.click(); return 'exact'; }
                        }
                        for (const item of items) {
                            const txt = (item.querySelector('span') || item).textContent.trim().toLowerCase();
                            if (txt.includes(target)) { item.click(); return 'partial'; }
                        }
                    }

                    // Strategy 2: Any visible option-like element
                    const candidates = [
                        ...document.querySelectorAll('.el-select-dropdown__item'),
                        ...document.querySelectorAll('[role="option"]'),
                        ...document.querySelectorAll('.el-scrollbar__view li'),
                        ...document.querySelectorAll('.el-popper li'),
                    ].filter(el => el.offsetParent !== null);

                    for (const el of candidates) {
                        const txt = el.textContent.trim().toLowerCase();
                        if (txt === target) { el.click(); return 'fallback_exact'; }
                    }
                    for (const el of candidates) {
                        const txt = el.textContent.trim().toLowerCase();
                        if (txt.includes(target)) { el.click(); return 'fallback_partial'; }
                    }

                    // Strategy 3: Brute force — any visible element with exact text
                    const all = [...document.querySelectorAll('li, span, div')]
                        .filter(el => el.offsetParent !== null
                                   && el.childElementCount <= 1
                                   && el.textContent.trim().toLowerCase() === target);
                    if (all.length > 0) { all[0].click(); return 'brute'; }

                    return 'not_found';
                }""", type_label)

                log.info("  Type pick result: %s for '%s'", type_picked, type_label)

                if type_picked == 'not_found':
                    try:
                        option = page.locator(f"text='{type_label}'").first
                        if option.is_visible(timeout=2000):
                            option.click()
                            log.info("  Type picked via Playwright text selector")
                    except Exception:
                        log.warning("  Type '%s' not found by any method", type_label)

                page.wait_for_timeout(800)
            else:
                log.warning("  Type dropdown could not be opened")

            # ── Set display name (skip inputs inside el-select) ──
            page.evaluate("""([name]) => {
                const dialog = [...document.querySelectorAll('.el-dialog')]
                    .find(d => d.offsetParent !== null);
                if (!dialog) return;
                const allInputs = [...dialog.querySelectorAll('input.el-input__inner')];
                const nameInp = allInputs.find(inp => {
                    if (inp.type === 'file') return false;
                    if (!inp.offsetParent) return false;
                    if (inp.closest('.el-select')) return false;
                    return true;
                });
                if (nameInp) {
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(nameInp, '');
                    nameInp.dispatchEvent(new Event('input', {bubbles: true}));
                    setter.call(nameInp, name);
                    nameInp.dispatchEvent(new Event('input', {bubbles: true}));
                    nameInp.dispatchEvent(new Event('change', {bubbles: true}));
                }
            }""", [display_name])
            page.wait_for_timeout(800)

            # ── Multi-HBL or Additional File comment ──
            # ── Multi-HBL or Additional File comment ──
            comment_text = ""
            if hbl_index is not None and len(hbl_list) > 1 and "HBL" in pdf_filename.upper():
                comment_text = f"HBL {hbl_index + 1}"
            elif extra_comment:
                comment_text = extra_comment  # doc_type from file_map for additional files

            log.info("  Comment to set: '%s'", comment_text)

            if comment_text:
                set_ok = page.evaluate("""(commentVal) => {
                    const dialog = [...document.querySelectorAll('.el-dialog')]
                        .find(d => d.offsetParent !== null);
                    if (!dialog) return 'no_dialog';
                    const ta = dialog.querySelector('textarea');
                    if (!ta) return 'no_textarea';
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLTextAreaElement.prototype, 'value').set;
                    setter.call(ta, commentVal);
                    ta.dispatchEvent(new Event('input', { bubbles: true }));
                    ta.dispatchEvent(new Event('change', { bubbles: true }));
                    return 'ok';
                }""", comment_text)
                log.info("  Comment set result: %s", set_ok)

            # ── Save ──
            saved = page.evaluate("""() => {
                const dialog = [...document.querySelectorAll('.el-dialog')]
                    .find(d => d.offsetParent !== null);
                if (!dialog) return false;
                const btns = dialog.querySelectorAll('button');
                for (const b of btns) {
                    if (b.innerText.trim().includes('Save')) {
                        b.click(); return true;
                    }
                }
                return false;
            }""")

            if not saved:
                log.warning("  Save button not found (attempt %d)", attempt)
                page.keyboard.press("Escape")
                continue

            page.wait_for_timeout(2500)

            # ── Dismiss OK confirmation ──
            try:
                ok = page.locator("button:has-text('OK'):visible").first
                if ok.is_visible(timeout=2000):
                    ok.click()
                    page.wait_for_timeout(1000)
            except Exception:
                pass

            # ── Verify dialog closed ──
            dialog_closed = False
            for _ in range(5):
                if not page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                    dialog_closed = True
                    break
                page.wait_for_timeout(1000)

            if dialog_closed:
                upload_success = True
                log.info("  Upload success: %s", pdf_filename)
                break
            else:
                log.warning("  Dialog still open after save — retrying")
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)

        if not upload_success:
            log.warning("  FAILED to upload: %s", pdf_filename)

    log.info("%s: Documents tab complete.", oi)