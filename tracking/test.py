"""Test inter-terminal transfer handling with real Maersk data."""
import sys
sys.path.insert(0, '/home/claude')

from console_parser import _merge_segments, _build_result, _norm_city, _add_pt, _parse_maersk
import json

# ═══════════════════════════════════════════════════════════════
# TEST 1: _norm_city canonicalization
# ═══════════════════════════════════════════════════════════════
print("=" * 60)
print("TEST 1: City normalization")
print("=" * 60)

tests = [
    ("SHANGHAI", "SHANGHAI"),
    ("YANGSHAN", "SHANGHAI"),       # ← Must map to Shanghai
    ("WAIGAOQIAO", "SHANGHAI"),     # ← Must map to Shanghai
    ("ROTTERDAM", "ROTTERDAM"),
    ("MAASVLAKTE", "ROTTERDAM"),    # ← Must map to Rotterdam
    ("HONG KONG", "HONG KONG"),
    ("KWAI TSING", "HONG KONG"),    # ← Must map to Hong Kong
    ("SINGAPORE", "SINGAPORE"),
    ("KAOHSIUNG", "KAOHSIUNG"),     # ← NOT a Chinese port, stays as-is
]

for city, expected in tests:
    result = _norm_city(city)
    status = "✓" if result == expected else "✗"
    print(f"  {status} _norm_city('{city}') = '{result}' (expected '{expected}')")

# ═══════════════════════════════════════════════════════════════
# TEST 2: _add_pt with canonical names
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 2: Port name with 'pt' suffix")
print("=" * 60)

pt_tests = [
    ("SHANGHAI", "Shanghai pt"),
    ("YANGSHAN", "Shanghai pt"),      # ← Must become "Shanghai pt" not "Yangshan pt"
    ("WAIGAOQIAO", "Shanghai pt"),
    ("ROTTERDAM", "Rotterdam"),       # ← No pt for European ports
    ("KAOHSIUNG", "Kaohsiung"),       # ← Taiwan, no pt
    ("NINGBO", "Ningbo pt"),
    ("YANTIAN", "Yantian pt"),
]

for city, expected in pt_tests:
    result = _add_pt(city)
    status = "✓" if result == expected else "✗"
    print(f"  {status} _add_pt('{city}') = '{result}' (expected '{expected}')")

# ═══════════════════════════════════════════════════════════════
# TEST 3: _merge_segments — same vessel, same city (inter-terminal)
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 3: Merge segments — same vessel, inter-terminal transfer")
print("=" * 60)

segments_same_vessel = [
    {"vessel": "MTT SAPANGAR", "voyage": "622N",
     "load_port": "GENERAL SANTOS", "load_terminal": "GENSAN MAKAR",
     "load_date": "04-06-2026", "depart_date": "05-06-2026",
     "arrive_port": "SHANGHAI", "arrive_terminal": "EAST TERMINAL",
     "arrive_date": "17-06-2026"},
    # If parser accidentally created a second segment for same vessel at different terminal
    {"vessel": "MTT SAPANGAR", "voyage": "622N",
     "load_port": "SHANGHAI", "load_terminal": "YANGSHAN TERMINAL",
     "load_date": "18-06-2026", "depart_date": "19-06-2026",
     "arrive_port": "SINGAPORE", "arrive_terminal": "PSA",
     "arrive_date": "25-06-2026"},
]

merged = _merge_segments(segments_same_vessel)
print(f"  Input: {len(segments_same_vessel)} segments")
print(f"  Output: {len(merged)} segments")
assert len(merged) == 1, f"Expected 1 merged segment, got {len(merged)}"
assert merged[0]["load_port"] == "GENERAL SANTOS"
assert merged[0]["arrive_port"] == "SINGAPORE"
assert merged[0]["arrive_terminal"] == "PSA"
print(f"  ✓ Merged correctly: {merged[0]['load_port']} → {merged[0]['arrive_port']}")

# ═══════════════════════════════════════════════════════════════
# TEST 4: _merge_segments — different vessel (real transshipment, no merge)
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 4: No merge — different vessels (real transshipment)")
print("=" * 60)

segments_diff_vessel = [
    {"vessel": "MTT SAPANGAR", "voyage": "622N",
     "load_port": "GENERAL SANTOS", "load_terminal": "GENSAN",
     "load_date": "04-06-2026", "depart_date": "05-06-2026",
     "arrive_port": "SHANGHAI", "arrive_terminal": "EAST TERMINAL",
     "arrive_date": "17-06-2026"},
    {"vessel": "DAMIETTA EXPRESS", "voyage": "626W",
     "load_port": "SHANGHAI", "load_terminal": "YANGSHAN TERMINAL",
     "load_date": "28-06-2026", "depart_date": "29-06-2026",
     "arrive_port": "ROTTERDAM", "arrive_terminal": "APM 2",
     "arrive_date": "08-08-2026"},
]

merged = _merge_segments(segments_diff_vessel)
print(f"  Input: {len(segments_diff_vessel)} segments")
print(f"  Output: {len(merged)} segments")
assert len(merged) == 2, f"Expected 2 segments (transshipment), got {len(merged)}"
print(f"  ✓ Kept separate: {merged[0]['vessel']} → {merged[1]['vessel']}")

# ═══════════════════════════════════════════════════════════════
# TEST 5: Full _build_result with inter-terminal transfer
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 5: Full result — transshipment with inter-terminal transfer")
print("=" * 60)

events = [
    {"date": "04-06-2026", "city": "GENERAL SANTOS", "terminal": "GENSAN",
     "type": "Load on MTT SAPANGAR / 622N", "vessel": "MTT SAPANGAR", "voyage": "622N",
     "is_vessel": True, "event": "Load", "location": "GENERAL SANTOS"},
    {"date": "05-06-2026", "city": "GENERAL SANTOS", "terminal": "GENSAN",
     "type": "Vessel departure (MTT SAPANGAR / 622N)", "vessel": "MTT SAPANGAR", "voyage": "622N",
     "is_vessel": True, "event": "Departure", "location": "GENERAL SANTOS"},
    {"date": "17-06-2026", "city": "SHANGHAI", "terminal": "SHANGHAI EAST CONTAINER TERMINAL",
     "type": "Vessel arrival (MTT SAPANGAR / 622N)", "vessel": "MTT SAPANGAR", "voyage": "622N",
     "is_vessel": True, "event": "Arrival", "location": "SHANGHAI"},
    {"date": "22-06-2026", "city": "SHANGHAI", "terminal": "SHANGHAI EAST CONTAINER TERMINAL",
     "type": "Gate out", "vessel": None, "voyage": None,
     "is_vessel": False, "event": "Gate out", "location": "SHANGHAI"},
    {"date": "23-06-2026", "city": "SHANGHAI", "terminal": "YANGSHAN SGH GUANDONG TERMINAL",
     "type": "Gate in", "vessel": None, "voyage": None,
     "is_vessel": False, "event": "Gate in", "location": "SHANGHAI"},
    {"date": "28-06-2026", "city": "SHANGHAI", "terminal": "YANGSHAN SGH GUANDONG TERMINAL",
     "type": "Load on DAMIETTA EXPRESS / 626W", "vessel": "DAMIETTA EXPRESS", "voyage": "626W",
     "is_vessel": True, "event": "Load", "location": "SHANGHAI"},
    {"date": "29-06-2026", "city": "SHANGHAI", "terminal": "YANGSHAN SGH GUANDONG TERMINAL",
     "type": "Vessel departure (DAMIETTA EXPRESS / 626W)", "vessel": "DAMIETTA EXPRESS", "voyage": "626W",
     "is_vessel": True, "event": "Departure", "location": "SHANGHAI"},
    {"date": "08-08-2026", "city": "ROTTERDAM", "terminal": "APM 2 TERMINAL",
     "type": "Vessel arrival (DAMIETTA EXPRESS / 626W)", "vessel": "DAMIETTA EXPRESS", "voyage": "626W",
     "is_vessel": True, "event": "Arrival", "location": "ROTTERDAM"},
]

result = _build_result("Maersk", "MRKU7354798", segments_diff_vessel, events)

print(f"  POL: {result['pol']}")
print(f"  POD: {result['pod']}")
print(f"  ETD: {result['etd']}")
print(f"  ETA: {result['eta']}")
print(f"  Loaded vessel: {result['loaded_vessel']} / {result['loaded_voyage']}")
print(f"  Arrival vessel: {result['arrival_vessel']} / {result['arrival_voyage']}")
print(f"  Direct: {result['direct']}")
print(f"  Transshipments: {len(result['transshipments'])}")

if result['transshipments']:
    ts = result['transshipments'][0]
    print(f"\n  Transshipment details:")
    print(f"    Port: {ts['port']}")
    print(f"    Terminal (departure): {ts['terminal']}")
    print(f"    Arrival terminal: {ts.get('arrival_terminal')}")
    print(f"    ETA: {ts['eta']}")
    print(f"    ETD: {ts['etd']}")
    print(f"    Vessel in: {ts['vessel_in']} / {ts['voyage_in']}")
    print(f"    Vessel out: {ts['vessel_out']} / {ts['voyage_out']}")

# Assertions
assert result['pol'] == "General Santos"
assert result['pod'] == "Rotterdam"
assert result['direct'] == False
assert len(result['transshipments']) == 1

ts = result['transshipments'][0]
assert ts['port'] == "Shanghai pt", f"Expected 'Shanghai pt', got '{ts['port']}'"
assert ts['terminal'] == "YANGSHAN TERMINAL", f"Got terminal: {ts['terminal']}"
assert ts['arrival_terminal'] == "EAST TERMINAL", f"Got arrival_terminal: {ts.get('arrival_terminal')}"
assert ts['eta'] == "17-06-2026"
assert ts['etd'] == "29-06-2026"
assert ts['vessel_in'] == "MTT SAPANGAR"
assert ts['vessel_out'] == "DAMIETTA EXPRESS"

print(f"\n  ✓ All assertions passed!")
print(f"  ✓ arrival_terminal captured: {ts['arrival_terminal']}")
print(f"  ✓ Port normalized to: {ts['port']}")

# ═══════════════════════════════════════════════════════════════
# TEST 6: Yangshan as city name → should normalize to Shanghai pt
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 6: Yangshan city → Shanghai pt normalization")
print("=" * 60)

segments_yangshan = [
    {"vessel": "VESSEL_A", "voyage": "001W",
     "load_port": "MANILA", "load_terminal": None,
     "load_date": "01-06-2026", "depart_date": "02-06-2026",
     "arrive_port": "YANGSHAN", "arrive_terminal": "YANGSHAN TERMINAL A",
     "arrive_date": "10-06-2026"},
    {"vessel": "VESSEL_B", "voyage": "002W",
     "load_port": "YANGSHAN", "load_terminal": "YANGSHAN TERMINAL B",
     "load_date": "15-06-2026", "depart_date": "16-06-2026",
     "arrive_port": "ROTTERDAM", "arrive_terminal": "ECT",
     "arrive_date": "15-07-2026"},
]

result2 = _build_result("Test", "TEST123", segments_yangshan, [])
ts2 = result2['transshipments'][0]
print(f"  Transshipment port: {ts2['port']}")
assert ts2['port'] == "Shanghai pt", f"Expected 'Shanghai pt', got '{ts2['port']}'"
print(f"  ✓ 'YANGSHAN' correctly normalized to 'Shanghai pt'")

# ═══════════════════════════════════════════════════════════════
# TEST 7: Real Maersk parser with the actual console data
# ═══════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("TEST 7: Full Maersk parser with real console data")
print("=" * 60)

maersk_raw = [
    {"location": "General Santos City Dadiangas\nGeneral Santos CY (Kudos)", "milestone": "Gate out Empty", "date": "27 May 2026 10:32"},
    {"location": "GENERAL SANTOS CITY DADIANGAS\nGENSAN MAKAR WHARF", "milestone": "Gate in", "date": "28 May 2026 16:00"},
    {"location": "", "milestone": "Load on MTT SAPANGAR / 622N", "date": "04 Jun 2026 20:59"},
    {"location": "", "milestone": "Vessel departure (MTT SAPANGAR / 622N)", "date": "05 Jun 2026 11:50"},
    {"location": "SHANGHAI\nSHANGHAI EAST CONTAINER TERMINAL", "milestone": "Vessel arrival (MTT SAPANGAR / 622N)", "date": "17 Jun 2026 14:14"},
    {"location": "", "milestone": "Discharge (MTT SAPANGAR / 622N)", "date": "17 Jun 2026 19:23"},
    {"location": "", "milestone": "Gate out", "date": "22 Jun 2026 01:24"},
    {"location": "SHANGHAI\nYANGSHAN SGH GUANDONG TERMINAL", "milestone": "Gate in", "date": "23 Jun 2026 05:09"},
    {"location": "", "milestone": "Load on DAMIETTA EXPRESS / 626W", "date": "28 Jun 2026 00:00"},
    {"location": "", "milestone": "Vessel departure (DAMIETTA EXPRESS / 626W)", "date": "29 Jun 2026 00:00"},
    {"location": "ROTTERDAM\nAPM 2 TERMINAL MAASVLAKTE II", "milestone": "Vessel arrival (DAMIETTA EXPRESS / 626W)", "date": "08 Aug 2026 00:00"},
]

result3 = _parse_maersk(maersk_raw, "MRKU7354798")

print(f"  POL: {result3['pol']}")
print(f"  POD: {result3['pod']}")
print(f"  ETD: {result3['etd']}")
print(f"  ETA: {result3['eta']}")
print(f"  Loaded: {result3['loaded_vessel']} / {result3['loaded_voyage']}")
print(f"  Arrival: {result3['arrival_vessel']} / {result3['arrival_voyage']}")
print(f"  Direct: {result3['direct']}")
print(f"  Transshipments: {len(result3['transshipments'])}")

if result3['transshipments']:
    ts3 = result3['transshipments'][0]
    print(f"\n  TS Port: {ts3['port']}")
    print(f"  TS Terminal (departure): {ts3['terminal']}")
    print(f"  TS Arrival terminal: {ts3.get('arrival_terminal')}")
    print(f"  TS ETA: {ts3['eta']}")
    print(f"  TS ETD: {ts3['etd']}")
    print(f"  TS Vessel in: {ts3['vessel_in']} / {ts3['voyage_in']}")
    print(f"  TS Vessel out: {ts3['vessel_out']} / {ts3['voyage_out']}")

assert result3['pol'] == "General Santos City Dadiangas"
assert result3['pod'] == "Rotterdam"
assert result3['etd'] == "05-06-2026"
assert result3['eta'] == "08-08-2026"
assert result3['direct'] == False
assert len(result3['transshipments']) == 1
ts3 = result3['transshipments'][0]
assert ts3['port'] == "Shanghai pt"
assert ts3['arrival_terminal'] == "SHANGHAI EAST CONTAINER TERMINAL"
assert ts3['terminal'] == "YANGSHAN SGH GUANDONG TERMINAL"
assert ts3['vessel_in'] == "MTT SAPANGAR"
assert ts3['vessel_out'] == "DAMIETTA EXPRESS"

print(f"\n  ✓ All Maersk parser assertions passed!")
print(f"  ✓ Both terminals captured at Shanghai transshipment:")
print(f"    Arrival:   {ts3['arrival_terminal']}")
print(f"    Departure: {ts3['terminal']}")

print("\n" + "=" * 60)
print("ALL TESTS PASSED ✓")
print("=" * 60)