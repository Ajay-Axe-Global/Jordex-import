# """
# tracking/console_parser.py — Deterministic console JSON → standard tracking JSON
# =================================================================================
# Replaces Gemini Vision for 6 carriers: Maersk, Hapag, ONE, Yang Ming, HMM, MSC.
# Zero AI calls. Pure Python parsing.

# Usage:
#     from tracking.console_parser import parse_console, CONSOLE_JS, CONSOLE_CARRIERS
    
#     raw = page.evaluate(CONSOLE_JS["Maersk"])
#     result = parse_console("Maersk", raw, tracking_number)
# """

# import re
# import logging
# from datetime import datetime

# log = logging.getLogger(__name__)

# # ══════════════════════════════════════════════════════════════════════
# #  CONSOLE JS SCRIPTS (run via page.evaluate)
# # ══════════════════════════════════════════════════════════════════════

# CONSOLE_JS = {
#     "Maersk": """() => {
#         return [...document.querySelectorAll('.transport-plan__list__item')]
#             .map(item => ({
#                 location: (item.querySelector('[data-test="location-name"]') || {}).innerText || '',
#                 milestone: (item.querySelector('[data-test="milestone"] span') || {}).innerText || '',
#                 date: (item.querySelector('[data-test="milestone-date"]') || {}).innerText || ''
#             })).filter(i => i.milestone);
#     }""",

#     "Hapag-Lloyd": """() => {
#     return [...document.querySelectorAll('tbody tr')]
#         .map(row => {
#             const cells = [...row.children];
#             if (cells.length !== 6) return null;
#             const date = (cells[2] || {}).innerText.trim();
#             if (!/^\\d{4}-\\d{2}-\\d{2}$/.test(date)) return null;
#             return {
#                 status: cells[0].innerText.trim(),
#                 place: cells[1].innerText.trim(),
#                 date: date,
#                 time: cells[3].innerText.trim(),
#                 transport: cells[4].innerText.trim(),
#                 voyage: cells[5].innerText.trim()
#             };
#         })
#         .filter(Boolean);
#     }""",

#     "ONE": """() => {
#         const rows = document.querySelectorAll('#sailing-table-wrap > div[class*="body"]');
#         return [...rows].map(body => {
#             const vessel = (body.querySelector('a[href*="vessel-schedule"]') || {}).textContent || '';
#             const loading = (body.querySelector('div[class*="port-of-loading"]') || {}).textContent || '';
#             const discharge = (body.querySelector('div[class*="port-of-discharge"]') || {}).textContent || '';
#             const dates = [...body.querySelectorAll('div[class*="EventDate"] span')].map(x => x.textContent.trim());
#             return { vessel: vessel.trim(), loading: loading.trim(), discharge: discharge.trim(),
#                      departureDate: dates[0] || '', departureTime: dates[1] || '',
#                      arrivalDate: dates[2] || '', arrivalTime: dates[3] || '' };
#         });
#     }""",

#     "Yang Ming": """() => {
#         return [...document.querySelectorAll('tbody tr')].map(row => {
#             const cells = row.querySelectorAll('td');
#             if (cells.length < 5) return null;
#             return {
#                 dateTime: (cells[0] || {}).innerText.trim(),
#                 status: (cells[1] || {}).innerText.trim(),
#                 location: (cells[2] || {}).innerText.trim(),
#                 destination: (cells[3] || {}).innerText.trim(),
#                 transport: (cells[4] || {}).innerText.trim()
#             };
#         }).filter(Boolean);
#     }""",

#     "HMM": """() => {
#         const table = [...document.querySelectorAll('table')]
#             .find(t => t.textContent.includes('Vessel / Voyage') &&
#                        t.textContent.includes('Loading Port'));
#         if (!table) return [];
#         return [...table.querySelectorAll('tbody tr')].map(row => {
#             const cells = row.querySelectorAll('td');
#             return {
#                 vesselVoyage: (cells[0] || {}).innerText.trim(),
#                 route: (cells[1] || {}).innerText.trim(),
#                 loadingPort: (cells[2] || {}).innerText.trim(),
#                 departure: (cells[3] || {}).innerText.trim(),
#                 dischargingPort: (cells[4] || {}).innerText.trim(),
#                 arrival: (cells[5] || {}).innerText.trim()
#             };
#         });
#     }""",

#     "MSC": """() => {
#         return [...document.querySelectorAll('.msc-flow-tracking__port')]
#             .map(port => {
#                 const cells = port.querySelectorAll('.msc-flow-tracking__cell');
#                 if (cells.length < 6) return null;
#                 return {
#                     date: (cells[1] || {}).innerText.trim(),
#                     location: (cells[2] || {}).innerText.trim(),
#                     description: (cells[3] || {}).innerText.trim(),
#                     vessel: (cells[4] || {}).innerText.trim(),
#                     equipment: (cells[5] || {}).innerText.trim()
#                 };
#             }).filter(Boolean);
#     }""",
# }

# CONSOLE_CARRIERS = set(CONSOLE_JS.keys())


# # ══════════════════════════════════════════════════════════════════════
# #  SHARED UTILITIES
# # ══════════════════════════════════════════════════════════════════════

# VOYAGE_RE = re.compile(r'^[A-Z0-9]*\d{2,}[A-Z0-9]*$')

# CHINESE_PT_CITIES = {
#     "SHANGHAI", "NINGBO", "QINGDAO", "YANTIAN", "XIAMEN", "SHEKOU",
#     "SHENZHEN", "GUANGZHOU", "NANSHA", "TIANJIN", "DALIAN", "FUZHOU",
#     "CHIWAN", "TAICANG", "HONG KONG", "HONGKONG",
#     "XINGANG",  # Tianjin port area
#     "YANGSHAN",  # Shanghai port area
# }

# CITY_EQUIVALENCES = {
#     "YANGSHAN": "SHANGHAI", "WAIGAOQIAO": "SHANGHAI", "PUDONG": "SHANGHAI",
#     "MAASVLAKTE": "ROTTERDAM", "EUROPOORT": "ROTTERDAM", "BOTLEK": "ROTTERDAM",
#     "KWAI TSING": "HONG KONG", "KWAI CHUNG": "HONG KONG",
#     "XINGANG": "TIANJIN",
#     "ANTWERP": "ANTWERPEN", "ANTWREP": "ANTWERPEN",
# }

# YARD_EVENTS = {
#     "gate in", "gate out", "gate out empty", "gate in empty",
#     "empty to shipper", "empty container release", "received at origin",
#     "export received at cy", "gate in to outbound terminal",
#     "gate out from inbound terminal",
# }

# MONTH_MAP = {
#     "jan": "01", "feb": "02", "mar": "03", "apr": "04", "may": "05", "jun": "06",
#     "jul": "07", "aug": "08", "sep": "09", "oct": "10", "nov": "11", "dec": "12",
# }


# def _split_vessel_voyage(raw: str) -> tuple:
#     """Split vessel+voyage from any format. Returns (vessel, voyage)."""
#     if not raw or not raw.strip():
#         return None, None

#     text = raw.strip()

#     # Format: "VESSEL (VOYAGE)" — Yang Ming style
#     paren_match = re.match(r'^(.+?)\s*\(([^)]+)\)\s*$', text)
#     if paren_match:
#         vessel_part = paren_match.group(1).strip()
#         inside = paren_match.group(2).strip()
#         # Check if inside is a voyage code (not an operator code like OOLT)
#         if VOYAGE_RE.search(inside):
#             return vessel_part, inside
#         # ONE format: "ONE OLYMPUS 081W (OOLT)" — voyage before parens
#         # Strip the operator code, then split vessel+voyage from vessel_part
#         pass  # fall through to regex split below on vessel_part
#         text = vessel_part

#     # Format: "VESSEL / VOYAGE" — Maersk style
#     if " / " in text:
#         parts = text.rsplit(" / ", 1)
#         vessel = parts[0].strip()
#         voyage_candidate = parts[1].strip()
#         if VOYAGE_RE.search(voyage_candidate):
#             return vessel, voyage_candidate
#         return vessel, voyage_candidate  # return anyway

#     # Format: "VESSEL VOYAGE" — space-separated, voyage is last token matching regex
#     tokens = text.split()
#     if len(tokens) >= 2:
#         last = tokens[-1]
#         if VOYAGE_RE.search(last):
#             return " ".join(tokens[:-1]), last

#     return text, None


# def _parse_date(date_str: str) -> str | None:
#     """Normalize any date format to DD-MM-YYYY."""
#     if not date_str or not date_str.strip():
#         return None

#     s = date_str.strip()

#     # "DD Mon YYYY HH:MM" — Maersk
#     m = re.match(r'(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})', s)
#     if m:
#         day = m.group(1).zfill(2)
#         month = MONTH_MAP.get(m.group(2).lower()[:3], "00")
#         return f"{day}-{month}-{m.group(3)}"

#     # "YYYY-MM-DD" or "YYYY-MM-DD HH:MM"
#     m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
#     if m:
#         return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

#     # "YYYY/MM/DD" or "YYYY/MM/DD HH:MM" — Yang Ming
#     m = re.match(r'(\d{4})/(\d{2})/(\d{2})', s)
#     if m:
#         return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

#     # "DD/MM/YYYY" — MSC
#     m = re.match(r'(\d{2})/(\d{2})/(\d{4})', s)
#     if m:
#         return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

#     return None


# def _extract_city_terminal(location: str) -> tuple:
#     """Extract (city, terminal) from 'CITY\\nTERMINAL' or 'CITY - TERMINAL'."""
#     if not location:
#         return None, None

#     loc = location.strip()

#     # "CITY\nTERMINAL" — Maersk
#     if "\n" in loc:
#         parts = loc.split("\n", 1)
#         return parts[0].strip().upper(), parts[1].strip()

#     # "CITY - Terminal Name" — Yang Ming, Hapag
#     if " - " in loc:
#         parts = loc.split(" - ", 1)
#         return parts[0].strip().upper(), parts[1].strip()

#     # "City, Country" — ONE, HMM
#     if ", " in loc:
#         return loc.split(",")[0].strip().upper(), None

#     return loc.strip().upper(), None


# def _norm_city(city: str) -> str:
#     """Normalize city name for comparison."""
#     if not city:
#         return ""
#     c = city.upper().strip()
#     # Apply equivalences
#     for alias, canonical in CITY_EQUIVALENCES.items():
#         if alias in c:
#             return canonical
#     return c


# def _add_pt(city: str) -> str:
#     """Add 'pt' suffix for Chinese ports."""
#     if not city:
#         return city
#     upper = city.upper().strip()
#     norm = _norm_city(upper)
#     base_name = norm.title()
#     if norm in CHINESE_PT_CITIES or upper in CHINESE_PT_CITIES:
#         # Don't double-add
#         if not base_name.lower().endswith(" pt"):
#             return base_name + " pt"
#     return base_name


# def _is_yard_event(event_text: str) -> bool:
#     """Check if an event is a yard/terminal operation (not vessel movement)."""
#     if not event_text:
#         return True
#     lower = event_text.lower().strip()
#     return any(ye in lower for ye in YARD_EVENTS)


# def _derive_status(events: list) -> str:
#     """Derive shipment status from the latest event."""
#     if not events:
#         return "Booked"
#     last = events[-1]
#     ev = (last.get("type") or last.get("event") or "").lower()
#     if any(w in ev for w in ("deliver", "return", "empty container return", "carrier release", "gate out from inbound")):
#         return "Delivered"
#     if any(w in ev for w in ("discharg", "unload")):
#         return "Discharged"
#     if any(w in ev for w in ("departure", "departed", "sailed", "in transit")):
#         return "In Transit"
#     if any(w in ev for w in ("load", "on board", "shipped")):
#         return "Loaded" if not any(w in ev for w in ("departure",)) else "In Transit"
#     return "In Transit"


# def _build_result(carrier: str, number: str, segments: list, events: list) -> dict:
#     """
#     Build standard tracking JSON from vessel segments.
#     Each segment: {vessel, voyage, load_port, load_terminal, load_date,
#                    arrive_port, arrive_terminal, arrive_date, depart_date}
#     """
#     if not segments:
#         return {"error": "No vessel segments found in console data"}

#     first = segments[0]
#     last = segments[-1]

#     pol = _add_pt(first["load_port"])
#     pod = _add_pt(last["arrive_port"])

#     # ETD: prefer depart_date over load_date
#     etd = first.get("depart_date") or first.get("load_date")

#     # Robust ETD fallback: if we have explicit departure at POL, use it
#     pol_norm = _norm_city(first["load_port"])
#     for ev in events:
#         ev_type = (ev.get("type") or "").lower()
#         if _norm_city(ev.get("city", "")) == pol_norm and "depart" in ev_type:
#             # Ignore gate/yard departures like "empty container departed"
#             if "empty" not in ev_type and "gate" not in ev_type:
#                 etd = ev.get("date")

#     result = {
#         "carrier": carrier,
#         "tracking_number": number,
#         "status": _derive_status(events),
#         "container_type": None,
#         "pol": pol,
#         "pol_terminal": first.get("load_terminal"),
#         "etd": etd,
#         "loaded_vessel": first["vessel"],
#         "loaded_voyage": first["voyage"],
#         "pod": pod,
#         "pod_terminal": last.get("arrive_terminal"),
#         "eta": last.get("arrive_date"),
#         "arrival_vessel": last["vessel"],
#         "arrival_voyage": last["voyage"],
#         "direct": len(segments) == 1,
#         "transshipments": [],
#         "pre_carriage": [],
#         "carrier_on_carriage": [],
#         "all_events": events,
#     }

#     # Build transshipments from segment boundaries
#     for i in range(1, len(segments)):
#         prev = segments[i - 1]
#         curr = segments[i]
#         ts_port = _add_pt(curr["load_port"])
#         result["transshipments"].append({
#             "port": ts_port,
#             "terminal": curr.get("load_terminal"),
#             "eta": prev.get("arrive_date"),
#             "etd": curr.get("depart_date") or curr.get("load_date"),
#             "vessel_in": prev["vessel"],
#             "voyage_in": prev["voyage"],
#             "vessel_out": curr["vessel"],
#             "voyage_out": curr["voyage"],
#         })

#     # Pre-carriage: events before first vessel load at a different city
#     pol_norm = _norm_city(first["load_port"])
#     for ev in events:
#         if ev.get("is_vessel"):
#             break  # reached first vessel event
#         ev_city = _norm_city(ev.get("city", ""))
#         if ev_city and ev_city != pol_norm:
#             # Find departure event at this city
#             dep_date = None
#             for ev2 in events:
#                 if _norm_city(ev2.get("city", "")) == ev_city and "depart" in (ev2.get("type") or "").lower():
#                     dep_date = ev2.get("date")
#             result["pre_carriage"] = [{
#                 "receipt_place": ev.get("city", "").title(),
#                 "departure_date": dep_date or ev.get("date"),
#                 "departure_terminal": ev.get("terminal"),
#                 "transport_mode": ev.get("mode") or "Truck",
#             }]
#             break

#     # On-carriage: events after last vessel arrival at a different city
#     pod_norm = _norm_city(last["arrive_port"])
#     found_last_arrival = False
#     for ev in reversed(events):
#         if ev.get("is_vessel") and "arrival" in (ev.get("type") or "").lower():
#             found_last_arrival = True
#             continue
#         if found_last_arrival:
#             continue  # we're scanning backwards, skip vessel events
#     # Forward scan after last vessel arrival
#     past_last_vessel = False
#     for ev in events:
#         if ev.get("is_vessel"):
#             past_last_vessel = False  # reset — we haven't passed the LAST vessel event yet
#         if ev.get("is_vessel") and ev.get("city") and _norm_city(ev["city"]) == pod_norm:
#             if "arrival" in (ev.get("type") or "").lower():
#                 past_last_vessel = True
#                 continue
#         if past_last_vessel and not ev.get("is_vessel"):
#             ev_city = _norm_city(ev.get("city", ""))
#             if ev_city and ev_city != pod_norm:
#                 mode = "Truck"
#                 term = (ev.get("terminal") or "").lower()
#                 ev_mode = (ev.get("mode") or "").lower()
#                 if "waterway" in ev_mode or "waterway" in term:
#                     mode = "Waterway"
#                 elif "barge" in ev_mode or "barge" in term:
#                     mode = "Barge"
#                 elif "rail" in ev_mode or "rail" in term:
#                     mode = "Rail"
#                 result["carrier_on_carriage"].append({
#                     "arrival_place": ev.get("city", "").title(),
#                     "arrival_date": ev.get("date"),
#                     "transport_mode": mode,
#                 })
#                 break  # only first on-carriage destination

#     # ── Voyage validation: ensure non-None when vessel exists ──
#     if result.get("loaded_vessel") and not result.get("loaded_voyage"):
#         if segments and segments[0].get("voyage"):
#             result["loaded_voyage"] = segments[0]["voyage"]
#         else:
#             for ev in events:
#                 if ev.get("is_vessel") and ev.get("voyage"):
#                     result["loaded_voyage"] = ev["voyage"]
#                     break

#     if result.get("arrival_vessel") and not result.get("arrival_voyage"):
#         if segments and segments[-1].get("voyage"):
#             result["arrival_voyage"] = segments[-1]["voyage"]
#         else:
#             for ev in reversed(events):
#                 if ev.get("is_vessel") and ev.get("voyage"):
#                     result["arrival_voyage"] = ev["voyage"]
#                     break

#     # ── Transshipment voyage validation ──
#     for ts in result.get("transshipments", []):
#         if ts.get("vessel_in") and not ts.get("voyage_in"):
#             for seg in segments:
#                 if seg["vessel"] == ts["vessel_in"] and seg.get("voyage"):
#                     ts["voyage_in"] = seg["voyage"]
#                     break
#         if ts.get("vessel_out") and not ts.get("voyage_out"):
#             for seg in segments:
#                 if seg["vessel"] == ts["vessel_out"] and seg.get("voyage"):
#                     ts["voyage_out"] = seg["voyage"]
#                     break

#     return result


# # ══════════════════════════════════════════════════════════════════════
# #  MAERSK PARSER
# # ══════════════════════════════════════════════════════════════════════

# def _parse_maersk(raw: list, number: str) -> dict:
#     """Parse Maersk console JSON → standard tracking dict."""
#     if not raw:
#         return {"error": "Empty Maersk console data"}

#     events = []
#     segments = []
#     current_location = None
#     current_terminal = None

#     # Propagate location forward (Maersk only shows location on first event at that port)
#     for item in raw:
#         loc = (item.get("location") or "").strip()
#         if loc:
#             city, terminal = _extract_city_terminal(loc)
#             current_location = city
#             current_terminal = terminal

#         milestone = (item.get("milestone") or "").strip()
#         date = _parse_date(item.get("date", ""))
#         lower = milestone.lower()

#         # Extract vessel from milestone text
#         vessel, voyage = None, None
#         is_vessel_event = False

#         # "Load on VESSEL / VOYAGE"
#         load_match = re.match(r'Load on\s+(.+)', milestone, re.I)
#         if load_match:
#             vessel, voyage = _split_vessel_voyage(load_match.group(1))
#             is_vessel_event = True

#         # "Vessel departure (VESSEL / VOYAGE)"
#         dep_match = re.match(r'Vessel departure\s*\((.+)\)', milestone, re.I)
#         if dep_match:
#             vessel, voyage = _split_vessel_voyage(dep_match.group(1))
#             is_vessel_event = True

#         # "Vessel arrival (VESSEL / VOYAGE)"
#         arr_match = re.match(r'Vessel arrival\s*\((.+)\)', milestone, re.I)
#         if arr_match:
#             vessel, voyage = _split_vessel_voyage(arr_match.group(1))
#             is_vessel_event = True

#         # "Discharge (VESSEL / VOYAGE)"
#         disc_match = re.match(r'Discharge\s*\((.+)\)', milestone, re.I)
#         if disc_match:
#             vessel, voyage = _split_vessel_voyage(disc_match.group(1))
#             is_vessel_event = True

#         ev = {
#             "date": date, "city": current_location, "terminal": current_terminal,
#             "type": milestone, "event": milestone, "location": current_location,
#             "vessel": vessel, "voyage": voyage, "is_vessel": is_vessel_event,
#         }
#         events.append(ev)

#     # Build vessel segments from events
#     # A segment starts at "Load on" and ends at "Vessel arrival"
#     current_seg = None
#     for ev in events:
#         lower = (ev.get("type") or "").lower()

#         if "load on" in lower and ev.get("vessel"):
#             if current_seg and current_seg.get("vessel") != ev["vessel"]:
#                 # New vessel = new segment (finalize previous)
#                 segments.append(current_seg)
#             current_seg = {
#                 "vessel": ev["vessel"], "voyage": ev["voyage"],
#                 "load_port": ev["city"], "load_terminal": ev["terminal"],
#                 "load_date": ev["date"], "depart_date": None,
#                 "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#             }

#         elif "vessel departure" in lower and ev.get("vessel"):
#             if current_seg and ev["vessel"] == current_seg["vessel"]:
#                 # Same vessel departing — update departure date
#                 current_seg["depart_date"] = ev["date"]
#             elif current_seg and ev["vessel"] != current_seg["vessel"]:
#                 # DIFFERENT vessel departing — vessel change at transshipment port!
#                 # Finalize current segment and start new one
#                 segments.append(current_seg)
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": ev["terminal"],
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }
#             elif not current_seg:
#                 # Departure without prior load (some Maersk pages skip "Load on")
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": ev["terminal"],
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }

#         elif "vessel arrival" in lower and ev.get("vessel"):
#             if current_seg and ev["vessel"] == current_seg["vessel"]:
#                 current_seg["arrive_port"] = ev["city"]
#                 current_seg["arrive_terminal"] = ev["terminal"]
#                 current_seg["arrive_date"] = ev["date"]
#             elif current_seg:
#                 # Different vessel arriving — this might be next segment's arrival
#                 # Finalize current, check if a new seg starts here
#                 if not current_seg.get("arrive_port"):
#                     current_seg["arrive_port"] = ev["city"]
#                     current_seg["arrive_terminal"] = ev["terminal"]
#                     current_seg["arrive_date"] = ev["date"]

#     if current_seg:
#         segments.append(current_seg)

#     # Merge segments with same vessel at same-city inter-terminal transfers
#     merged = []
#     for seg in segments:
#         if merged and merged[-1]["vessel"] == seg["vessel"]:
#             # Same vessel, extend the segment
#             if seg.get("arrive_port"):
#                 merged[-1]["arrive_port"] = seg["arrive_port"]
#                 merged[-1]["arrive_terminal"] = seg["arrive_terminal"]
#                 merged[-1]["arrive_date"] = seg["arrive_date"]
#         else:
#             merged.append(seg)

#     return _build_result("Maersk", number, merged, events)


# # ══════════════════════════════════════════════════════════════════════
# #  HAPAG-LLOYD PARSER
# # ══════════════════════════════════════════════════════════════════════

# def _parse_hapag(raw: list, number: str) -> dict:
#     """Parse Hapag-Lloyd console JSON → standard tracking dict."""
#     if not raw:
#         return {"error": "Empty Hapag console data"}

#     events = []
#     segments = []
#     _INLAND = {"truck", "rail", "barge", "waterway", "feeder", ""}


#     raw_sorted = sorted(raw, key=lambda r: (r.get("date") or "0000-00-00"))
#     for item in raw_sorted:
#         status = (item.get("status") or "").strip()
#         place = (item.get("place") or "").strip().upper()
#         date = _parse_date(item.get("date", ""))
#         transport = (item.get("transport") or "").strip()
#         voyage = (item.get("voyage") or "").strip()
#         is_inland = transport.lower() in _INLAND

#         vessel = None
#         if not is_inland and transport:
#             v_name, v_voy = _split_vessel_voyage(transport)
#             vessel = v_name
#             if not voyage and v_voy:
#                 voyage = v_voy

#         ev = {
#             "date": date, "city": place, "terminal": None,
#             "type": status, "event": f"{status} | {place} | {transport}",
#             "location": place, "vessel": vessel, "voyage": voyage,
#             "is_vessel": not is_inland and bool(vessel),
#             "mode": transport if is_inland and transport else None,
#         }
#         events.append(ev)

#     # Build segments: scan for vessel events
#     current_seg = None
#     for ev in events:
#         if not ev["is_vessel"]:
#             continue

#         status_lower = (ev.get("type") or "").lower()

#         if "loaded" in status_lower:
#             if current_seg and current_seg["vessel"] != ev["vessel"]:
#                 segments.append(current_seg)
#             current_seg = {
#                 "vessel": ev["vessel"], "voyage": ev["voyage"],
#                 "load_port": ev["city"], "load_terminal": None,
#                 "load_date": ev["date"], "depart_date": None,
#                 "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#             }

#         elif "depart" in status_lower:
#             if current_seg and current_seg["vessel"] == ev["vessel"]:
#                 current_seg["depart_date"] = ev["date"]
#             elif current_seg and current_seg["vessel"] != ev["vessel"]:
#                 # DIFFERENT vessel departing — vessel change at transshipment
#                 segments.append(current_seg)
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": None,
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }
#             elif not current_seg:
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": None,
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }

#         elif "arrival" in status_lower or "arrived" in status_lower:
#             if current_seg and current_seg["vessel"] == ev["vessel"]:
#                 current_seg["arrive_port"] = ev["city"]
#                 current_seg["arrive_date"] = ev["date"]

#     if current_seg:
#         segments.append(current_seg)

#     return _build_result("Hapag-Lloyd", number, segments, events)


# # ══════════════════════════════════════════════════════════════════════
# #  ONE PARSER (schedule-based)
# # ══════════════════════════════════════════════════════════════════════

# def _parse_one(raw, number: str) -> dict:
#     """Parse ONE console JSON → standard tracking dict.
#     Input can be a single object or array of leg objects."""
#     if not raw:
#         return {"error": "Empty ONE console data"}

#     # Normalize to list
#     legs = raw if isinstance(raw, list) else [raw]
#     legs = [l for l in legs if l and l.get("vessel")]

#     if not legs:
#         return {"error": "No sailing legs found in ONE data"}

#     segments = []
#     events = []

#     for leg in legs:
#         vessel_raw = (leg.get("vessel") or "").strip()
#         # Strip operator code: "ONE OLYMPUS 081W (OOLT)" → "ONE OLYMPUS 081W"
#         vessel_raw = re.sub(r'\s*\([A-Z]{4}\)\s*$', '', vessel_raw)
#         vessel, voyage = _split_vessel_voyage(vessel_raw)

#         load_city = (leg.get("loading") or "").split(",")[0].strip().upper()
#         disc_city = (leg.get("discharge") or "").split(",")[0].strip().upper()
#         dep_date = _parse_date(leg.get("departureDate", ""))
#         arr_date = _parse_date(leg.get("arrivalDate", ""))

#         segments.append({
#             "vessel": vessel, "voyage": voyage,
#             "load_port": load_city, "load_terminal": None,
#             "load_date": dep_date, "depart_date": dep_date,
#             "arrive_port": disc_city, "arrive_terminal": None,
#             "arrive_date": arr_date,
#         })

#         events.append({"date": dep_date, "city": load_city, "type": "Vessel Departure",
#                         "vessel": vessel, "voyage": voyage, "is_vessel": True,
#                         "event": f"Vessel Departure from {load_city}", "location": load_city, "terminal": None})
#         events.append({"date": arr_date, "city": disc_city, "type": "Vessel Arrival",
#                         "vessel": vessel, "voyage": voyage, "is_vessel": True,
#                         "event": f"Vessel Arrival at {disc_city}", "location": disc_city, "terminal": None})

#     return _build_result("ONE", number, segments, events)


# # ══════════════════════════════════════════════════════════════════════
# #  YANG MING PARSER
# # ══════════════════════════════════════════════════════════════════════

# def _parse_yangming(raw: list, number: str) -> dict:
#     """Parse Yang Ming console JSON → standard tracking dict.
#     Events are in REVERSE chronological order — reverse first."""
#     if not raw:
#         return {"error": "Empty Yang Ming console data"}

#     # Reverse to chronological order
#     items = list(reversed(raw))

#     events = []
#     segments = []

#     for item in items:
#         date = _parse_date((item.get("dateTime") or "").split("\n")[0])
#         status = (item.get("status") or "").strip()
#         location = (item.get("location") or "").strip()
#         destination = (item.get("destination") or "").strip()
#         transport_raw = (item.get("transport") or "").strip()

#         city, terminal = _extract_city_terminal(location)
#         vessel, voyage = _split_vessel_voyage(transport_raw) if transport_raw else (None, None)
#         is_vessel = vessel is not None and voyage is not None

#         # Extract ETA from destination: "ROTTERDAM ETA at ROTTERDAM: 2026/07/19 19:30"
#         eta_match = re.search(r'ETA at\s+\w+:\s*([\d/]+)', destination)
#         dest_eta = _parse_date(eta_match.group(1)) if eta_match else None
#         # Extract destination city
#         dest_city = None
#         if destination:
#             dest_city = destination.split("\n")[0].split("ETA")[0].strip().upper()

#         ev = {
#             "date": date, "city": city, "terminal": terminal,
#             "type": status, "event": f"{status} | {location}",
#             "location": city, "vessel": vessel, "voyage": voyage,
#             "is_vessel": is_vessel, "dest_city": dest_city, "dest_eta": dest_eta,
#         }
#         events.append(ev)

#     # Build segments from "On Board" events
#     current_seg = None
#     for ev in events:
#         status_lower = (ev.get("type") or "").lower()

#         if "on board" in status_lower and ev.get("vessel"):
#             if current_seg and current_seg["vessel"] != ev["vessel"]:
#                 segments.append(current_seg)

#             arrive_port = ev.get("dest_city")
#             arrive_date = ev.get("dest_eta")

#             current_seg = {
#                 "vessel": ev["vessel"], "voyage": ev["voyage"],
#                 "load_port": ev["city"], "load_terminal": ev["terminal"],
#                 "load_date": ev["date"], "depart_date": ev["date"],
#                 "arrive_port": arrive_port, "arrive_terminal": None,
#                 "arrive_date": arrive_date,
#             }

#         elif ("vessel departure" in status_lower or "departure" in status_lower) and ev.get("vessel"):
#             if current_seg and current_seg["vessel"] == ev["vessel"]:
#                 current_seg["depart_date"] = ev["date"]

#         elif ("vessel arrival" in status_lower or "discharged" in status_lower) and ev.get("vessel"):
#             if current_seg and current_seg["vessel"] == ev["vessel"]:
#                 current_seg["arrive_port"] = ev["city"]
#                 current_seg["arrive_terminal"] = ev["terminal"]
#                 current_seg["arrive_date"] = ev["date"]

#     if current_seg:
#         # For the last segment, if arrive_port not set from arrival event,
#         # use the destination from the On Board event
#         segments.append(current_seg)

#     return _build_result("Yang Ming", number, segments, events)


# # ══════════════════════════════════════════════════════════════════════
# #  HMM PARSER (schedule-based)
# # ══════════════════════════════════════════════════════════════════════

# def _parse_hmm(raw: list, number: str) -> dict:
#     """Parse HMM console JSON → standard tracking dict.
#     Each row = one vessel leg. Multiple rows = transshipment."""
#     if not raw:
#         return {"error": "Empty HMM console data"}

#     segments = []
#     events = []

#     for row in raw:
#         vv = (row.get("vesselVoyage") or "").strip()
#         vessel, voyage = _split_vessel_voyage(vv)
#         if not vessel:
#             continue

#         load_city = (row.get("loadingPort") or "").split(",")[0].strip().upper()
#         disc_city = (row.get("dischargingPort") or "").split(",")[0].strip().upper()
#         dep_date = _parse_date(row.get("departure", ""))
#         arr_date = _parse_date(row.get("arrival", ""))

#         segments.append({
#             "vessel": vessel, "voyage": voyage,
#             "load_port": load_city, "load_terminal": None,
#             "load_date": dep_date, "depart_date": dep_date,
#             "arrive_port": disc_city, "arrive_terminal": None,
#             "arrive_date": arr_date,
#         })

#         events.append({"date": dep_date, "city": load_city, "type": "Vessel Departure",
#                         "vessel": vessel, "voyage": voyage, "is_vessel": True,
#                         "event": f"Departure from {load_city}", "location": load_city, "terminal": None})
#         events.append({"date": arr_date, "city": disc_city, "type": "Vessel Arrival",
#                         "vessel": vessel, "voyage": voyage, "is_vessel": True,
#                         "event": f"Arrival at {disc_city}", "location": disc_city, "terminal": None})

#     return _build_result("HMM", number, segments, events)


# # ══════════════════════════════════════════════════════════════════════
# #  MSC PARSER
# # ══════════════════════════════════════════════════════════════════════

# def _parse_msc(raw: list, number: str) -> dict:
#     """Parse MSC console JSON → standard tracking dict.
#     CRITICAL: MSC console returns events in REVERSE order (newest first).
#     Must reverse to chronological before processing."""
#     if not raw:
#         return {"error": "Empty MSC console data"}

#     # MSC returns newest-first — reverse to chronological
#     raw_sorted = list(reversed(raw))

#     events = []
#     segments = []
#     _STATE_WORDS = {"EMPTY", "LADEN", "N.A", "N/A", ""}

#     for item in raw_sorted:
#         date = _parse_date(item.get("date", ""))
#         location = (item.get("location") or "").strip()
#         description = (item.get("description") or "").strip()
#         vessel_raw = (item.get("vessel") or "").strip()

#         city = location.split(",")[0].strip().upper() if location else None

#         vessel, voyage = None, None
#         is_vessel = False
#         if vessel_raw.upper() not in _STATE_WORDS:
#             vessel, voyage = _split_vessel_voyage(vessel_raw)
#             is_vessel = True

#         ev = {
#             "date": date, "city": city, "terminal": item.get("equipment"),
#             "type": description, "event": f"{description} | {location}",
#             "location": city, "vessel": vessel, "voyage": voyage,
#             "is_vessel": is_vessel,
#         }
#         events.append(ev)

#     # Build segments
#     current_seg = None
#     for ev in events:
#         if not ev["is_vessel"]:
#             continue

#         desc_lower = (ev.get("type") or "").lower()

#         if "loaded on vessel" in desc_lower or "export loaded" in desc_lower:
#             if current_seg and current_seg["vessel"] != ev["vessel"]:
#                 segments.append(current_seg)
#             current_seg = {
#                 "vessel": ev["vessel"], "voyage": ev["voyage"],
#                 "load_port": ev["city"], "load_terminal": ev["terminal"],
#                 "load_date": ev["date"], "depart_date": None,
#                 "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#             }

#         elif "time of departure" in desc_lower or "departed" in desc_lower:
#             if current_seg and current_seg["vessel"] == ev["vessel"]:
#                 current_seg["depart_date"] = ev["date"]
#             elif current_seg and current_seg["vessel"] != ev["vessel"]:
#                 # Different vessel departing — vessel change
#                 segments.append(current_seg)
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": ev["terminal"],
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }
#             elif not current_seg:
#                 current_seg = {
#                     "vessel": ev["vessel"], "voyage": ev["voyage"],
#                     "load_port": ev["city"], "load_terminal": ev["terminal"],
#                     "load_date": ev["date"], "depart_date": ev["date"],
#                     "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#                 }

#         elif "time of arrival" in desc_lower or "arrival" in desc_lower:
#             if current_seg:
#                 # For MSC transshipment: "Full Intended Transshipment" marks vessel change
#                 current_seg["arrive_port"] = ev["city"]
#                 current_seg["arrive_terminal"] = ev["terminal"]
#                 current_seg["arrive_date"] = ev["date"]

#         elif "full intended transshipment" in desc_lower:
#             # Vessel change at transshipment port — finalize current, start new
#             if current_seg:
#                 segments.append(current_seg)
#             current_seg = {
#                 "vessel": ev["vessel"], "voyage": ev["voyage"],
#                 "load_port": ev["city"], "load_terminal": ev["terminal"],
#                 "load_date": ev["date"], "depart_date": ev["date"],
#                 "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
#             }

#     if current_seg:
#         segments.append(current_seg)

#     return _build_result("MSC", number, segments, events)


# # ══════════════════════════════════════════════════════════════════════
# #  DISPATCHER
# # ══════════════════════════════════════════════════════════════════════

# _PARSERS = {
#     "Maersk": _parse_maersk,
#     "Hapag-Lloyd": _parse_hapag,
#     "ONE": _parse_one,
#     "Yang Ming": _parse_yangming,
#     "HMM": _parse_hmm,
#     "MSC": _parse_msc,
# }


# def parse_console(carrier_key: str, raw_json, tracking_number: str = "") -> dict | None:
#     """
#     Parse raw console JSON into standard tracking dict.
#     Returns dict on success, None if carrier not supported or data empty.
#     """
#     parser = _PARSERS.get(carrier_key)
#     if not parser:
#         return None

#     if not raw_json:
#         log.warning("Console parse: empty data for %s", carrier_key)
#         return None

#     try:
#         result = parser(raw_json, tracking_number)
#         if "error" in result:
#             log.warning("Console parse %s: %s", carrier_key, result["error"])
#             return None
#         log.info("Console parse %s SUCCESS: pol=%s pod=%s etd=%s vessel=%s",
#                  carrier_key, result.get("pol"), result.get("pod"),
#                  result.get("etd"), result.get("loaded_vessel"))
#         return result
#     except Exception as e:
#         log.error("Console parse %s FAILED: %s", carrier_key, e)
#         return None

"""
tracking/console_parser.py — Deterministic console JSON → standard tracking JSON
=================================================================================
Replaces Gemini Vision for 6 carriers: Maersk, Hapag, ONE, Yang Ming, HMM, MSC.
Zero AI calls. Pure Python parsing.

Usage:
    from tracking.console_parser import parse_console, CONSOLE_JS, CONSOLE_CARRIERS
    
    raw = page.evaluate(CONSOLE_JS["Maersk"])
    result = parse_console("Maersk", raw, tracking_number)
"""

import re
import logging
from datetime import datetime

log = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════════════════
#  CONSOLE JS SCRIPTS (run via page.evaluate)
# ══════════════════════════════════════════════════════════════════════

CONSOLE_JS = {
    "Maersk": """() => {
        return [...document.querySelectorAll('.transport-plan__list__item')]
            .map(item => ({
                location: (item.querySelector('[data-test="location-name"]') || {}).innerText || '',
                milestone: (item.querySelector('[data-test="milestone"] span') || {}).innerText || '',
                date: (item.querySelector('[data-test="milestone-date"]') || {}).innerText || ''
            })).filter(i => i.milestone);
    }""",

    # In CONSOLE_JS dict, replace the "Hapag-Lloyd" entry:

"Hapag-Lloyd": """() => {
    return [...document.querySelectorAll(".hal-event")].map(event => {
        const cols = event.querySelectorAll(".hal-event__col");
        return {
            status: (cols[0] || {}).innerText.trim(),
            place:  (cols[1] || {}).innerText.trim(),
            date:   (cols[2] || {}).innerText.trim(),
            time:   (cols[3] || {}).innerText.trim(),
            transport: (cols[4] || {}).innerText.trim(),
            voyage: (cols[5] || {}).innerText.trim()
        };
    }).filter(i => i.status);
}""",

    "ONE": """() => {
        const rows = document.querySelectorAll('#sailing-table-wrap > div[class*="body"]');
        return [...rows].map(body => {
            const vessel = (body.querySelector('a[href*="vessel-schedule"]') || {}).textContent || '';
            const loading = (body.querySelector('div[class*="port-of-loading"]') || {}).textContent || '';
            const discharge = (body.querySelector('div[class*="port-of-discharge"]') || {}).textContent || '';
            const dates = [...body.querySelectorAll('div[class*="EventDate"] span')].map(x => x.textContent.trim());
            return { vessel: vessel.trim(), loading: loading.trim(), discharge: discharge.trim(),
                     departureDate: dates[0] || '', departureTime: dates[1] || '',
                     arrivalDate: dates[2] || '', arrivalTime: dates[3] || '' };
        });
    }""",

    "Yang Ming": """() => {
        return [...document.querySelectorAll(".relative.flex.items-start.mb-6")].map(item => {
            const location = item.querySelector(".font-semibold")?.childNodes[0]?.textContent.trim() || "";
            const dateTime = item.querySelector(".font-medium")?.textContent.trim() || "";
            const type = item.querySelector(".text-blue-600")?.textContent.replace(/[()]/g, "").trim() || "";
            const berthingText = [...item.querySelectorAll(".text-sm.text-gray-600.mb-1")]
                .find(el => el.textContent.includes("Berthing time"));
            let berthingTime = "";
            let berthingType = "";
            if (berthingText) {
                const match = berthingText.textContent.match(/Berthing time at terminal:\\s*(.*?)\\s*\\((.*?)\\)/);
                if (match) {
                    berthingTime = match[1].trim();
                    berthingType = match[2].trim();
                }
            }
            return { location, dateTime, status: type, berthingTime, berthingStatus: berthingType };
        });
    }""",

    "HMM": """() => {
        const table = [...document.querySelectorAll('table')]
            .find(t => t.textContent.includes('Vessel / Voyage') &&
                       t.textContent.includes('Loading Port'));
        if (!table) return [];
        return [...table.querySelectorAll('tbody tr')].map(row => {
            const cells = row.querySelectorAll('td');
            return {
                vesselVoyage: (cells[0] || {}).innerText.trim(),
                route: (cells[1] || {}).innerText.trim(),
                loadingPort: (cells[2] || {}).innerText.trim(),
                departure: (cells[3] || {}).innerText.trim(),
                dischargingPort: (cells[4] || {}).innerText.trim(),
                arrival: (cells[5] || {}).innerText.trim()
            };
        });
    }""",

    "MSC": """() => {
        return [...document.querySelectorAll('.msc-flow-tracking__port')]
            .map(port => {
                const cells = port.querySelectorAll('.msc-flow-tracking__cell');
                if (cells.length < 6) return null;
                return {
                    date: (cells[1] || {}).innerText.trim(),
                    location: (cells[2] || {}).innerText.trim(),
                    description: (cells[3] || {}).innerText.trim(),
                    vessel: (cells[4] || {}).innerText.trim(),
                    equipment: (cells[5] || {}).innerText.trim()
                };
            }).filter(Boolean);
    }""",

    # In CONSOLE_JS dict, add alongside "MSC":
"MSC_delivery": """() => {
    const items = document.querySelectorAll('.msc-flow-tracking__details li');
    for (const item of items) {
        const heading = item.querySelector('.msc-flow-tracking__details-heading');
        if (heading && heading.textContent.trim() === 'Shipped To') {
            const value = item.querySelector('.msc-flow-tracking__details-value');
            return value ? value.textContent.trim() : null;
        }
    }
    return null;
}""",

    "ZIMU": """() => {
        const data = {};
        document.querySelectorAll(".card-content-text").forEach(item => {
            const label = item.querySelector(".label")?.textContent.trim();
            if (!label) return;
            const value = [...item.children]
                .find(el => !el.classList.contains("label"))
                ?.textContent.trim();
            if (value) data[label] = value;
        });
        const berth = document.querySelector(".berth-value .date")?.textContent.trim();
        if (berth) data["Berth"] = berth;
        return data;
    }""",

    "ONE_terminal": """() => {
        return [...document.querySelectorAll("#event-table-container-id tr")].map(row => {
            return [...row.querySelectorAll("div, span")]
                .map(e => e.textContent.trim())
                .filter(Boolean);
        });
    }""",

    "Evergreen": """() => {
        const data = {};
        const fields = ["Place of Receipt", "Port of Loading", "Port of Discharge",
                        "Place of Delivery", "Estimated On Board Date"];
        document.querySelectorAll("th").forEach(th => {
            const label = th.innerText.trim();
            if (fields.includes(label)) {
                data[label] = th.nextElementSibling?.innerText.replace(/\\u00A0/g, "").trim() || "";
            }
        });
        const planTable = [...document.querySelectorAll("table")].find(table => {
            const title = table.querySelector("tr:first-child td");
            return title && title.innerText.trim().startsWith("Plan Moves");
        });
        if (planTable) {
            const rows = planTable.querySelectorAll("tr");
            if (rows.length >= 3) {
                const headers = [...rows[1].querySelectorAll("th")].map(th => th.innerText.trim());
                const lastRow = rows[rows.length - 1];
                const values = [...lastRow.querySelectorAll("td")].map(td => td.innerText.trim());
                headers.forEach((h, i) => { data[h] = values[i] || ""; });
            }
        }
        return data;
    }""",

    "Evergreen_moves": """() => {
        const rows = [...document.querySelectorAll("table.ec-table tr")];
        const moves = [];
        rows.slice(2).forEach(row => {
            const cols = [...row.querySelectorAll("td")];
            if (cols.length === 4) {
                moves.push({
                    date: cols[0].innerText.trim(),
                    move: cols[1].innerText.trim(),
                    location: cols[2].innerText.trim(),
                    vessel: cols[3].innerText.trim()
                });
            }
        });
        return moves;
    }""",

    "HMM_terminal": """() => {
        const table = document.querySelector(".table-wrap table");
        if (!table) return null;
        const headers = [...table.querySelectorAll("thead th")]
            .map(th => th.innerText.trim());
        const dischargingIndex = headers.indexOf("Discharging Port");
        if (dischargingIndex < 0) return null;
        const result = {};
        table.querySelectorAll("tbody tr").forEach(row => {
            const cells = row.querySelectorAll("th, td");
            const key = cells[0].innerText.trim();
            result[key] = cells[dischargingIndex]?.innerText.trim() || "";
        });
        return result;
    }""",
}

CONSOLE_CARRIERS = set(CONSOLE_JS.keys()) - {"MSC_delivery", "ONE_terminal", "Evergreen_moves", "HMM_terminal"}


# ══════════════════════════════════════════════════════════════════════
#  SHARED UTILITIES                                                                           
# ══════════════════════════════════════════════════════════════════════

VOYAGE_RE = re.compile(r'^[A-Z0-9]*\d{2,}[A-Z0-9]*$')

CHINESE_PT_CITIES = {
    "SHANGHAI", "NINGBO", "QINGDAO", "YANTIAN", "XIAMEN", "SHEKOU",
    "SHENZHEN", "GUANGZHOU", "NANSHA", "TIANJIN", "DALIAN", "FUZHOU",
    "CHIWAN", "TAICANG", "HONG KONG", "HONGKONG",
    "XINGANG",  # Tianjin port area
    "YANGSHAN",  # Shanghai port area
}

CITY_EQUIVALENCES = {
    # Shanghai port cluster
    "YANGSHAN": "SHANGHAI", "WAIGAOQIAO": "SHANGHAI", "PUDONG": "SHANGHAI",
    # Rotterdam port cluster
    "MAASVLAKTE": "ROTTERDAM", "EUROPOORT": "ROTTERDAM", "BOTLEK": "ROTTERDAM",
    # Hong Kong
    "KWAI TSING": "HONG KONG", "KWAI CHUNG": "HONG KONG",
    # Tianjin
    "XINGANG": "TIANJIN",
    # Antwerp
    "ANTWERP": "ANTWERPEN", "ANTWREP": "ANTWERPEN",
}

YARD_EVENTS = {
    "gate in", "gate out", "gate out empty", "gate in empty",
    "empty to shipper", "empty container release", "received at origin",
    "export received at cy", "gate in to outbound terminal",
    "gate out from inbound terminal",
}

MONTH_MAP = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04", "may": "05", "jun": "06",
    "jul": "07", "aug": "08", "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}


def _split_vessel_voyage(raw: str) -> tuple:
    """Split vessel+voyage from any format. Returns (vessel, voyage)."""
    if not raw or not raw.strip():
        return None, None

    text = raw.strip()

    # Format: "VESSEL (VOYAGE)" — Yang Ming style
    paren_match = re.match(r'^(.+?)\s*\(([^)]+)\)\s*$', text)
    if paren_match:
        vessel_part = paren_match.group(1).strip()
        inside = paren_match.group(2).strip()
        if VOYAGE_RE.search(inside):
            return vessel_part, inside
        text = vessel_part

    # Format: "VESSEL / VOYAGE" — Maersk style
    if " / " in text:
        parts = text.rsplit(" / ", 1)
        vessel = parts[0].strip()
        voyage_candidate = parts[1].strip()
        if VOYAGE_RE.search(voyage_candidate):
            return vessel, voyage_candidate
        return vessel, voyage_candidate

    # Format: "VESSEL ROUTE-VOYAGE" — Evergreen style (e.g., "EVER ART 1407-015W")
    # Split on LAST hyphen if vessel name starts with "EVER"
    if text.upper().startswith("EVER "):
        last_hyphen = text.rfind("-")
        if last_hyphen > 0:
            vessel_part = text[:last_hyphen].strip()
            voyage_part = text[last_hyphen + 1:].strip()
            if voyage_part and len(voyage_part) <= 6 and voyage_part.replace(" ", "").isalnum():
                return vessel_part, voyage_part

    # Format: "VESSEL VOYAGE" — space-separated, voyage is last token matching regex
    tokens = text.split()
    if len(tokens) >= 2:
        last = tokens[-1]
        if VOYAGE_RE.search(last):
            return " ".join(tokens[:-1]), last

    return text, None


def _parse_date(date_str: str) -> str | None:
    """Normalize any date format to DD-MM-YYYY."""
    if not date_str or not date_str.strip():
        return None

    s = date_str.strip()

    # "DD Mon YYYY HH:MM" — Maersk
    m = re.match(r'(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})', s)
    if m:
        day = m.group(1).zfill(2)
        month = MONTH_MAP.get(m.group(2).lower()[:3], "00")
        return f"{day}-{month}-{m.group(3)}"

    # "MON-DD-YYYY" — Evergreen (e.g., "JUL-02-2026")
    m = re.match(r'([A-Za-z]{3})-(\d{2})-(\d{4})', s)
    if m:
        month = MONTH_MAP.get(m.group(1).lower()[:3], "00")
        day = m.group(2)
        return f"{day}-{month}-{m.group(3)}"

    # "YYYY-MM-DD" or "YYYY-MM-DD HH:MM"
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

    # "YYYY/MM/DD" or "YYYY/MM/DD HH:MM" — Yang Ming
    m = re.match(r'(\d{4})/(\d{2})/(\d{2})', s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

    # "DD/MM/YYYY" — MSC
    m = re.match(r'(\d{2})/(\d{2})/(\d{4})', s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    return None


def _extract_city_terminal(location: str) -> tuple:
    """Extract (city, terminal) from 'CITY\\nTERMINAL' or 'CITY - TERMINAL'."""
    if not location:
        return None, None

    loc = location.strip()

    # "CITY\nTERMINAL" — Maersk
    if "\n" in loc:
        parts = loc.split("\n", 1)
        return parts[0].strip().upper(), parts[1].strip()

    # "CITY - Terminal Name" — Yang Ming, Hapag
    if " - " in loc:
        parts = loc.split(" - ", 1)
        return parts[0].strip().upper(), parts[1].strip()

    # "City, Country" — ONE, HMM
    if ", " in loc:
        return loc.split(",")[0].strip().upper(), None

    return loc.strip().upper(), None


def _norm_city(city: str) -> str:
    """Normalize city name for comparison. Applies equivalences."""
    if not city:
        return ""
    c = city.upper().strip()
    # Strip common suffixes like "(CN)", "(TW)", "(SG)" etc.
    c = re.sub(r'\s*\([A-Z]{2}\)\s*$', '', c)
    # Strip " PT" suffix for comparison
    c = re.sub(r'\s+PT$', '', c)
    # Apply equivalences
    for alias, canonical in CITY_EQUIVALENCES.items():
        if alias in c:
            return canonical
    return c


def _add_pt(city: str) -> str:
    """Add 'pt' suffix for Chinese ports. Uses canonical city name."""
    if not city:
        return city
    upper = city.upper().strip()
    # Strip country codes like "(CN)"
    upper_clean = re.sub(r'\s*\([A-Z]{2}\)\s*$', '', upper)
    norm = _norm_city(upper_clean)
    base_name = norm.title()
    if norm in CHINESE_PT_CITIES or upper_clean in CHINESE_PT_CITIES:
        if not base_name.lower().endswith(" pt"):
            return base_name + " pt"
    return base_name


def _is_yard_event(event_text: str) -> bool:
    """Check if an event is a yard/terminal operation (not vessel movement)."""
    if not event_text:
        return True
    lower = event_text.lower().strip()
    return any(ye in lower for ye in YARD_EVENTS)


def _derive_status(events: list) -> str:
    """Derive shipment status from the latest event."""
    if not events:
        return "Booked"
    last = events[-1]
    ev = (last.get("type") or last.get("event") or "").lower()
    if any(w in ev for w in ("deliver", "return", "empty container return", "carrier release", "gate out from inbound")):
        return "Delivered"
    if any(w in ev for w in ("discharg", "unload")):
        return "Discharged"
    if any(w in ev for w in ("departure", "departed", "sailed", "in transit")):
        return "In Transit"
    if any(w in ev for w in ("load", "on board", "shipped")):
        return "Loaded" if not any(w in ev for w in ("departure",)) else "In Transit"
    return "In Transit"


# ══════════════════════════════════════════════════════════════════════
#  SHARED SEGMENT MERGE — handles inter-terminal transfers for ALL carriers
# ══════════════════════════════════════════════════════════════════════

def _merge_segments(segments: list) -> list:
    """
    Merge consecutive segments that have the SAME vessel at the SAME city
    (after normalization). Handles inter-terminal transfers where a container
    moves between terminals at the same port without changing vessel.

    Example (merge):
      Seg A: VESSEL_X, Manila → Shanghai (East Terminal)
      Seg B: VESSEL_X, Shanghai (Yangshan) → Rotterdam
      → Merged: VESSEL_X, Manila → Rotterdam

    Example (no merge — different vessel = real transshipment):
      Seg A: VESSEL_X, Manila → Shanghai (East Terminal)
      Seg B: VESSEL_Y, Shanghai (Yangshan) → Rotterdam
      → Kept as 2 segments (transshipment at Shanghai)

    Example (no merge — same vessel, different city = multi-port call):
      Seg A: VESSEL_X, Manila → Singapore
      Seg B: VESSEL_X, Tanjung Pelepas → Rotterdam
      → Extended: VESSEL_X, Manila → Rotterdam (same vessel, extend to final port)
    """
    if not segments or len(segments) <= 1:
        return segments

    merged = [segments[0]]
    for seg in segments[1:]:
        prev = merged[-1]

        same_vessel = prev["vessel"] == seg["vessel"] and prev["vessel"] not in ("TBA", None, "")

        if same_vessel:
            # Same vessel — extend the previous segment to final destination
            # Whether same city (inter-terminal) or different city (multi-port call),
            # the container stays on the same vessel
            if seg.get("arrive_port"):
                prev["arrive_port"] = seg["arrive_port"]
                prev["arrive_terminal"] = seg.get("arrive_terminal")
                prev["arrive_date"] = seg.get("arrive_date")
            if seg.get("depart_date"):
                prev["depart_date"] = seg["depart_date"]
        else:
            # Different vessel — real transshipment boundary, keep separate
            merged.append(seg)

    return merged


def _build_result(carrier: str, number: str, segments: list, events: list) -> dict:
    """
    Build standard tracking JSON from vessel segments.
    Each segment: {vessel, voyage, load_port, load_terminal, load_date,
                   arrive_port, arrive_terminal, arrive_date, depart_date}

    Handles inter-terminal transfers via _merge_segments and city normalization.
    """
    if not segments:
        return {"error": "No vessel segments found in console data"}

    # ── Step 0: Merge same-vessel segments (inter-terminal transfers) ──
    segments = _merge_segments(segments)

    if not segments:
        return {"error": "No vessel segments after merge"}

    first = segments[0]
    last = segments[-1]

    pol = _add_pt(first["load_port"])
    pod = _add_pt(last["arrive_port"])

    # ETD: prefer depart_date over load_date
    etd = first.get("depart_date") or first.get("load_date")

    # Robust ETD fallback: if we have explicit departure at POL, use it
    pol_norm = _norm_city(first["load_port"])
    for ev in events:
        ev_type = (ev.get("type") or "").lower()
        if _norm_city(ev.get("city", "")) == pol_norm and "depart" in ev_type:
            if "empty" not in ev_type and "gate" not in ev_type:
                etd = ev.get("date")

    result = {
        "carrier": carrier,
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

    # ── Build transshipments from segment boundaries ──
    for i in range(1, len(segments)):
        prev = segments[i - 1]
        curr = segments[i]

        # Use canonical city name for transshipment port
        # Prefer curr's load_port (where next vessel loads),
        # fall back to prev's arrive_port
        ts_city_raw = curr["load_port"] or prev.get("arrive_port") or ""
        ts_port = _add_pt(ts_city_raw)

        # Capture BOTH terminals at the transshipment port
        ts_arrival_terminal = prev.get("arrive_terminal")   # where prev vessel arrived
        ts_departure_terminal = curr.get("load_terminal")    # where next vessel loaded

        result["transshipments"].append({
            "port": ts_port,
            "terminal": ts_departure_terminal,          # departure terminal (backward compat)
            "arrival_terminal": ts_arrival_terminal,     # arrival terminal at TS port
            "eta": prev.get("arrive_date"),
            "etd": curr.get("depart_date") or curr.get("load_date"),
            "vessel_in": prev["vessel"],
            "voyage_in": prev["voyage"],
            "vessel_out": curr["vessel"],
            "voyage_out": curr["voyage"],
        })

    # ── Post-process: merge same-city transshipments ──
    # Handles edge cases where multiple vessel changes happen at the same city
    # (e.g., feeder → main vessel → another vessel, all at Singapore)
    if len(result["transshipments"]) >= 2:
        merged_ts = [result["transshipments"][0]]
        for ts in result["transshipments"][1:]:
            prev_ts = merged_ts[-1]
            if _norm_city(prev_ts["port"]) == _norm_city(ts["port"]):
                # Same city — merge: keep first arrival, last departure
                prev_ts["etd"] = ts["etd"]
                prev_ts["vessel_out"] = ts["vessel_out"]
                prev_ts["voyage_out"] = ts["voyage_out"]
                prev_ts["terminal"] = ts["terminal"]  # use departure terminal
                # Keep original arrival_terminal
            else:
                merged_ts.append(ts)
        result["transshipments"] = merged_ts

    # ── Collect transshipment cities for filtering ──
    ts_cities_norm = {_norm_city(ts["port"]) for ts in result["transshipments"]}

    # ── Pre-carriage: events before first vessel load at a different city ──
    for ev in events:
        if ev.get("is_vessel"):
            break
        ev_city = _norm_city(ev.get("city", ""))
        if ev_city and ev_city != pol_norm:
            # Also skip if the city is a known transshipment port
            if ev_city in ts_cities_norm:
                continue
            # Find the last event at this pre-carriage city before vessel load
            last_pc_event = ev
            for ev2 in events:
                if ev2.get("is_vessel"):
                    break
                if _norm_city(ev2.get("city", "")) == ev_city:
                    last_pc_event = ev2

            dep_date = None
            for ev2 in events:
                if _norm_city(ev2.get("city", "")) == ev_city and "depart" in (ev2.get("type") or "").lower():
                    dep_date = ev2.get("date")

            result["pre_carriage"] = [{
                "receipt_place": ev.get("city", "").title(),
                "departure_date": dep_date or last_pc_event.get("date"),
                "departure_terminal": last_pc_event.get("terminal") or ev.get("terminal"),
                "transport_mode": last_pc_event.get("mode") or ev.get("mode") or "Truck",
            }]
            break

    # ── On-carriage: events after last vessel arrival at a different city ──
    pod_norm = _norm_city(last["arrive_port"])
    past_last_vessel = False
    for ev in events:
        if ev.get("is_vessel"):
            past_last_vessel = False
        if ev.get("is_vessel") and ev.get("city") and _norm_city(ev["city"]) == pod_norm:
            if "arrival" in (ev.get("type") or "").lower():
                past_last_vessel = True
                continue
        if past_last_vessel and not ev.get("is_vessel"):
            ev_city = _norm_city(ev.get("city", ""))
            if ev_city and ev_city != pod_norm:
                # Skip transshipment port inter-terminal events
                if ev_city in ts_cities_norm:
                    continue
                mode = "Truck"
                term = (ev.get("terminal") or "").lower()
                ev_mode = (ev.get("mode") or "").lower()
                if "waterway" in ev_mode or "waterway" in term:
                    mode = "Waterway"
                elif "barge" in ev_mode or "barge" in term:
                    mode = "Barge"
                elif "rail" in ev_mode or "rail" in term:
                    mode = "Rail"
                result["carrier_on_carriage"].append({
                    "arrival_place": ev.get("city", "").title(),
                    "arrival_date": ev.get("date"),
                    "transport_mode": mode,
                })
                break

    # ── Voyage validation: ensure non-None when vessel exists ──
    if result.get("loaded_vessel") and not result.get("loaded_voyage"):
        if segments and segments[0].get("voyage"):
            result["loaded_voyage"] = segments[0]["voyage"]
        else:
            for ev in events:
                if ev.get("is_vessel") and ev.get("voyage"):
                    result["loaded_voyage"] = ev["voyage"]
                    break

    if result.get("arrival_vessel") and not result.get("arrival_voyage"):
        if segments and segments[-1].get("voyage"):
            result["arrival_voyage"] = segments[-1]["voyage"]
        else:
            for ev in reversed(events):
                if ev.get("is_vessel") and ev.get("voyage"):
                    result["arrival_voyage"] = ev["voyage"]
                    break

    # ── Transshipment voyage validation ──
    for ts in result.get("transshipments", []):
        if ts.get("vessel_in") and not ts.get("voyage_in"):
            for seg in segments:
                if seg["vessel"] == ts["vessel_in"] and seg.get("voyage"):
                    ts["voyage_in"] = seg["voyage"]
                    break
        if ts.get("vessel_out") and not ts.get("voyage_out"):
            for seg in segments:
                if seg["vessel"] == ts["vessel_out"] and seg.get("voyage"):
                    ts["voyage_out"] = seg["voyage"]
                    break

    return result


# ══════════════════════════════════════════════════════════════════════
#  MAERSK PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_maersk(raw: list, number: str) -> dict:
    """Parse Maersk console JSON → standard tracking dict."""
    if not raw:
        return {"error": "Empty Maersk console data"}

    events = []
    segments = []
    current_location = None
    current_terminal = None

    for item in raw:
        loc = (item.get("location") or "").strip()
        if loc:
            city, terminal = _extract_city_terminal(loc)
            current_location = city
            current_terminal = terminal

        milestone = (item.get("milestone") or "").strip()
        date = _parse_date(item.get("date", ""))
        lower = milestone.lower()

        vessel, voyage = None, None
        is_vessel_event = False

        load_match = re.match(r'Load on\s+(.+)', milestone, re.I)
        if load_match:
            vessel, voyage = _split_vessel_voyage(load_match.group(1))
            is_vessel_event = True

        dep_match = re.match(r'(?:Vessel|Feeder) departure\s*\((.+)\)', milestone, re.I)
        if dep_match:
            vessel, voyage = _split_vessel_voyage(dep_match.group(1))
            is_vessel_event = True

        arr_match = re.match(r'(?:Vessel|Feeder) arrival\s*\((.+)\)', milestone, re.I)
        if arr_match:
            vessel, voyage = _split_vessel_voyage(arr_match.group(1))
            is_vessel_event = True

        disc_match = re.match(r'Discharge\s*\((.+)\)', milestone, re.I)
        if disc_match:
            vessel, voyage = _split_vessel_voyage(disc_match.group(1))
            is_vessel_event = True

        ev = {
            "date": date, "city": current_location, "terminal": current_terminal,
            "type": milestone, "event": milestone, "location": current_location,
            "vessel": vessel, "voyage": voyage, "is_vessel": is_vessel_event,
        }
        events.append(ev)

    # Build vessel segments
    current_seg = None
    for ev in events:
        lower = (ev.get("type") or "").lower()

        if "load on" in lower and ev.get("vessel"):
            if current_seg and current_seg.get("vessel") != ev["vessel"]:
                segments.append(current_seg)
            current_seg = {
                "vessel": ev["vessel"], "voyage": ev["voyage"],
                "load_port": ev["city"], "load_terminal": ev["terminal"],
                "load_date": ev["date"], "depart_date": None,
                "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
            }

        elif "departure" in lower and ev.get("vessel"):
            if current_seg and ev["vessel"] == current_seg["vessel"]:
                current_seg["depart_date"] = ev["date"]
            elif current_seg and ev["vessel"] != current_seg["vessel"]:
                segments.append(current_seg)
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": ev["terminal"],
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }
            elif not current_seg:
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": ev["terminal"],
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }

        elif "arrival" in lower and ev.get("vessel"):
            if current_seg and ev["vessel"] == current_seg["vessel"]:
                current_seg["arrive_port"] = ev["city"]
                current_seg["arrive_terminal"] = ev["terminal"]
                current_seg["arrive_date"] = ev["date"]
            elif current_seg:
                if not current_seg.get("arrive_port"):
                    current_seg["arrive_port"] = ev["city"]
                    current_seg["arrive_terminal"] = ev["terminal"]
                    current_seg["arrive_date"] = ev["date"]

    if current_seg:
        segments.append(current_seg)

    # _merge_segments in _build_result handles inter-terminal merging
    return _build_result("Maersk", number, segments, events)


# ══════════════════════════════════════════════════════════════════════
#  HAPAG-LLOYD PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_hapag(raw: list, number: str) -> dict:
    """Parse Hapag-Lloyd console JSON → standard tracking dict."""
    if not raw:
        return {"error": "Empty Hapag console data"}

    events = []
    segments = []
    _INLAND = {"truck", "rail", "barge", "waterway", "feeder", ""}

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
                "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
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
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }
            elif not current_seg:
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": None,
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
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

    # _merge_segments in _build_result handles inter-terminal merging
    return _build_result("Hapag-Lloyd", number, segments, events)


# ══════════════════════════════════════════════════════════════════════
#  ONE PARSER (schedule-based)
# ══════════════════════════════════════════════════════════════════════

def _parse_one(raw, number: str) -> dict:
    """Parse ONE console JSON → standard tracking dict."""
    if not raw:
        return {"error": "Empty ONE console data"}

    legs = raw if isinstance(raw, list) else [raw]
    legs = [l for l in legs if l and l.get("vessel")]

    if not legs:
        return {"error": "No sailing legs found in ONE data"}

    segments = []
    events = []

    for leg in legs:
        vessel_raw = (leg.get("vessel") or "").strip()
        vessel_raw = re.sub(r'\s*\([A-Z]{4}\)\s*$', '', vessel_raw)
        vessel, voyage = _split_vessel_voyage(vessel_raw)

        load_city = (leg.get("loading") or "").split(",")[0].strip().upper()
        disc_city = (leg.get("discharge") or "").split(",")[0].strip().upper()
        dep_date = _parse_date(leg.get("departureDate", ""))
        arr_date = _parse_date(leg.get("arrivalDate", ""))

        segments.append({
            "vessel": vessel, "voyage": voyage,
            "load_port": load_city, "load_terminal": None,
            "load_date": dep_date, "depart_date": dep_date,
            "arrive_port": disc_city, "arrive_terminal": None,
            "arrive_date": arr_date,
        })

        events.append({"date": dep_date, "city": load_city, "type": "Vessel Departure",
                        "vessel": vessel, "voyage": voyage, "is_vessel": True,
                        "event": f"Vessel Departure from {load_city}", "location": load_city, "terminal": None})
        events.append({"date": arr_date, "city": disc_city, "type": "Vessel Arrival",
                        "vessel": vessel, "voyage": voyage, "is_vessel": True,
                        "event": f"Vessel Arrival at {disc_city}", "location": disc_city, "terminal": None})

    # _merge_segments in _build_result handles inter-terminal merging
    return _build_result("ONE", number, segments, events)


# ══════════════════════════════════════════════════════════════════════
#  YANG MING PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_yangming(raw: list, number: str) -> dict:
    """Parse Yang Ming console JSON → standard tracking dict.
    Uses the routing timeline extracted by JS.
    Creates contiguous segments where transit stops serve as arrivals."""
    if not raw:
        return {"error": "Empty Yang Ming console data"}

    segments = []
    events = []

    # raw is in chronological order from the JS
    for i in range(len(raw) - 1):
        item_curr = raw[i]
        item_next = raw[i+1]

        load_city, load_term = _extract_city_terminal((item_curr.get("location") or "").strip())
        arr_city, arr_term = _extract_city_terminal((item_next.get("location") or "").strip())

        load_date = _parse_date((item_curr.get("dateTime") or "").split(" ")[0])
        arr_date = _parse_date((item_next.get("dateTime") or "").split(" ")[0])

        segments.append({
            "vessel": "TBA", "voyage": "TBA",
            "load_port": load_city, "load_terminal": load_term,
            "load_date": load_date if i == 0 else None, "depart_date": load_date if i == 0 else None,
            "arrive_port": arr_city, "arrive_terminal": arr_term,
            "arrive_date": arr_date,
        })

        if i == 0:
            events.append({
                "date": load_date, "city": load_city, "terminal": load_term,
                "type": item_curr.get("status", "Departure"),
                "event": f"{item_curr.get('status', 'Departure')} | {load_city}",
                "location": load_city, "vessel": "TBA", "voyage": "TBA", "is_vessel": True
            })

        events.append({
            "date": arr_date, "city": arr_city, "terminal": arr_term,
            "type": item_next.get("status", "Arrival"),
            "event": f"{item_next.get('status', 'Arrival')} | {arr_city}",
            "location": arr_city, "vessel": "TBA", "voyage": "TBA", "is_vessel": True
        })

    if not segments:
        return {"error": "No segments built from Yang Ming routing data"}

    # _merge_segments in _build_result handles inter-terminal merging
    return _build_result("Yang Ming", number, segments, events)


# ══════════════════════════════════════════════════════════════════════
#  HMM PARSER (schedule-based)
# ══════════════════════════════════════════════════════════════════════

def _parse_hmm(raw: list, number: str) -> dict:
    """Parse HMM console JSON → standard tracking dict."""
    if not raw:
        return {"error": "Empty HMM console data"}

    segments = []
    events = []

    for row in raw:
        vv = (row.get("vesselVoyage") or "").strip()
        vessel, voyage = _split_vessel_voyage(vv)
        if not vessel:
            continue

        load_city = (row.get("loadingPort") or "").split(",")[0].strip().upper()
        disc_city = (row.get("dischargingPort") or "").split(",")[0].strip().upper()
        dep_date = _parse_date(row.get("departure", ""))
        arr_date = _parse_date(row.get("arrival", ""))

        segments.append({
            "vessel": vessel, "voyage": voyage,
            "load_port": load_city, "load_terminal": None,
            "load_date": dep_date, "depart_date": dep_date,
            "arrive_port": disc_city, "arrive_terminal": None,
            "arrive_date": arr_date,
        })

        events.append({"date": dep_date, "city": load_city, "type": "Vessel Departure",
                        "vessel": vessel, "voyage": voyage, "is_vessel": True,
                        "event": f"Departure from {load_city}", "location": load_city, "terminal": None})
        events.append({"date": arr_date, "city": disc_city, "type": "Vessel Arrival",
                        "vessel": vessel, "voyage": voyage, "is_vessel": True,
                        "event": f"Arrival at {disc_city}", "location": disc_city, "terminal": None})

    # _merge_segments in _build_result handles inter-terminal merging
    return _build_result("HMM", number, segments, events)


# ══════════════════════════════════════════════════════════════════════
#  MSC PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_msc(raw: list, number: str, delivery_place: str = None) -> dict:
    """Parse MSC console JSON → standard tracking dict.
    CRITICAL: MSC console returns events in REVERSE order (newest first)."""
    if not raw:
        return {"error": "Empty MSC console data"}

    raw_sorted = list(reversed(raw))

    events = []
    segments = []
    _STATE_WORDS = {"EMPTY", "LADEN", "N.A", "N/A", ""}

    for item in raw_sorted:
        date = _parse_date(item.get("date", ""))
        location = (item.get("location") or "").strip()
        description = (item.get("description") or "").strip()
        vessel_raw = (item.get("vessel") or "").strip()

        city = location.split(",")[0].strip().upper() if location else None

        vessel, voyage = None, None
        is_vessel = False
        if vessel_raw.upper() not in _STATE_WORDS:
            vessel, voyage = _split_vessel_voyage(vessel_raw)
            is_vessel = True

        ev = {
            "date": date, "city": city, "terminal": item.get("equipment"),
            "type": description, "event": f"{description} | {location}",
            "location": city, "vessel": vessel, "voyage": voyage,
            "is_vessel": is_vessel,
        }
        events.append(ev)

    current_seg = None
    for ev in events:
        if not ev["is_vessel"]:
            continue

        desc_lower = (ev.get("type") or "").lower()

        if "loaded on vessel" in desc_lower or "export loaded" in desc_lower:
            if current_seg and current_seg["vessel"] != ev["vessel"]:
                segments.append(current_seg)
            current_seg = {
                "vessel": ev["vessel"], "voyage": ev["voyage"],
                "load_port": ev["city"], "load_terminal": ev["terminal"],
                "load_date": ev["date"], "depart_date": None,
                "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
            }

        elif "time of departure" in desc_lower or "departed" in desc_lower:
            if current_seg and current_seg["vessel"] == ev["vessel"]:
                current_seg["depart_date"] = ev["date"]
            elif current_seg and current_seg["vessel"] != ev["vessel"]:
                segments.append(current_seg)
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": ev["terminal"],
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }
            elif not current_seg:
                current_seg = {
                    "vessel": ev["vessel"], "voyage": ev["voyage"],
                    "load_port": ev["city"], "load_terminal": ev["terminal"],
                    "load_date": ev["date"], "depart_date": ev["date"],
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }

        elif "time of arrival" in desc_lower or "arrival" in desc_lower:
            if current_seg:
                current_seg["arrive_port"] = ev["city"]
                current_seg["arrive_terminal"] = ev["terminal"]
                current_seg["arrive_date"] = ev["date"]

        elif "full intended transshipment" in desc_lower:
            if current_seg:
                segments.append(current_seg)
            current_seg = {
                "vessel": ev["vessel"], "voyage": ev["voyage"],
                "load_port": ev["city"], "load_terminal": ev["terminal"],
                "load_date": ev["date"], "depart_date": ev["date"],
                "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
            }

    if current_seg:
        segments.append(current_seg)

    # _merge_segments in _build_result handles inter-terminal merging
    result = _build_result("MSC", number, segments, events)

    # ── On-carriage from "Shipped To" (Place of Delivery) ──
    # If delivery_place differs from POD city, it means cargo moves inland
    if delivery_place and "error" not in result:
        # Parse city from "Alphen aan den rijn,  NL" format
        delivery_city = delivery_place.split(",")[0].strip()
        pod_norm = _norm_city(result.get("pod", ""))
        delivery_norm = _norm_city(delivery_city)
        if delivery_norm and pod_norm and delivery_norm != pod_norm:
            # Only add if on-carriage not already detected from events
            if not result.get("carrier_on_carriage"):
                result["carrier_on_carriage"] = [{
                    "arrival_place": delivery_city.title(),
                    "arrival_date": None,
                    "transport_mode": "Truck",
                }]
                log.info("[MSC] On-carriage from Shipped To: '%s' (POD=%s)",
                         delivery_city.title(), result.get("pod"))
        else:
            log.info("[MSC] Shipped To '%s' same city as POD '%s' — no on-carriage",
                     delivery_city, result.get("pod"))

    return result


# ══════════════════════════════════════════════════════════════════════
#  DISPATCHER
# ══════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════
#  ZIM PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_zim(raw, number: str) -> dict:
    """Parse ZIM console JSON (flat dict from card-content-text scrape).

    Expected keys:
        "Port of Loading (POL)":     "IZMIR (ALIAGA), TURKIYE"
        "Terminal Name":             "HHLA CONTAINER TERMINAL BURCHARDKAI (CTB)"
        "Sailing":                   "11-Jul-2026"
        "Port of Discharge (POD)":   "HAMBURG, GERMANY"
        "Estimated Time of Arrival": "24-Jul-2026"
        "Vessel / Voyage":           "ZIM AMERICA / 41E"
        "Container Number":          "ZMOU8860468"
        "Container Size/Type":       "40 HC"
        "Berth":                     "17-Jul-2026"  (optional)
        "Status":                    "In Transit"
    """
    if not raw or not isinstance(raw, dict):
        return {"error": "Empty or invalid ZIM console data"}

    # ── ZIM date parser: "11-Jul-2026" → "11-07-2026" ──
    def _zim_date(s):
        if not s:
            return None
        s = s.strip()
        m = re.match(r'(\d{1,2})-([A-Za-z]{3})-(\d{4})', s)
        if m:
            day = m.group(1).zfill(2)
            mon = MONTH_MAP.get(m.group(2).lower()[:3], "00")
            return f"{day}-{mon}-{m.group(3)}"
        m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
        if m:
            return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        m = re.match(r'(\d{2})/(\d{2})/(\d{4})', s)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return None

    # ── Extract city: "IZMIR (ALIAGA), TURKIYE" → "IZMIR" ──
    def _zim_city(s):
        if not s:
            return None
        city_part = s.split(",")[0].strip()
        city_part = re.sub(r'\s*\([^)]*\)', '', city_part).strip()
        return city_part.upper()

    # ── Split vessel/voyage: "ZIM AMERICA / 41E" or "ZIM AMERICA/41/E" ──
    def _zim_vessel_voyage(s):
        if not s:
            return None, None
        s = s.strip()
        if " / " in s:
            parts = s.rsplit(" / ", 1)
            return parts[0].strip(), parts[1].strip()
        if "/" in s:
            first_slash = s.index("/")
            vessel = s[:first_slash].strip()
            voyage = s[first_slash + 1:].replace("/", "").strip()
            return vessel, voyage
        tokens = s.split()
        if len(tokens) >= 2:
            last = tokens[-1]
            if re.match(r'^[A-Z0-9]{2,8}$', last) and re.search(r'\d', last):
                return " ".join(tokens[:-1]), last
        return s, None

    # ── Extract fields ──
    pol_raw = raw.get("Port of Loading (POL)") or raw.get("Port of Loading") or ""
    pod_raw = raw.get("Port of Discharge (POD)") or raw.get("Port of Discharge") or ""
    etd_raw = raw.get("Sailing") or raw.get("ETD") or raw.get("Departure") or ""
    eta_raw = (raw.get("Estimated Time of Arrival") or raw.get("ETA")
               or raw.get("Estimated Arrival") or "")
    vessel_raw = (raw.get("Vessel / Voyage") or raw.get("Vessel/Voyage")
                  or raw.get("Vessel") or "")
    terminal_name = raw.get("Terminal Name") or raw.get("POD Terminal") or None
    container_no = raw.get("Container Number") or raw.get("Container No.") or number
    container_type = raw.get("Container Size/Type") or raw.get("Size/Type") or None
    berth_raw = raw.get("Berth") or ""
    status_raw = raw.get("Status") or raw.get("Latest Activity") or ""

    pol_city = _zim_city(pol_raw)
    pod_city = _zim_city(pod_raw)
    etd = _zim_date(etd_raw)
    eta = _zim_date(eta_raw)
    berth_date = _zim_date(berth_raw)
    vessel, voyage = _zim_vessel_voyage(vessel_raw)

    if berth_date and not eta:
        eta = berth_date

    pol = _add_pt(pol_city)
    pod = _add_pt(pod_city)

    # ── Derive status ──
    status = "In Transit"
    sl = status_raw.lower()
    if any(w in sl for w in ("delivered", "released", "carrier release")):
        status = "Delivered"
    elif any(w in sl for w in ("discharged", "unloaded")):
        status = "Discharged"
    elif any(w in sl for w in ("loaded", "on board")):
        status = "Loaded"
    elif any(w in sl for w in ("booked",)):
        status = "Booked"

    # ── Build events ──
    events = []
    if etd and pol:
        events.append({
            "date": etd, "location": pol, "event": "Sailing / Vessel Departure",
            "vessel": vessel, "voyage": voyage, "terminal": None,
        })
    if eta and pod:
        events.append({
            "date": eta, "location": pod, "event": "Estimated Time of Arrival",
            "vessel": vessel, "voyage": voyage, "terminal": terminal_name,
        })

    return {
        "carrier": "ZIM",
        "tracking_number": container_no if container_no else number,
        "status": status,
        "container_type": container_type,
        "pol": pol,
        "pol_terminal": None,
        "etd": etd,
        "loaded_vessel": vessel,
        "loaded_voyage": voyage,
        "pod": pod,
        "pod_terminal": terminal_name,
        "eta": eta,
        "arrival_vessel": vessel,
        "arrival_voyage": voyage,
        "direct": True,
        "transshipments": [],
        "pre_carriage": [],
        "carrier_on_carriage": [],
        "all_events": events,
    }
def _extract_one_terminals(raw_rows: list) -> tuple:
    def _find_terminal_by_event(rows, target_event):
        for row in rows:
            if not isinstance(row, list):
                continue
            if not any(target_event in t for t in row):
                continue
            candidates = []
            for t in row:
                t = t.strip()
                if not t or len(t) < 4:
                    continue
                if re.match(r'^\d{4}-\d{2}-\d{2}', t):
                    continue
                if re.match(r'^\d{2}:\d{2}$', t):
                    continue
                if target_event in t:
                    continue
                comma_idx = t.find(",")
                if 0 < comma_idx < 20:
                    continue
                candidates.append(t)
            if candidates:
                unique = list(dict.fromkeys(candidates))
                return max(unique, key=len)
        return None

    def _find_terminal_backwards(rows):
        """Scan from last row backwards, return first terminal-like text."""
        term_kw = ["TERMINAL", "GATEWAY", "DEPOT", "LOGISTICS"]
        for row in reversed(rows):
            if not isinstance(row, list):
                continue
            for t in row:
                t = t.strip()
                if any(k in t.upper() for k in term_kw) and len(t) < 80:
                    return t
        return None

    pol_terminal = _find_terminal_by_event(raw_rows, "Loaded on Vessel at Port of Loading")
    pod_terminal = _find_terminal_backwards(raw_rows)
    return pol_terminal, pod_terminal


# ══════════════════════════════════════════════════════════════════════
#  EVERGREEN PARSER
# ══════════════════════════════════════════════════════════════════════

def _parse_evergreen(raw, number, container_moves=None, container_number=None):
    """Parse Evergreen basic info + container moves → standard tracking dict.
    
    raw = dict from basic info JS (POL, POD, ETD, ETA, arrival vessel)
    container_moves = list from popup JS (events with vessels, transshipments)
    """
    if not raw or not isinstance(raw, dict):
        return {"error": "Empty Evergreen data"}

    def _eg_city(s):
        return re.sub(r'\s*\([A-Z]{2}\)\s*$', '', (s or "")).strip().upper()

    def _eg_vessel(s):
        if not s or not s.strip():
            return None, None
        text = s.strip()
        hyphen = text.rfind("-")
        if hyphen > 0:
            voyage = text[hyphen + 1:].strip()
            before = text[:hyphen].strip()
            tokens = before.split()
            if tokens and re.match(r'^\d{3,4}$', tokens[-1]):
                vessel = " ".join(tokens[:-1])
            else:
                vessel = before
            return vessel, voyage
        return _split_vessel_voyage(text)

    # ── Parse basic info ──
    pol_city = _eg_city(raw.get("Port of Loading", ""))
    pod_city = _eg_city(raw.get("Port of Discharge", ""))
    receipt_city = _eg_city(raw.get("Place of Receipt", ""))
    delivery_city = _eg_city(raw.get("Place of Delivery", ""))
    etd = _parse_date(raw.get("Estimated On Board Date", ""))
    eta = _parse_date(raw.get("Estimated Arrival Date", ""))
    loc_raw = raw.get("Location", "")
    arrival_vessel, arrival_voyage = _eg_vessel(
        raw.get("Estimated Arrival Vessel/Voyage", ""))

    # ── Build segments from container moves ──
    segments = []
    events = []

    if container_moves:
        current_seg = None
        for move in container_moves:
            date = _parse_date(move.get("date", ""))
            move_type = (move.get("move") or "").strip()
            location = _eg_city(move.get("location", ""))
            vessel_raw = (move.get("vessel") or "").strip()
            vessel, voyage = _eg_vessel(vessel_raw) if vessel_raw else (None, None)

            ev = {
                "date": date, "city": location, "terminal": None,
                "type": move_type, "event": move_type,
                "location": location, "vessel": vessel, "voyage": voyage,
                "is_vessel": bool(vessel),
            }
            events.append(ev)

            move_lower = move_type.lower()

            if "loaded" in move_lower and "vessel" in move_lower and vessel:
                if current_seg and current_seg["vessel"] != vessel:
                    segments.append(current_seg)
                current_seg = {
                    "vessel": vessel, "voyage": voyage,
                    "load_port": location, "load_terminal": None,
                    "load_date": date, "depart_date": date,
                    "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
                }

            elif ("discharged" in move_lower or "transshipping" in move_lower) and current_seg:
                current_seg["arrive_port"] = location
                current_seg["arrive_date"] = date

        if current_seg:
            segments.append(current_seg)

    # ── Fallback: no moves, build from basic info only ──
    if not segments:
        segments = [{
            "vessel": arrival_vessel, "voyage": arrival_voyage,
            "load_port": pol_city, "load_terminal": None,
            "load_date": etd, "depart_date": etd,
            "arrive_port": pod_city, "arrive_terminal": None,
            "arrive_date": eta,
        }]

    # ── Fill last segment arrive from basic info if still in transit ──
    last = segments[-1]
    if not last.get("arrive_port"):
        last["arrive_port"] = pod_city
        last["arrive_date"] = eta

    # ── If arrival vessel from plan moves differs from last segment, add final segment ──
    if arrival_vessel and last["vessel"] and arrival_vessel != last["vessel"]:
        ts_port = last.get("arrive_port") or ""
        segments.append({
            "vessel": arrival_vessel, "voyage": arrival_voyage,
            "load_port": ts_port, "load_terminal": None,
            "load_date": None, "depart_date": None,
            "arrive_port": pod_city, "arrive_terminal": None,
            "arrive_date": eta,
        })

    result = _build_result("Evergreen", number, segments, events)

    # ── Override with authoritative basic info ──
    if eta:
        result["eta"] = eta
    if arrival_vessel:
        result["arrival_vessel"] = arrival_vessel
    if arrival_voyage:
        result["arrival_voyage"] = arrival_voyage
    if container_number:
        result["tracking_number"] = container_number

    # ── Pre-carriage from Place of Receipt vs POL ──
    if receipt_city and _norm_city(receipt_city) != _norm_city(pol_city):
        result["pre_carriage"] = [{
            "receipt_place": receipt_city.title(),
            "departure_date": None,
            "departure_terminal": None,
            "transport_mode": "Truck",
        }]

    # ── On-carriage from Place of Delivery vs POD ──
    if delivery_city and _norm_city(delivery_city) != _norm_city(pod_city):
        result["carrier_on_carriage"] = [{
            "arrival_place": delivery_city.title(),
            "arrival_date": None,
            "transport_mode": "Truck",
        }]

    return result

def _parse_cosco(raw, number: str) -> dict:
    """Post-process COSCO AI vision result.
    Fixes POL/pre-carriage by finding first vessel event.
    Detects transshipments by vessel changes.
    Extracts terminals from events.
    """
    if not raw or not isinstance(raw, dict):
        return {"error": "Empty COSCO data"}

    events = raw.get("all_events") or []
    if not events:
        return raw  # nothing to fix

    # ── Find first and last vessel events ──
    first_vessel_ev = None
    last_vessel_ev = None
    vessel_events = []

    for ev in events:
        if ev.get("vessel"):
            if not first_vessel_ev:
                first_vessel_ev = ev
            last_vessel_ev = ev
            vessel_events.append(ev)

    if not first_vessel_ev:
        return raw  # no vessel info, can't fix

    # ── Real POL = first vessel event's location ──
    pol_city = (first_vessel_ev.get("location") or "").strip()
    pol_terminal = first_vessel_ev.get("terminal")
    etd = first_vessel_ev.get("date")
    loaded_vessel = first_vessel_ev.get("vessel")
    loaded_voyage = first_vessel_ev.get("voyage")

    # ── Real POD = last vessel event's location ──
    pod_city = (last_vessel_ev.get("location") or "").strip()
    pod_terminal = last_vessel_ev.get("terminal")
    eta = last_vessel_ev.get("date")
    arrival_vessel = last_vessel_ev.get("vessel")
    arrival_voyage = last_vessel_ev.get("voyage")

    # ── Pre-carriage: events before first vessel at different city ──
    pre_carriage = []
    pol_norm = _norm_city(pol_city)
    for ev in events:
        if ev.get("vessel"):
            break  # stop at first vessel event
        ev_city = (ev.get("location") or "").strip()
        if _norm_city(ev_city) != pol_norm and ev_city:
            pre_carriage.append({
                "receipt_place": ev_city,
                "departure_date": ev.get("date"),
                "departure_terminal": ev.get("terminal"),
                "transport_mode": "Truck",
            })

    # ── On-carriage: events after last vessel at different city ──
    carrier_on_carriage = []
    pod_norm = _norm_city(pod_city)
    past_last_vessel = False
    for ev in events:
        if ev is last_vessel_ev:
            past_last_vessel = True
            continue
        if past_last_vessel:
            ev_city = (ev.get("location") or "").strip()
            if _norm_city(ev_city) != pod_norm and ev_city:
                carrier_on_carriage.append({
                    "arrival_place": ev_city,
                    "arrival_date": ev.get("date"),
                    "transport_mode": "Truck",
                })

    # ── Transshipments: vessel changes between events ──
    transshipments = []
    segments = []
    current_vessel = None
    current_seg = None

    for ev in vessel_events:
        v = ev.get("vessel")
        if v != current_vessel:
            if current_seg:
                current_seg["arrive_port"] = (ev.get("location") or "").strip()
                current_seg["arrive_date"] = ev.get("date")
                current_seg["arrive_terminal"] = ev.get("terminal")
                segments.append(current_seg)
            current_seg = {
                "vessel": v, "voyage": ev.get("voyage"),
                "load_port": (ev.get("location") or "").strip(),
                "load_terminal": ev.get("terminal"),
                "load_date": ev.get("date"), "depart_date": ev.get("date"),
                "arrive_port": None, "arrive_terminal": None, "arrive_date": None,
            }
            current_vessel = v
        else:
            if current_seg:
                current_seg["arrive_port"] = (ev.get("location") or "").strip()
                current_seg["arrive_date"] = ev.get("date")
                current_seg["arrive_terminal"] = ev.get("terminal")

    if current_seg:
        segments.append(current_seg)

    direct = len(segments) <= 1

    if len(segments) > 1:
        for i in range(len(segments) - 1):
            seg_out = segments[i]
            seg_in = segments[i + 1]
            transshipments.append({
                "port": seg_out.get("arrive_port") or seg_in.get("load_port"),
                "terminal": seg_in.get("load_terminal"),
                "arrival_terminal": seg_out.get("arrive_terminal"),
                "eta": seg_out.get("arrive_date"),
                "etd": seg_in.get("depart_date"),
                "vessel_in": seg_out.get("vessel"),
                "voyage_in": seg_out.get("voyage"),
                "vessel_out": seg_in.get("vessel"),
                "voyage_out": seg_in.get("voyage"),
            })
        arrival_vessel = segments[-1].get("vessel")
        arrival_voyage = segments[-1].get("voyage")

    # ── Apply Chinese port suffix ──
    pol_city = _add_pt(pol_city) if pol_city else pol_city
    pod_city = _add_pt(pod_city) if pod_city else pod_city

    # ── Build final result ──
    result = {
        "carrier": "COSCO",
        "tracking_number": raw.get("tracking_number", number),
        "status": raw.get("status", "In Transit"),
        "container_type": raw.get("container_type"),
        "pol": pol_city,
        "pol_terminal": pol_terminal,
        "etd": etd,
        "loaded_vessel": loaded_vessel,
        "loaded_voyage": loaded_voyage,
        "pod": pod_city,
        "pod_terminal": pod_terminal,
        "eta": eta,
        "arrival_vessel": arrival_vessel,
        "arrival_voyage": arrival_voyage,
        "direct": direct,
        "transshipments": transshipments,
        "pre_carriage": pre_carriage,
        "carrier_on_carriage": carrier_on_carriage,
        "all_events": events,
    }

    return result

_PARSERS = {
    "COSCO": _parse_cosco,
    "Evergreen": _parse_evergreen,
    "Maersk": _parse_maersk,
    "Hapag-Lloyd": _parse_hapag,
    "ONE": _parse_one,
    "Yang Ming": _parse_yangming,
    "HMM": _parse_hmm,
    "MSC": _parse_msc,
    "ZIMU": _parse_zim,
}


def parse_console(carrier_key: str, raw_json, tracking_number: str = "", **kwargs) -> dict | None:
    """
    Parse raw console JSON into standard tracking dict.
    Returns dict on success, None if carrier not supported or data empty.
    Extra kwargs (e.g. delivery_place) are forwarded to the carrier parser.
    """
    parser = _PARSERS.get(carrier_key)
    if not parser:
        return None

    if not raw_json:
        log.warning("Console parse: empty data for %s", carrier_key)
        return None

    try:
        result = parser(raw_json, tracking_number, **kwargs)
        if "error" in result:
            log.warning("Console parse %s: %s", carrier_key, result["error"])
            return None
        log.info("Console parse %s SUCCESS: pol=%s pod=%s etd=%s vessel=%s",
                 carrier_key, result.get("pol"), result.get("pod"),
                 result.get("etd"), result.get("loaded_vessel"))
        return result
    except Exception as e:
        log.error("Console parse %s FAILED: %s", carrier_key, e)
        return None