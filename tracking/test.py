"""
hapag_test.py — Standalone Hapag-Lloyd Tracking Test (with Cloudflare Bypass)
==============================================================================
Hardcoded container: HLBU1442383

Uses StealthyFetcher (scrapling) with solve_cloudflare=True to bypass
the Cloudflare "Security Check" / "Verify you are human" page FIRST,
then navigates the new Hapag-Lloyd tracking page, scrapes events via
console JS, parses them, and prints the structured JSON result.

Flow:
  StealthyFetcher.fetch() → solves Cloudflare challenge automatically
    → page_action callback runs AFTER bypass
      → cookie consent ("Select All")
      → dismiss onboarding pop-ups ("Next" x3)
      → fill searchbox + navigate to tracking/#/{container}
      → wait for .hal-event elements
      → run console JS → parse → output JSON

Requirements:
    pip install scrapling playwright --break-system-packages
    playwright install chromium

Usage:
    python hapag_test.py
    python hapag_test.py TCNU1234567        # override container number
"""

import json
import re
import sys
import time
import logging
from concurrent.futures import ThreadPoolExecutor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════════════════
#  CONFIG
# ══════════════════════════════════════════════════════════════════════

CONTAINER = sys.argv[1] if len(sys.argv) > 1 else "HLBU1442383"
HAPAG_URL = "https://www.hapag-lloyd.com/solutions/tracking/#/"

# Set this to your Chrome/Chromium path if scrapling can't auto-detect.
# Examples:
#   Windows: r"C:\Program Files\Google\Chrome\Application\chrome.exe"
#   Linux:   "/usr/bin/google-chrome"
#   macOS:   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME_PATH = None   # None = auto-detect


# ── Console JS for the redesigned Hapag-Lloyd page ──
# Uses .hal-event rows with .hal-event__col cells (6 columns)
HAPAG_CONSOLE_JS = """() => {
    return [...document.querySelectorAll(".hal-event")].map(event => {
        const cols = event.querySelectorAll(".hal-event__col");
        return {
            status:    (cols[0] || {}).innerText.trim(),
            place:     (cols[1] || {}).innerText.trim(),
            date:      (cols[2] || {}).innerText.trim(),
            time:      (cols[3] || {}).innerText.trim(),
            transport: (cols[4] || {}).innerText.trim(),
            voyage:    (cols[5] || {}).innerText.trim()
        };
    }).filter(i => i.status);
}"""


# ══════════════════════════════════════════════════════════════════════
#  PARSER UTILITIES  (self-contained — no imports from tracking/)
# ══════════════════════════════════════════════════════════════════════

VOYAGE_RE = re.compile(r'^[A-Z0-9]*\d{2,}[A-Z0-9]*$')

MONTH_MAP = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}

CHINESE_PT_CITIES = {
    "SHANGHAI", "NINGBO", "QINGDAO", "YANTIAN", "XIAMEN", "SHEKOU",
    "SHENZHEN", "GUANGZHOU", "NANSHA", "TIANJIN", "DALIAN", "FUZHOU",
    "CHIWAN", "TAICANG", "HONG KONG", "HONGKONG", "XINGANG", "YANGSHAN",
}

CITY_EQUIVALENCES = {
    "YANGSHAN": "SHANGHAI", "WAIGAOQIAO": "SHANGHAI", "PUDONG": "SHANGHAI",
    "MAASVLAKTE": "ROTTERDAM", "EUROPOORT": "ROTTERDAM", "BOTLEK": "ROTTERDAM",
    "KWAI TSING": "HONG KONG", "KWAI CHUNG": "HONG KONG",
    "XINGANG": "TIANJIN",
}


def _split_vessel_voyage(raw: str) -> tuple:
    if not raw or not raw.strip():
        return None, None
    text = raw.strip()
    if " / " in text:
        parts = text.rsplit(" / ", 1)
        return parts[0].strip(), parts[1].strip()
    tokens = text.split()
    if len(tokens) >= 2:
        last = tokens[-1]
        if VOYAGE_RE.search(last):
            return " ".join(tokens[:-1]), last
    return text, None


def _parse_date(date_str: str) -> str | None:
    if not date_str or not date_str.strip():
        return None
    s = date_str.strip()
    m = re.match(r'(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})', s)
    if m:
        day = m.group(1).zfill(2)
        month = MONTH_MAP.get(m.group(2).lower()[:3], "00")
        return f"{day}-{month}-{m.group(3)}"
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r'(\d{2})/(\d{2})/(\d{4})', s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def _norm_city(city: str) -> str:
    if not city:
        return ""
    c = city.upper().strip()
    c = re.sub(r'\s*\([A-Z]{2}\)\s*$', '', c)
    c = re.sub(r'\s+PT$', '', c)
    for alias, canonical in CITY_EQUIVALENCES.items():
        if alias in c:
            return canonical
    return c


def _add_pt(city: str) -> str:
    if not city:
        return city
    upper = city.upper().strip()
    upper_clean = re.sub(r'\s*\([A-Z]{2}\)\s*$', '', upper)
    norm = _norm_city(upper_clean)
    base_name = norm.title()
    if norm in CHINESE_PT_CITIES or upper_clean in CHINESE_PT_CITIES:
        if not base_name.lower().endswith(" pt"):
            return base_name + " pt"
    return base_name


def _derive_status(events: list) -> str:
    if not events:
        return "Booked"
    last = events[-1]
    ev = (last.get("type") or last.get("event") or "").lower()
    if any(w in ev for w in ("deliver", "return", "empty container return",
                              "carrier release", "gate out from inbound")):
        return "Delivered"
    if any(w in ev for w in ("discharg", "unload")):
        return "Discharged"
    if any(w in ev for w in ("departure", "departed", "sailed", "in transit")):
        return "In Transit"
    if any(w in ev for w in ("load", "on board", "shipped")):
        return "Loaded"
    return "In Transit"


def _merge_segments(segments: list) -> list:
    if not segments or len(segments) <= 1:
        return segments
    merged = [segments[0]]
    for seg in segments[1:]:
        prev = merged[-1]
        if prev["vessel"] == seg["vessel"]:
            if seg.get("arrive_port"):
                prev["arrive_port"] = seg["arrive_port"]
                prev["arrive_terminal"] = seg.get("arrive_terminal")
                prev["arrive_date"] = seg.get("arrive_date")
            if seg.get("depart_date"):
                prev["depart_date"] = seg["depart_date"]
        else:
            merged.append(seg)
    return merged


# ══════════════════════════════════════════════════════════════════════
#  HAPAG PARSER
# ══════════════════════════════════════════════════════════════════════

def parse_hapag(raw: list, number: str) -> dict:
    """Parse Hapag-Lloyd console JSON → standard tracking dict."""
    if not raw:
        return {"error": "Empty Hapag console data"}

    _INLAND = {"truck", "rail", "barge", "waterway", "feeder", ""}
    events = []
    segments = []

    raw_sorted = sorted(raw, key=lambda r: (r.get("date") or "0000-00-00"))

    for item in raw_sorted:
        status = (item.get("status") or "").strip()
        place = (item.get("place") or "").strip().upper()
        date = _parse_date(item.get("date", ""))
        transport = (item.get("transport") or "").strip()
        voyage = (item.get("voyage") or "").strip()
        is_inland = transport.lower() in _INLAND

        vessel = None
        if not is_inland and transport:
            v_name, v_voy = _split_vessel_voyage(transport)
            vessel = v_name
            if not voyage and v_voy:
                voyage = v_voy

        ev = {
            "date": date, "city": place, "terminal": None,
            "type": status, "event": f"{status} | {place} | {transport}",
            "location": place, "vessel": vessel, "voyage": voyage,
            "is_vessel": not is_inland and bool(vessel),
            "mode": transport if is_inland and transport else None,
        }
        events.append(ev)

    # ── Build vessel segments ──
    current_seg = None
    for ev in events:
        if not ev["is_vessel"]:
            continue
        status_lower = (ev.get("type") or "").lower()

        if "loaded" in status_lower:
            if current_seg and current_seg["vessel"] != ev["vessel"]:
                segments.append(current_seg)
            current_seg = {
                "vessel": ev["vessel"], "voyage": ev["voyage"],
                "load_port": ev["city"], "load_terminal": None,
                "load_date": ev["date"], "depart_date": None,
                "arrive_port": None, "arrive_terminal": None,
                "arrive_date": None,
            }
        elif "depart" in status_lower:
            if current_seg and current_seg["vessel"] == ev["vessel"]:
                current_seg["depart_date"] = ev["date"]
            elif current_seg and current_seg["vessel"] != ev["vessel"]:
                segments.append(current_seg)
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": None,
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None,
                    "arrive_date": None,
                }
            elif not current_seg:
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": None,
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None,
                    "arrive_date": None,
                }
        elif "arrival" in status_lower or "arrived" in status_lower:
            if current_seg and current_seg["vessel"] == ev["vessel"]:
                current_seg["arrive_port"] = ev["city"]
                current_seg["arrive_date"] = ev["date"]
        elif "discharged" in status_lower:
            if current_seg and current_seg["vessel"] == ev["vessel"]:
                if not current_seg.get("arrive_port"):
                    current_seg["arrive_port"] = ev["city"]
                    current_seg["arrive_date"] = ev["date"]

    if current_seg:
        segments.append(current_seg)

    segments = _merge_segments(segments)
    if not segments:
        return {"error": "No vessel segments found in Hapag console data"}

    first = segments[0]
    last = segments[-1]
    pol = _add_pt(first["load_port"])
    pod = _add_pt(last["arrive_port"])
    pol_norm = _norm_city(first["load_port"])
    pod_norm = _norm_city(last["arrive_port"] or "")

    etd = first.get("depart_date") or first.get("load_date")
    for ev in events:
        ev_type = (ev.get("type") or "").lower()
        if _norm_city(ev.get("city", "")) == pol_norm and "depart" in ev_type:
            if "empty" not in ev_type and "gate" not in ev_type:
                etd = ev.get("date")

    result = {
        "carrier": "Hapag-Lloyd",
        "tracking_number": number,
        "status": _derive_status(events),
        "container_type": None,
        "pol": pol,
        "pol_terminal": first.get("load_terminal"),
        "etd": etd,
        "loaded_vessel": first["vessel"],
        "loaded_voyage": first["voyage"],
        "pod": pod,
        "pod_terminal": last.get("arrive_terminal"),
        "eta": last.get("arrive_date"),
        "arrival_vessel": last["vessel"],
        "arrival_voyage": last["voyage"],
        "direct": len(segments) == 1,
        "transshipments": [],
        "pre_carriage": [],
        "carrier_on_carriage": [],
        "all_events": events,
    }

    # ── Transshipments ──
    for i in range(1, len(segments)):
        prev = segments[i - 1]
        curr = segments[i]
        ts_port = _add_pt(curr["load_port"] or prev.get("arrive_port") or "")
        result["transshipments"].append({
            "port": ts_port, "terminal": None,
            "eta": prev.get("arrive_date"),
            "etd": curr.get("depart_date") or curr.get("load_date"),
            "vessel_in": prev["vessel"], "voyage_in": prev["voyage"],
            "vessel_out": curr["vessel"], "voyage_out": curr["voyage"],
        })

    # Merge same-city transshipments
    if len(result["transshipments"]) >= 2:
        merged_ts = [result["transshipments"][0]]
        for ts in result["transshipments"][1:]:
            prev_ts = merged_ts[-1]
            if _norm_city(prev_ts["port"]) == _norm_city(ts["port"]):
                prev_ts["etd"] = ts["etd"]
                prev_ts["vessel_out"] = ts["vessel_out"]
                prev_ts["voyage_out"] = ts["voyage_out"]
            else:
                merged_ts.append(ts)
        result["transshipments"] = merged_ts

    ts_cities_norm = {_norm_city(ts["port"]) for ts in result["transshipments"]}

    # ── Pre-carriage ──
    for ev in events:
        if ev.get("is_vessel"):
            break
        ev_city = _norm_city(ev.get("city", ""))
        if ev_city and ev_city != pol_norm and ev_city not in ts_cities_norm:
            dep_date = None
            for ev2 in events:
                if (_norm_city(ev2.get("city", "")) == ev_city
                        and "depart" in (ev2.get("type") or "").lower()):
                    dep_date = ev2.get("date")
            result["pre_carriage"] = [{
                "receipt_place": ev.get("city", "").title(),
                "departure_date": dep_date or ev.get("date"),
                "departure_terminal": None,
                "transport_mode": ev.get("mode") or "Truck",
            }]
            break

    # ── On-carriage ──
    past_last_vessel = False
    for ev in events:
        if ev.get("is_vessel"):
            past_last_vessel = False
        if (ev.get("is_vessel") and ev.get("city")
                and _norm_city(ev["city"]) == pod_norm
                and "arrival" in (ev.get("type") or "").lower()):
            past_last_vessel = True
            continue
        if past_last_vessel and not ev.get("is_vessel"):
            ev_city = _norm_city(ev.get("city", ""))
            if ev_city and ev_city != pod_norm and ev_city not in ts_cities_norm:
                mode = "Truck"
                ev_mode = (ev.get("mode") or "").lower()
                if "waterway" in ev_mode: mode = "Waterway"
                elif "barge" in ev_mode: mode = "Barge"
                elif "rail" in ev_mode: mode = "Rail"
                result["carrier_on_carriage"].append({
                    "arrival_place": ev.get("city", "").title(),
                    "arrival_date": ev.get("date"),
                    "transport_mode": mode,
                })
                break

    return result


# ══════════════════════════════════════════════════════════════════════
#  STEALTH NAVIGATION  (StealthyFetcher — bypasses Cloudflare)
# ══════════════════════════════════════════════════════════════════════

def run_test():
    """
    Uses scrapling's StealthyFetcher to:
      1. Bypass Cloudflare "Verify you are human" challenge
      2. Navigate the new Hapag-Lloyd tracking page
      3. Scrape events via console JS
      4. Parse and return structured result
    """
    from scrapling.fetchers import StealthyFetcher

    final_result = {"error": "Test never completed"}
    raw_console = []

    def stealth_action(page):
        """
        Runs INSIDE the StealthyFetcher context AFTER Cloudflare
        has been automatically solved. The page is already past
        the security check when this callback is invoked.
        """
        nonlocal final_result, raw_console

        try:
            page.set_viewport_size({"width": 1280, "height": 720})
            log.info("✅ Cloudflare bypassed — inside stealth_action")
            time.sleep(2)

            # ────────────────────────────────────────────────
            # Step 1: Cookie consent — "Select All"
            # ────────────────────────────────────────────────
            log.info("Step 1: Cookie consent...")
            try:
                btn = page.get_by_role('button', name='Select All')
                if btn.is_visible(timeout=5000):
                    btn.click()
                    log.info("  ✅ Clicked 'Select All'")
                    time.sleep(1.5)
            except:
                for sel in ['button:has-text("Accept all")',
                            'button:has-text("Confirm my choices")',
                            'button:has-text("I agree")']:
                    try:
                        b = page.locator(sel).first
                        if b.is_visible():
                            b.click(); time.sleep(1); break
                    except:
                        pass

            # ────────────────────────────────────────────────
            # Step 2: Dismiss onboarding pop-ups ("Next" x3+)
            # ────────────────────────────────────────────────
            log.info("Step 2: Dismissing onboarding pop-ups...")
            for i in range(5):
                try:
                    nxt = page.get_by_role('button', name='Next')
                    if nxt.is_visible(timeout=2000):
                        nxt.click()
                        log.info("  ✅ Clicked 'Next' (%d)", i + 1)
                        time.sleep(1)
                    else:
                        break
                except:
                    break

            for name in ['Skip', 'Close', 'OK', 'Got it', 'Done']:
                try:
                    b = page.get_by_role('button', name=name)
                    if b.is_visible(timeout=1000):
                        b.click(); time.sleep(0.5)
                except:
                    pass

            time.sleep(2)

            # ────────────────────────────────────────────────
            # Step 3: Fill searchbox with container number
            # ────────────────────────────────────────────────
            log.info("Step 3: Filling searchbox with %s...", CONTAINER)
            try:
                sb = page.get_by_role(
                    'searchbox', name='Container, Booking or B/L No.'
                )
                sb.wait_for(state="visible", timeout=10000)
                sb.click(); sb.fill(CONTAINER)
                log.info("  ✅ Searchbox filled")
                time.sleep(1)
            except Exception as e:
                log.warning("  Searchbox not found (%s) — trying fallback", e)
                try:
                    page.locator(
                        'input[type="text"]:visible, '
                        'input[type="search"]:visible'
                    ).first.fill(CONTAINER)
                except:
                    pass

            # ────────────────────────────────────────────────
            # Step 4: Navigate to direct tracking URL
            # ────────────────────────────────────────────────
            tracking_url = (
                f"https://www.hapag-lloyd.com/solutions/tracking/#/{CONTAINER}"
            )
            log.info("Step 4: Navigating to %s", tracking_url)
            page.goto(
                tracking_url,
                wait_until="domcontentloaded",
                timeout=30000
            )
            time.sleep(3)

            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except:
                pass

            # ────────────────────────────────────────────────
            # Step 5: Wait for results (.hal-event)
            # ────────────────────────────────────────────────
            log.info("Step 5: Waiting for .hal-event elements...")

            # Double-click container row if it shows up
            try:
                el = page.get_by_text(CONTAINER).first
                if el.is_visible(timeout=3000):
                    el.dblclick()
                    log.info("  ✅ Double-clicked container row")
                    time.sleep(3)
            except:
                pass

            # Poll for .hal-event
            found = False
            for tick in range(20):
                try:
                    cnt = page.locator('.hal-event').count()
                    if cnt > 0:
                        log.info("  ✅ Found %d .hal-event elements", cnt)
                        found = True
                        break
                except:
                    pass
                time.sleep(1)

            if not found:
                log.warning("  ⚠ No .hal-event after 20s")
                time.sleep(3)

            # Scroll to load all
            try:
                page.evaluate(
                    "window.scrollTo(0, document.body.scrollHeight)"
                )
            except:
                pass
            time.sleep(2)

            # ────────────────────────────────────────────────
            # Step 6: Screenshot
            # ────────────────────────────────────────────────
            page.screenshot(
                path="hapag_test_screenshot.png", full_page=True
            )
            log.info("📸 Screenshot saved: hapag_test_screenshot.png")

            # ────────────────────────────────────────────────
            # Step 7: Run console JS
            # ────────────────────────────────────────────────
            log.info("Step 7: Running console JS...")
            raw_json = page.evaluate(HAPAG_CONSOLE_JS)
            raw_console.extend(raw_json or [])

            if not raw_json:
                log.warning("❌ Console JS returned empty")
                html = page.content()
                with open("hapag_test_debug.html", "w",
                          encoding="utf-8") as f:
                    f.write(html)
                log.info("  Debug HTML: hapag_test_debug.html")
                final_result = {
                    "error": "Console JS returned empty — "
                             "no .hal-event elements found on page"
                }
                return

            log.info("✅ Console JS returned %d event(s)", len(raw_json))

            # ────────────────────────────────────────────────
            # Step 8: Parse
            # ────────────────────────────────────────────────
            log.info("Step 8: Parsing console data...")
            final_result = parse_hapag(raw_json, CONTAINER)

        except Exception as e:
            log.error("❌ stealth_action failed: %s", e, exc_info=True)
            final_result = {"error": f"stealth_action exception: {e}"}
            try:
                page.screenshot(
                    path="hapag_test_error.png", full_page=True
                )
            except:
                pass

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
            if CHROME_PATH:
                kw["executable_path"] = CHROME_PATH

            log.info(
                "🚀 Launching StealthyFetcher "
                "(solve_cloudflare=True)..."
            )
            StealthyFetcher.fetch(HAPAG_URL, **kw)

        except Exception as e:
            log.error("❌ StealthyFetcher.fetch() failed: %s", e)
            final_result = {"error": f"Scrapling error: {e}"}

    # ── Run with retries + timeout (same pattern as production code) ──
    with ThreadPoolExecutor(max_workers=1) as ex:
        for attempt in range(3):
            log.info("=" * 60)
            log.info("  ATTEMPT %d / 3", attempt + 1)
            log.info("=" * 60)
            try:
                ex.submit(_run).result(timeout=300)
                if "error" not in final_result:
                    break
                log.warning(
                    "Attempt %d failed: %s",
                    attempt + 1, final_result.get("error")
                )
            except Exception as e:
                final_result = {
                    "error": f"Attempt {attempt+1} timed out: {e}"
                }
                log.error("Attempt %d exception: %s", attempt + 1, e)
            time.sleep(2)

    return final_result, raw_console


# ══════════════════════════════════════════════════════════════════════
#  MAIN
# ══════════════════════════════════════════════════════════════════════

def main():
    print()
    print("=" * 70)
    print("  HAPAG-LLOYD TRACKING TEST  (with Cloudflare Bypass)")
    print(f"  Container: {CONTAINER}")
    print("=" * 70)
    print()

    result, raw_console = run_test()

    # ── Raw console data ──
    if raw_console:
        print(f"\n✅ Console JS returned {len(raw_console)} event(s)")
        print("\n── Raw Console Data ──")
        print(json.dumps(raw_console, indent=2, ensure_ascii=False))

    # ── Parsed result ──
    if "error" in result:
        print(f"\n❌ FAILED: {result['error']}")
    else:
        display = {k: v for k, v in result.items() if k != "all_events"}
        print("\n── Parsed Tracking Result ──")
        print(json.dumps(display, indent=2, ensure_ascii=False))

        print(f"\n── Summary ──")
        print(f"  Carrier:        {result.get('carrier')}")
        print(f"  Container:      {result.get('tracking_number')}")
        print(f"  Status:         {result.get('status')}")
        print(f"  POL:            {result.get('pol')}")
        print(f"  ETD:            {result.get('etd')}")
        print(f"  Loaded Vessel:  "
              f"{result.get('loaded_vessel')} / "
              f"{result.get('loaded_voyage')}")
        print(f"  POD:            {result.get('pod')}")
        print(f"  ETA:            {result.get('eta')}")
        print(f"  Arrival Vessel: "
              f"{result.get('arrival_vessel')} / "
              f"{result.get('arrival_voyage')}")
        print(f"  Direct:         {result.get('direct')}")

        ts = result.get("transshipments", [])
        print(f"  Transshipments: {len(ts)}")
        for i, t in enumerate(ts):
            print(
                f"    TS {i+1}: {t.get('port')} | "
                f"{t.get('vessel_in')} → {t.get('vessel_out')} | "
                f"ETA {t.get('eta')} ETD {t.get('etd')}"
            )

        pc = result.get("pre_carriage", [])
        if pc:
            print(
                f"  Pre-carriage:   {pc[0].get('receipt_place')} "
                f"({pc[0].get('transport_mode')})"
            )
        oc = result.get("carrier_on_carriage", [])
        if oc:
            print(
                f"  On-carriage:    {oc[0].get('arrival_place')} "
                f"({oc[0].get('transport_mode')})"
            )

        print(
            f"\n  All Events:     "
            f"{len(result.get('all_events', []))} event(s)"
        )

    # ── Save result JSON ──
    output_path = "hapag_test_result.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    print(f"\n💾 Full result saved: {output_path}")

    print()
    print("=" * 70)
    print("  TEST COMPLETE")
    print("=" * 70)

    sys.exit(1 if "error" in result else 0)


if __name__ == "__main__":
    main()