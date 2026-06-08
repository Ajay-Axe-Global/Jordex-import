"""
jordex/tabs/documents.py — Documents tab: upload HBL + MBL PDFs
================================================================
"""

import json
import time
from playwright.sync_api import Page

from config import cfg, get_logger
from jordex.helpers import is_empty_value, pick_dropdown_option

log = get_logger(__name__)


def _load_file_map(folder_name: str) -> dict:
    map_path = cfg.SHIPMENTS_DIR / folder_name / "file_map.json"
    if map_path.exists():
        try:
            with open(map_path, "r") as f: return json.load(f)
        except: pass
    return {}


def process_documents_tab(page: Page, oi: str, folder: str, hbl_list: list, mbl: dict, approve_mode: str):
    """Upload HBL and MBL PDFs only if not already present."""
    files_path = cfg.SHIPMENTS_DIR / folder / "files"

    log.info("%s: Opening Documents tab...", oi)
    try:
        tab = page.locator(".el-tabs__item", has_text="Documents").first
        if not tab.is_visible(timeout=3000):
            tab = page.get_by_role("tab", name="Documents")
        tab.click(); page.wait_for_timeout(3000)
    except Exception as e:
        log.warning("%s: Documents tab not found — %s", oi, e); return

    # Read existing documents
    existing_docs = []
    for wait in range(6):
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
            return results;
        }""") or []
        if existing_docs: break

    existing_hbl = sum(1 for d in existing_docs if 'HOUSE' in d.get('type_upper', ''))
    existing_mbl = sum(1 for d in existing_docs if 'MASTER' in d.get('type_upper', ''))

    file_map = _load_file_map(folder)
    file_map_lower = {k.lower(): v for k, v in file_map.items()}

    # Build upload list
    uploads = []

    for i, hbl in enumerate(hbl_list):
        pdf_name = "HBL.pdf" if len(hbl_list) == 1 else f"HBL{i+1}.pdf"
        pdf_path = files_path / pdf_name
        if not pdf_path.exists(): continue

        original = file_map_lower.get(pdf_name.lower(), "")
        if original and original.lower() != pdf_name.lower():
            display_name = original.rsplit(".", 1)[0]
        else:
            display_name = (hbl.get("reference_number") or "").strip() or pdf_name.rsplit(".", 1)[0]

        if any('HOUSE' in ed.get('type_upper', '') for ed in existing_docs):
            break

        uploads.append((str(pdf_path), "House", display_name, pdf_name, i))

    if mbl:
        for mbl_name in ["MBL.pdf", "MBL.PDF", "MBL1.pdf"]:
            pdf_path = files_path / mbl_name
            if not pdf_path.exists(): continue

            original = file_map_lower.get(mbl_name.lower(), "")
            if original and original.lower() != mbl_name.lower():
                display_name = original.rsplit(".", 1)[0]
            else:
                display_name = (mbl.get("reference_number") or mbl_name.rsplit(".", 1)[0])

            if any('MASTER' in ed.get('type_upper', '') for ed in existing_docs):
                break

            uploads.append((str(pdf_path), "Master", display_name, mbl_name, None))
            break

    if not uploads:
        log.info("%s: All documents already present.", oi); return

    # Upload each missing document
    for pdf_path_str, type_label, display_name, pdf_filename, hbl_index in uploads:
        log.info("%s: Uploading '%s' as '%s'...", oi, pdf_filename, type_label)
        upload_success = False

        for attempt in range(1, 4):
            if attempt > 1:
                page.keyboard.press("Escape"); page.wait_for_timeout(1000)
                try: page.locator(".el-tabs__item", has_text="Documents").first.click(timeout=3000)
                except: pass
                page.wait_for_timeout(2000)

            # Find + button
            plus_btn = None
            for sel in ["button.upload-button", "button:has(.el-icon-plus)"]:
                try:
                    c = page.locator(sel).first
                    if c.is_visible(timeout=2000): plus_btn = c; break
                except: continue

            if not plus_btn: continue

            # Click + and handle file chooser or dialog
            dialog_appeared = False
            file_set = False

            try:
                with page.expect_file_chooser(timeout=4000) as fc_info:
                    plus_btn.click(timeout=5000)
                fc_info.value.set_files(pdf_path_str)
                page.wait_for_timeout(1500); file_set = True
                for _ in range(10):
                    if page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                        dialog_appeared = True; break
                    page.wait_for_timeout(800)
            except:
                for _ in range(8):
                    if page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                        dialog_appeared = True; break
                    page.wait_for_timeout(800)

                if dialog_appeared:
                    try:
                        page.locator(".el-dialog input[type='file']").last.set_input_files(pdf_path_str)
                        page.wait_for_timeout(1500); file_set = True
                    except: continue

            if not dialog_appeared or not file_set: continue

            # Select Type dropdown
            page.evaluate("""() => {
                const dialog = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
                const inp = dialog?.querySelector('input.el-input__inner[readonly]');
                if (inp) inp.click();
            }""")
            page.wait_for_timeout(1000)
            pick_dropdown_option(page, type_label)
            page.wait_for_timeout(800)

            # Set display name
            page.evaluate("""([name]) => {
                const dialog = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
                const nameInp = [...(dialog?.querySelectorAll('input.el-input__inner') || [])]
                    .find(i => !i.readOnly && i.type !== 'file');
                if (nameInp) {
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    setter.call(nameInp, ''); nameInp.dispatchEvent(new Event('input', {bubbles:true}));
                    setter.call(nameInp, name); nameInp.dispatchEvent(new Event('input', {bubbles:true}));
                    nameInp.dispatchEvent(new Event('change', {bubbles:true}));
                }
            }""", [display_name])
            page.wait_for_timeout(1000)

            # Multi-HBL comment
            if len(hbl_list) > 1 and "HBL" in pdf_filename and hbl_index is not None:
                page.evaluate(f"""() => {{
                    const dialog = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
                    const ta = dialog?.querySelector('textarea');
                    if (ta) {{
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                        setter.call(ta, 'HBL {hbl_index + 1}');
                        ta.dispatchEvent(new Event('input', {{bubbles:true}}));
                    }}
                }}""")

            # Save
            saved = page.evaluate("""() => {
                const dialog = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
                if (!dialog) return false;
                const saveBtn = [...dialog.querySelectorAll('button')]
                    .find(b => b.innerText.trim().includes('Save'));
                if (saveBtn) { saveBtn.click(); return true; } return false;
            }""")
            if not saved: continue

            page.wait_for_timeout(2500)
            try:
                ok = page.locator("button:has-text('OK'):visible").first
                if ok.is_visible(timeout=2000): ok.click(); page.wait_for_timeout(1000)
            except: pass

            # Verify dialog closed
            dialog_closed = False
            for _ in range(5):
                if not page.evaluate("() => [...document.querySelectorAll('.el-dialog')].some(d => d.offsetParent !== null)"):
                    dialog_closed = True; break
                page.wait_for_timeout(1000)

            if dialog_closed:
                upload_success = True
                log.info("  Upload success: %s", pdf_filename); break
            else:
                page.keyboard.press("Escape"); page.wait_for_timeout(500)

        if not upload_success:
            log.warning("  FAILED to upload: %s", pdf_filename)

    log.info("%s: Documents tab complete.", oi)