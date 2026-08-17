"""
services/extractor.py — PDF → Gemini AI extraction engine
==========================================================
Sends PDFs to Google Gemini and extracts structured shipping document data.

Identification rules:
  - CONSIGNEE contains JORDEX → MASTER BILL OF LADING
  - CONSIGNEE is any other company → HOUSE BILL OF LADING
  - bl_type: ORIGINAL (3 originals) or SEA WAYBILL (0/1 originals)
  - Container number: exactly 4 uppercase letters + 7 digits (ISO 6346)
  - Non-BL documents return skip=true with document_title

Usage:
    from services.extractor import extract_document
    result = extract_document("/path/to/file.pdf")
"""

import os
import re
import json
import base64
import requests

from config import cfg, get_logger
from services.db import log_llm_call

log = get_logger(__name__)


# ── Carrier name → Jordex dropdown search code ────────────────────
CARRIER_NAME_TO_CODE = {
    "HAPAG-LLOYD": "HAPAG LLOYD",
    "HAPAG LLOYD": "HAPAG LLOYD",
    "HAPAG-LLOYD AKTIENGESELLSCHAFT": "HAPAG LLOYD",
    "OOCL": "OOLU",
    "ORIENT OVERSEAS CONTAINER LINE": "OOLU",
    "YANG MING": "YMJA",
    "YANG MING LINE": "YMJA",
    "YANG MING MARINE": "YMJA",
    "MSC": "MSCU",
    "MEDITERRANEAN SHIPPING COMPANY": "MSCU",
    "MEDITERRANEAN SHIPPING CO": "MSCU",
    "MAERSK": "MAEU",
    "MAERSK LINE": "MAEU",
    "A.P. MOLLER - MAERSK": "MAEU",
    "AP MOLLER MAERSK": "MAEU",
    "OCEAN NETWORK EXPRESS": "ONEY",
    "ONE LINE": "ONEY",
    "ONE": "ONEY",
    "EVERGREEN": "EGLV",
    "EVERGREEN LINE": "EGLV",
    "EVERGREEN MARINE": "EGLV",
    "EMC": "EGLV",
    "COSCO": "COEU",
    "COSCO SHIPPING": "COEU",
    "COSCO SHIPPING LINES": "COEU",
    "HMM": "HDMU",
    "HYUNDAI MERCHANT MARINE": "HDMU",
    "HMM CO": "HDMU",
    "ZIM": "ZIMU",
    "ZIM INTEGRATED SHIPPING": "ZIMU",
    "ZIM LINE": "ZIMU",
    "ZIM INTEGRATED SHIPPING SERVICES LTD": "ZIMU",
    "PIL": "PCIU",
    "PACIFIC INTERNATIONAL LINES": "PCIU",
    "WAN HAI": "WHLC",
    "WAN HAI LINES": "WHLC",
    "WHL": "WHLC",
}

# ISO 6346 container number pattern
CONTAINER_PATTERN = re.compile(r'(?<![A-Z])[A-Z]{4}\d{7}(?!\d)')


# ══════════════════════════════════════════════════════════════════════
#  PROMPTS (exact same as original extractor.py)
# ══════════════════════════════════════════════════════════════════════

EXTRACTION_PROMPT = """You are a logistics document extraction AI used by a freight forwarder (JORDEX).
Analyze this shipping document PDF. Follow the steps IN ORDER. Do not skip ahead.

=====================================================================
STEP 1 — CLASSIFY THE DOCUMENT (DO THIS FIRST, BEFORE ANYTHING ELSE)
=====================================================================

BEFORE extracting any fields, determine what type of document this is.
Read the TITLE, HEADER, and FIRST FEW LINES of the document carefully.

CHECK FOR THESE NON-BL INDICATORS FIRST:
  - Words: "DEBIT NOTE", "CREDIT NOTE", "INVOICE", "ARRIVAL NOTICE",
    "BOOKING CONFIRMATION", "PACKING LIST", "CERTIFICATE OF ORIGIN", "PRE-ALERT", "PRE ALERT"
  - Currency amounts: USD, EUR, GBP followed by numbers (e.g. USD 35.00)
  - Charge codes: DR, CR, RATE, AMOUNT, TOTAL, PER CONTAINER
  - Billing language: "Bill To", "Invoice No", "Due Date", "Payment Terms"
  - Tabular charges: lines with service descriptions and monetary amounts

A DEBIT NOTE typically contains:
  - Header saying "DEBIT NOTE" or "D/N" or "DEBIT ADVICE"
  - A debit note number (e.g. DL26050640HK)
  - Currency charges (e.g. USD 35.00/CONTAINER)
  - May reference a BL number, vessel, port — but it is NOT a BL itself
  - It is a financial document, not a transport document

A PRE-ALERT typically contains:
  - Header saying "PRE-ALERT" or "PRE ALERT"
  - Used to notify the agent of an upcoming shipment
  - Not a BL itself

AN ARRIVAL NOTICE typically contains:
  - Header saying "ARRIVAL NOTICE" or "NOTICE OF ARRIVAL"
  - ETA, vessel/voyage info, charges breakdown
  - It references a shipment but is NOT a BL itself

AN INVOICE typically contains:
  - Header saying "INVOICE" or "TAX INVOICE"
  - Invoice number, line items with amounts
  - Bill To / addressee section

IF ANY of the above non-BL indicators are found, the document is NOT a BL.
You MUST still identify the document type. NEVER return "UNKNOWN".
When generating your output (using the unified JSON structure at the end of this prompt), you MUST set "skip": true and fill the "document_title" field.

- A Packing List is NOT a Bill of Lading even if it contains shipping fields like 
  Port of Loading, Port of Discharge, Vessel, etc.
MANDATORY document_title values (pick the BEST match):
  - Header contains "DEBIT NOTE" or "D/N" or "DEBIT ADVICE" → "DEBIT NOTE"
  - Header contains "CREDIT NOTE" → "CREDIT NOTE"  
  - Header contains "ARRIVAL NOTICE" or "NOTICE OF ARRIVAL" → "ARRIVAL NOTICE"
  - Header contains "PACKING LIST" → "PACKING LIST"
  - Header contains "CERTIFICATE OF ORIGIN" → "CERTIFICATE OF ORIGIN"
  - Header contains "BOOKING CONFIRMATION" → "BOOKING CONFIRMATION"
  - Header contains "PRE-ALERT" or "PRE ALERT" → "PRE-ALERT"
  - Header contains PACKING LIST → "PACKING LIST"
  - Header contains "INVOICE" or "TAX INVOICE":
      If the word "JORDEX" appears ANYWHERE on the invoice (e.g., as Addressee, Bill To) → "AGENT INVOICE"
      If "JORDEX" does NOT appear → "COMMERCIAL INVOICE"
      CRITICAL: NEVER return just "INVOICE". Always choose AGENT INVOICE or COMMERCIAL INVOICE.
  - Header contains "DELIVERY ORDER" → "DELIVERY ORDER"
  - Header contains "MANIFEST" → "MANIFEST"
  - Anything else → Use the EXACT header text (e.g. "FREIGHT INVOICE", "STORAGE NOTICE")
  
CRITICAL: "UNKNOWN" is NEVER acceptable. Read the document header/title and use it.
If you truly cannot read any header text, use "OTHER DOCUMENT".

CRITICAL: A debit note or invoice may mention vessel names, port names, BL numbers,
and container numbers as REFERENCES. That does NOT make it a Bill of Lading.
Financial documents reference shipments. Only actual BL documents should be extracted.

ONLY if NONE of the above non-BL indicators are found, proceed to Step 2.

A document IS a BL (or should be extracted like one) if it has ALL of these together:
  - A dedicated Shipper box with a company name/address
  - A dedicated Consignee box with a company name/address
  - A B/L No., Sea Waybill No., or Bill of Lading No. field
  - Vessel/Voyage, Port of Loading, Port of Discharge fields
  - "Shipped on Board" date and carrier signature
  - Header/title containing "BILL OF LADING" or "WAYBILL" or "B/L"

OR if the document header explicitly says "SHIPPING ADVICE" or "BOOKING CONFIRMATION" (extract exactly like a BL. Do NOT skip).

IMPORTANT: "SEA WAYBILL" IS a type of Bill of Lading. Do NOT skip it.

=====================================================================
STEP 2 — MASTER BL vs HOUSE BL (ONLY FOR BL DOCUMENTS)
=====================================================================

FIELD RULES:
- "Place of Receipt by Pre-Carrier" = pre_carriage origin. This is NOT the Port of Loading.
  Map it to "place_of_receipt", never to "port_of_loading".
- "Port of Loading" = the actual sea port where vessel loads cargo.
- "Port of Discharge" = the actual sea port where vessel unloads.
- "Final Destination" or "Place of Delivery" = final inland delivery point.
  If this is just a country name (e.g. "NETHERLANDS") and Port of Discharge is a city 
  in that country (e.g. "ROTTERDAM"), treat them as the SAME location — use the city name.


There are ONLY two valid document types. No exceptions.

Read the CONSIGNEE box on the document:

  RULE A: CONSIGNEE contains "JORDEX" (any variation) →
    document_type = "MASTER BILL OF LADING"
    Example: "JORDEX SHIPPING & FORWARDING BV, AMBACHTSWEG 6, 3161 GL RHOON"

  RULE B: CONSIGNEE is any other company (NOT JORDEX) →
    document_type = "HOUSE BILL OF LADING"
    Example: "UNDIES INTERNATIONAL B.V., PROF. EYKMANWEG 21-23, 5144 ND WAALWIJK"

  RULE C (OVERRIDE): If the document features a prominent, massive ocean carrier logo 
  (e.g., CMA CGM, Maersk, MSC, Hapag-Lloyd) prominently at the top or in the header/background, 
  it indicates a direct ocean carrier bill of lading. In this case, set `has_prominent_carrier_logo` 
  to `true`. NVOCC logos (like "Jordex" or small forwarder logos) do NOT count; it must be an ocean carrier.

  RULE D: If the document header explicitly says "SHIPPING ADVICE" → 
    document_type = "SHIPPING ADVICE"

  RULE E: If the document header explicitly says "BOOKING CONFIRMATION" → 
    document_type = "BOOKING CONFIRMATION"

- "FOR DELIVERY, PLEASE APPLY TO" is a DELIVERY AGENT section, NOT the consignee.
  - If the document has both a CONSIGNEE box AND a "FOR DELIVERY" box,
    ONLY read the CONSIGNEE box. IGNORE the "FOR DELIVERY" section entirely.
  - JORDEX appearing in "FOR DELIVERY, PLEASE APPLY TO" does NOT make it an MBL.

CRITICAL:
  - The document header (e.g. "SEA WAYBILL") does NOT determine MBL vs HBL.
  - JORDEX in Delivery Agent, Notify, or Also Notify does NOT count.
  - ONLY the CONSIGNEE box and the presence of a PROMINENT CARRIER LOGO determine MBL vs HBL.
  - NEVER output "SEA WAYBILL" or any other text as document_type.

=====================================================================
STEP 3 — BL TYPE (ORIGINAL vs SEA WAYBILL)
=====================================================================

bl_type is SEPARATE from document_type.

Resolve bl_type to EXACTLY one of two values: "ORIGINAL" or "SEA WAYBILL".

How to determine:
  - Find "No. of original B(s)/L" or "original bills of lading have been signed"
  - If the number is 3, THREE → bl_type = "ORIGINAL"
  - If the number is 0, 1, ZERO, ONE, NIL → bl_type = "SEA WAYBILL"
  - If the document TITLE/HEADER explicitly says "SEA WAYBILL" → bl_type = "SEA WAYBILL"
  - If no originals count is mentioned → bl_type = "ORIGINAL"

CRITICAL — COPY WATERMARKS:
  - "COPY NON-NEGOTIABLE", "NON-NEGOTIABLE COPY", "COPY", "ORIGINAL" printed as watermarks
    or stamps DO NOT indicate a Sea Waybill. These are copy/print status markings.
  - A watermark like "COPY NON-NEGOTIABLE" at the bottom of the page is NOT the document title.
  - ONLY classify as Sea Waybill if the actual document HEADER/TITLE says "SEA WAYBILL".

Output ONLY "ORIGINAL" or "SEA WAYBILL" as the bl_type value.
Do NOT output the raw text like "THREE(3)" or "0". Resolve it.

=====================================================================
STEP 4 — REFERENCE NUMBER (B/L NUMBER / MBL NUMBER)
=====================================================================

Extract the B/L or Waybill reference number from:
  "B/L No.", "BL No", "Sea Waybill No.", "Waybill No.", "Bill of Lading No."

CRITICAL — EXTRACT THE COMPLETE NUMBER WITH ITS PREFIX:
  - BL numbers almost always have a carrier prefix (letters) followed by digits
    or an alphanumeric sequence. The prefix is PART of the number.
  - Examples: HLCUSZX2604CGUJ4, OOLU2168544270, MAEU123456789, COSU6789012345,
              FSNBS2604286, SNKO123456789
  - The prefix may be printed ABOVE, BEFORE, or NEAR the number in smaller text.
  - Some BLs print the carrier code and number on separate lines:
      "HLCU" on one line, "SZX2604CGUJ4" on the next line.
      In that case, COMBINE them: reference_number = "HLCUSZX2604CGUJ4"
  - NEVER return just the numeric portion without the prefix.

WHERE TO FIND THE FULL NUMBER:
  - Look at the labeled field: "B/L No.", "BL No.", "Waybill No."
  - Check the document header/title area
  - Look near the top-right corner of the document
  - If you see only digits in the BL No field, scan NEARBY text for the prefix

SELF-CHECK: The reference_number usually contains BOTH letters and digits.
  If you have only digits, you might be missing the prefix — look around. HOWEVER, some MBL numbers (especially Hapag-Lloyd or other direct carriers) are entirely numeric (e.g., starting with 2, like 270665003). Do NOT discard a valid reference number at the top-right just because it lacks letters.
  NEVER extract an HS CODE (e.g. HS CODE 940360) as a reference number.

=====================================================================
STEP 5 — CONTAINER NUMBER (STRICT ISO 6346 PATTERN)
=====================================================================

Container number = EXACTLY 4 UPPERCASE LETTERS + 7 DIGITS (total 11 characters).
Regex pattern: ^[A-Z]{4}[0-9]{7}$

SELF-CHECK BEFORE RETURNING: Count the characters in your container_no value.
  - It MUST have EXACTLY 4 letters then EXACTLY 7 digits. No more, no less.
  - If your value has more than 4 letters or more/fewer than 7 digits, it is WRONG.

CRITICAL: The following are just examples of PATTERNS. DO NOT output these specific values (e.g., XXXX1111111) as the actual container number under any circumstances!
VALID:   XXXX1111111 (X-X-X-X = 4 letters, 1111111 = 7 digits ✓)
VALID:   YYYY2222222, ZZZZ3333333, EXAM4444444, TEST5555555
INVALID: HLCUSZX2604CGUJ4 (7 letters + mixed — NOT a container, it is a BL reference!)
INVALID: OOLU2168544270 (10 digits — too many digits, this is a BL number)
INVALID: OOLJVU0265 (6 letters — too many letters)
INVALID: FSNBS2604286 (5 letters — this is a BL reference number, NOT a container)

WHERE CONTAINERS APPEAR IN COMPLEX LINES:
  RULE: Anything in parentheses (...) with 7+ characters is a BOOKING/SHIPMENT REFERENCE — IGNORE IT.
  The container number is ALWAYS the 4-letter+7-digit pattern AFTER the closing parenthesis.

  REAL EXAMPLE from actual documents (use this as your template):
  "(HLCUSZX2605ATUI0) UACU4095320/20'GP/HLK6210822/2050CTNS/16195.000KGS/29.800CBM/"
  "(HLCUSZX2605ATUI0) HLXU1290539/20'GP/HLK6210821/2050CTNS/16195.000KGS/29.800CBM"
    - (HLCUSZX2605ATUI0) = BOOKING REFERENCE (16 chars, 5 letters then alphanumeric) — SKIP entirely
    - UACU4095320 = CONTAINER 1 (U-A-C-U = 4 letters, 4095320 = 7 digits ✓)
    - HLXU1290539 = CONTAINER 2 (H-L-X-U = 4 letters, 1290539 = 7 digits ✓)
    - 20'GP → container_type = 20GP
    - HLK6210822, HLK6210821 = seal numbers
    - 2050CTNS → package_qty=2050, package_type=CTNS
    - 16195.000KGS → gross_weight=16195.000 KGS
    - 29.800CBM → measurement=29.800 CBM

  - Lines like: "(HLCUSZX2604CGUJ4) XXXX1111111/20' GP/HLK4005963/2700CTNS/19170.000KGS/29.300CBM"
    The parenthesized value (HLCUSZX2604CGUJ4) is a REFERENCE — ignore it.
    XXXX1111111 is the container (4 letters + 7 digits).
    After the first slash: 20' GP = container size/type.
    HLK4005963 = seal number.
    Remaining = package count, weight, volume for this container.
  - Extract: container_no=XXXX1111111, container_type=20GP, seal_no=HLK4005963,
    package_qty=2700, package_type=CTNS, gross_weight=19170.000 KGS, measurement=29.300 CBM
  - Reefer example: "XXXX1111111/40 REEF 9'6/NZMPI1814358/1008CTNS/25940.880KGS"
    → container_no=XXXX1111111, container_type=40RH (reefer high cube!), seal_no=NZMPI1814358
  - TABULAR ROW FORMAT (CRITICAL):
    Sometimes the container string is at the start of a tabular row with large spaces, like:
    "TRLU7523485/40HC/ML-VN0966584     4353 PACKAGES   CANDLES     23,942.000 KGS    72.590 CBM"
    You MUST parse this as ONE container entry! Do not leave weight/volume null.
    → container_no=TRLU7523485, container_type=40HC, seal_no=ML-VN0966584, package_qty=4353, package_type=PACKAGES, gross_weight=23942.000 KGS, measurement=72.590 CBM
  - MULTIPLE CONTAINERS TABLE FORMAT (CRITICAL):
    When multiple containers are listed in a table with columns for packages, weight, and measurement,
    you MUST extract the corresponding package qty, weight, and measurement for EACH container.
    Example:
    "ONEU9383360/PHAH15480        3,300 BAGS       2X40 RF...      26,070.00 KGS   54.00 CBM
     TLLU1211386/PHAH15498        3,300 BAGS                       26,070.00 KGS   54.00 CBM"
    → Container 1: container_no=ONEU9383360, seal_no=PHAH15480, package_qty=3300, package_type=BAGS, gross_weight=26070.000 KGS, measurement=54.000 CBM
    → Container 2: container_no=TLLU1211386, seal_no=PHAH15498, package_qty=3300, package_type=BAGS, gross_weight=26070.000 KGS, measurement=54.000 CBM

DISAMBIGUATION (SLASHES):
  - Container / Seal pattern: "XXXX1111111 / YMAU451322"
    → container_no=XXXX1111111, seal_no=YMAU451322
  - Container / Type / Seal pattern: "YYYY2222222/40HC/OOLLDJ0699"
    → container_no=YYYY2222222, container_type=40HC, seal_no=OOLLDJ0699
  - RULE: First value = container. If the second value is a size (e.g. 40HC, 20GP, 40RH), it is the container_type, and the third value is the seal_no.
  - CRITICAL: Never extract a seal string as a separate container.

PACKAGE DETAILS (IMPORTANT):
  - Always scan the text immediately adjacent to, above, or below the container number to find `package_qty`, `package_type`, `gross_weight`, and `measurement` specific to THAT container. 
  - Do not leave them null if the document breaks them down per container!

SUMMARY / TOTAL ROWS — DO NOT CREATE CONTAINER ENTRIES FOR THESE:
  - BLs with multiple containers often have a TOTAL/SUMMARY row at the bottom
    that sums up weights and volumes across all containers.
  - Example: A line showing "36693.800 KGS" and "58.500 CBM" WITHOUT any
    container number (4 letters + 7 digits) is a TOTAL row.
  - DO NOT create a container entry for total/summary rows.
  - ONLY create container entries for rows/lines that have a valid container number.
  - Put total weight/volume in the top-level total_gross_weight and total_measurement.

SCAN ALL PAGES:
  - Container numbers often appear on PAGE 2 or later pages, not on page 1.
  - Page 1 may show description, qty, weight WITHOUT the container number.
  - YOU MUST READ EVERY PAGE before concluding container_no is null.
  - Look in: "MARKS AND NUMBERS", "DESCRIPTION OF GOODS", "PARTICULARS".
  - If you find a container number on ANY page, use it.
  - NEVER return container_no as null if a valid 4-letter+7-digit pattern exists anywhere.
 
CRITICAL — MBL/BL REFERENCES ARE NOT CONTAINERS:
  The description/goods section often contains references like:
    "MBL : GESG00942500"
    "MBL: MAEU123456789"
    "MASTER BL: OOLU2168544270"
    "B/L NO: COSU6789012345"
    "CONNECTING VESSEL : ONE HUMBER 103W"
 
  These are REFERENCE NUMBERS, NOT container numbers!
 
  HOW TO TELL THEM APART:
    Container number: EXACTLY 4 letters + EXACTLY 7 digits = 11 chars total
    MBL/BL reference: 4 letters + 8 or more digits (12+ chars total), OR
                      5+ letters + digits (e.g. FSNBS2604286), OR
                      preceded by "MBL:", "B/L:", "BOOKING:", "MASTER BL:"
 
  NEVER extract a value preceded by "MBL", "MBL:", "B/L", "BOOKING" as container_no.
  NEVER trim/truncate digits from a longer number to force-fit the 4+7 pattern.
 
  WHERE TO FIND REAL CONTAINERS:
    Look in the CNTR.NOS / MARKS & NUMBERS column FIRST — that is where
    container numbers live. The Description area has references, not containers.
    Example: "TCKU3681547/PHAF85955" in CNTR.NOS column
      → container_no = TCKU3681547, seal_no = PHAF85955
    vs "MBL : GESG00942500" in Description area
      → This is a REFERENCE. GESG + 8 digits = NOT a container.

=====================================================================
STEP 6 — DESCRIPTION / GOODS CLEANUP (CRITICAL — READ CAREFULLY)
=====================================================================

YOUR GOAL: Extract ONLY the core product/commodity name(s). Nothing else.
Think: "What is being shipped?" The answer is ONE short phrase per product.
Examples of GOOD output: "candy", "tuna chunks in brine msc", "plastic toys",
"cashew kernels grade ww240", "bamboo flooring", "furniture".

STRIP ALL OF THESE — they are NOT product names:
  - Shipping boilerplate: "SHIPPER'S LOAD & COUNT", "SAID TO CONTAIN", "S.T.C",
    "SHIPPER'S WEIGHT", "LOADED ON BOARD", "CLEAN ON BOARD", "SEAL"
  - Movement types: "CY-CY", "CY/CY", "FCL/FCL", "CFS/CFS", "DOOR/DOOR", "IN ONE FCL"
  - Container specs: "1X20'GP", "2X40'HQ", "S/40", "IN 20' CONTAINER", "2X20' GP CONTAINER SAID TO CONTAIN"
  - Quantity prefixes: "10PCS", "500 CTNS", "2020 CARTONS", "3000 CASES" (put these in package_qty/type instead)
  - Reference/order numbers: "MBL#...", "S/C:...", "NAC NO:...", "PO#...", "PO ...", "REF NO:...",
    "CONTRACT NO:...", "LC NO:...", "ORDER ...", "PURCHASE ORDER NUMBER:..."
  - Contact info: "TEL:...", "EMAIL:...", "FAX:..."
  - HS codes: "HS CODE: 4820.10", "H.S. CODE 8471", "HS:950300"
  - Freight terms: "FREIGHT PREPAID", "FREIGHT COLLECT", "*FREIGHT COLLECT*"
  - Boilerplate: "AS PER ATTACHED LIST", "SEE ATTACHED", "DETAILS AS ABOVE"
  - Container/seal numbers and BL references in description area
  - Weight/volume text: "19170.000KGS", "29.300CBM" (put in weight/measurement)
  - Product codes & barcodes: "PRODUCT CODE: 403405", "EAN:...", "UPC:...",
    barcode-like digit sequences (e.g. "0 50 00232 95281 3")
  - Best before / expiry dates: "BEST BEFORE: 30.11.2028", "EXPIRY:...", "USE BY:...", "BBE:..."
  - Country of origin lines: "PRODUCT OF THE PHILIPPINES", "COUNTRY OF ORIGIN:...",
    "EEC-APPROVAL NO.:...", "PHILIPPINES NO. 724"
  - Company names & addresses in description area: "PRINCES FOODS B.V.",
    "P.O. BOX 19157", "3001 BD, ROTTERDAM", "THE NETHERLANDS"
  - Handling instructions: "HANDLE WITH CARE", "KEEP DRY", "FRAGILE", "THIS SIDE UP",
    "STACK LIMIT", "DO NOT DROP"
  - Packing details: "PACKING:", "PACKING IN...", "PACKED IN...", "VACUUM SEALED...",
    "1 BAG/CARTON", "PER CARTON", "PER PAPER IBC", "IN NEW STRONG CARDBOARD CARTONS",
    "GAS INFUSED BAG", "700 CARTONS"
  - Quantity/size suffixes on product names: "500MLX24 BOTTLES", "2.27KGX6 TINS",
    "510GX12 BOTTLES", "4 X 3030 G", "4/3030G/3000G" — strip these from the product name
  - Brand names (unless they ARE the product): "PEARL RIVER BRIDGE BRAND"
  - Certification codes: "MSC CERTIFIED", "MSC-C-54264", "ASC CERTIFIED"
  - Shipment disclaimers: "THIS SHIPMENT DOES NOT CONTAIN...", "VENT: CLOSE",
    "TEMP: 15'C", "NO PRE-COOLING", "MULTILINGUAL"
  - Parenthesized sub-details: "(TRUCK WITH TRAILER AND SLIDING FUNCTION)" — strip these
  - Generic text: "WITH SAMPLE CO-LOAD UNDER...", "CONNECTING VESSEL:..."
  - Number-only lines or lines that are just codes: "0905-102", "7756486/7756487"

WHAT TO KEEP — ONLY the core commodity/product name:
  - CANDY
  - TUNA CHUNKS IN BRINE MSC
  - CANNED SKIPJACK TUNA SOLID IN OLIVE OIL
  - CASHEW KERNELS GRADE WW240
  - PLASTIC TOYS
  - BAMBOO FLOORING
  - FURNITURE
  - FROZEN PANGASIUS FILLET
  - SUPERIOR LIGHT SOY SAUCE
  - ORGANIC RBD COCONUT OIL

CONCRETE EXAMPLES (study these carefully):

  Document text: "SHIPPER'S LOAD & COUNT & SEAL S.T.C CANDY HS CODE: 170490"
  → description: "candy"

  Document text: "TUNA PP BRINE MSC 4/3030G/3000G MSC CERTIFIED - MSC-C-54264
    CONTRACT NO : 1075454 PURCHASE ORDER NUMBER: 7756486 / 7756487
    COUNTRY OF ORIGIN : PHILIPPINES EEC-APPROVAL NO. : 724
    WITH SAMPLE CO-LOAD UNDER MRKU7354798 2 CASE CRS 26-024
    CANNED SKIPJACK TUNA SOLID IN OLIVE OIL 2 CASE CRS 26-025
    CANNED SKIPJACK TUNA SOLID IN SUNFLOWER OIL"
  → description: "tuna pp brine msc\ncanned skipjack tuna solid in olive oil\ncanned skipjack tuna solid in sunflower oil"

  Document text: "TUNA CHUNKS IN BRINE MSC PRODUCT CODE: 403405 MULTILINGUAL
    4 X 3030 G 0 50 00232 95281 3 BEST BEFORE: 30.11.2028
    PRODUCT OF THE PHILIPPINES PHILIPPINES NO. 724
    PRINCES FOODS B.V. P.O. BOX 19157 3001 BD, ROTTERDAM THE NETHERLANDS
    HANDLE WITH CARE 0905-102 PO 7756486/7756487"
  → description: "tuna chunks in brine msc"

  Document text: "CASHEW KERNELS GRADE WW240 PACKING IN 1X50 LBS NET VACUUMED
    PLASTIC BAG, 1 BAG/CARTON, 700 CARTONS IN ONE FCL"
  → description: "cashew kernels grade ww240"

  Document text: "PEARL RIVER BRIDGE BRAND SUPERIOR LIGHT SOY SAUCE 500MLX24 BOTTLES
    PREMIUM OYSTER FLAVOURED SAUCE 2.27KGX6 TINS
    OYSTER FLAVOURED SAUCE 510GX12 BOTTLES"
  → description: "superior light soy sauce\npremium oyster flavoured sauce\noyster flavoured sauce"

  Document text: "SHIPPER'S LOAD & COUNT & SEAL S.T.C PLASTIC TOYS/RC CAR
    HS CODE:950300 LC NO:00001LCH2602506 ORDER NL527692 M23000110"
  → description: "plastic toys/rc car"

FOR "description" FIELD: The main product name(s) for the entire shipment.
FOR EACH container's "goods_description": The product name for that specific container.
If all containers carry the same goods, each container's goods_description = same value.

SEPARATOR: Use "\n" (newline) between multiple DIFFERENT product names.
  Example: "notebook\nexercise book" not "notebook&exercise book"

=====================================================================
STEP 7 — REMAINING RULES
=====================================================================

1. ALL text MUST be UPPERCASE, EXCEPT for "description" and "goods_description" which MUST be in lowercase.
2. FREIGHT: Extract ONLY from the Freight box (PREPAID or COLLECT). Return null if unclear.
3. NOTIFY: If "Same as Consignee", copy full consignee details.
4. ATTACH LIST: If present, extract goods/weights/CBM from its rows.
5. CARRIER: From logo, header, or SIGNED BY section.
6. TEMPERATURE (REEFER CONTAINERS ONLY):
   - If a container is a reefer type (40RH, 40RF, 20RF etc.), look for a temperature value
     printed near that container number.
   - Common formats: "Temperature: -18.0 C", "TEMP: -18°C", "-18.0C", "-18 C"
   - Extract the temperature as printed (e.g., "-18.0 C" or "-18°C").
   - If no temperature is stated for that container, set temperature to null.
   - For non-reefer containers, always set temperature to null.
7. WEIGHT UNITS — ALWAYS USE KGS:
   - Some documents print weight in BOTH LBS and KGS, for example:
       "56,898.00 LBS.\nOR\n25,809.00 KGS."
       "56,898.00 LBS / 25,809.00 KGS"
   - ALWAYS use the KGS value. NEVER return the LBS value in gross_weight fields.
   - If ONLY LBS is given and NO KGS equivalent is printed, convert using:
       KGS = LBS × 0.453592   (round to 3 decimal places)
   - Return weight as: "25809.000 KGS" (number + space + KGS, no commas)

=====================================================================
OUTPUT FORMAT — Return valid JSON. No markdown. No backticks.
=====================================================================

CRITICAL: ALWAYS return the EXACT JSON structure below.
If the document is a Non-BL (from Step 1), set "skip": true and fill "document_title". You may set other fields to null.
If the document is a BL, set "skip": false and extract all fields.
CRITICAL RULES FOR CONTAINERS:
  1. EVERY container object MUST include ALL 8 fields listed below.
     If a value is not found in the document, set it to null — do NOT omit the field.
  2. SINGLE-CONTAINER BLs: When there is only ONE container, the package qty,
     package type, gross weight, and measurement are usually shown in the HEADER
     row (e.g. "No. of Pkgs" / "Gross Weight" / "Measurement" columns at the top).
     You MUST copy those values into the container's fields.
     Example: If header shows "3,288 CTNS" and "9,690.000KGS" and "67.006CBM"
     and there is one container XXXX1111111, then that container gets:
       package_qty=3288, package_type=CTNS, gross_weight=9690.000 KGS,
       measurement=67.006 CBM
   3. Container type format — normalize to ISO codes (remove apostrophes, spaces, hyphens):
      GENERAL PURPOSE:  "20' GP", "20 GP", "20G0" → "20GP"
                        "40' GP", "40 GP", "40G0" → "40GP"
      HIGH CUBE:        "40'HC", "40 HC", "40HQ", "40H0" → "40HC"
      REEFER (CRITICAL — read carefully):
        "20 REEF", "20 RF", "20 REEFER", "20R0" → "20RF"
        "40 REEF", "40 RF", "40 REEFER", "40R0" → "40RF"
        "40 REEF 9'6", "40 HIGH CUBE REEFER", "40 HC REEF", "40RH", "40R9" → "40RH"
        "45 REEF", "45R0", "45R1", "45RH" → "45RH"
      OPEN TOP:         "20 OT" → "20OT",  "40 OT" → "40OT"
      FLAT RACK:        "20 FR" → "20FR",  "40 FR" → "40FR"

      !! CRITICAL — REEFER DETECTION !!
      If the container type text on the document contains ANY of these words or codes:
        REEF, REEFER, RF (as type indicator), 45R0, 45R1, 40R9, R0, R1, R9
      → This container is a REEFER. You MUST preserve the reefer designation in the output.
      → NEVER output "40HC" or "40GP" when the word REEF or REEFER appears — that would LOSE critical cargo info.
      Examples:
        "40 REEF 9'6"           → "40RH"  (40-foot HIGH CUBE reefer, 9'6 = high cube height)
        "40 REEFER"             → "40RF"  (40-foot standard reefer)
        "40 HIGH CUBE REEFER"   → "40RH"
        "45R0" or "45 REEFER"   → "45RH"
        "20 REEFER"             → "20RF"
  4. Container numbers and seal numbers often appear separated by slashes in a long string:
     "XXXX1111111/ML-ID1040329/40HC/1000BAGS/25750.000KGS/43.000CBM"
     In this example, the FIRST matching pattern (4 letters+7 digits) is container_no=XXXX1111111, and seal_no=ML-ID1040329.
  5. DISJOINTED CONTAINER DETAILS:
     If quantities, weights, or measurements are listed far below the container numbers at the bottom of the page (e.g. all container numbers listed, then a gap, then quantities), you MUST associate them with the container numbers based on their order of appearance. Do not output null for these details if they exist on the page!

Output THIS EXACT JSON format (always use this structure):
{
  "skip": "true if the document is a Non-BL (from Step 1), else false (boolean)",
  "document_title": "EXACT DOCUMENT TYPE from Step 1 if skip is true, else null",
  "document_type": "MASTER BILL OF LADING, HOUSE BILL OF LADING, or SHIPPING ADVICE (if skip is false)",
  "has_prominent_carrier_logo": "true if prominent ocean carrier logo exists, else false (boolean)",
  "bl_type": "ORIGINAL or SEA WAYBILL (resolved value only, not raw text)",
  "reference_number": "B/L OR WAYBILL NUMBER (CRITICAL: If a carrier SCAC prefix like 'MAEU' is printed separately near the digits, COMBINE them. If there are multiple reference numbers, MUST separate them with a forward slash '/' e.g. MAEU123/MAEU456, NEVER use '+' or '&')",
  "shipper": "FULL SHIPPER NAME AND ADDRESS",
  "consignee": "FULL CONSIGNEE NAME AND ADDRESS",
  "notify": "FULL NOTIFY PARTY NAME AND ADDRESS (if data is same as consignee then place the consinee address here. If Notify party address contains 'Jordex', leave this field empty / null)",
  "carrier_name": "CARRIER NAME (only need to take Name  example : \nHAPAG-LLOYD AKTIENGESELLSCHAFT, HAMBURG Then Value only HAPAG-LLOYD only)",
  "carrier_code": "JORDEX DROPDOWN CODE e.g. OOLU for OOCL, HAPAG LLOYD for Hapag-Lloyd, MSCU for MSC, ZIMU for ZIM, MAEU for Maersk. If SCAC code is present, use it.",
  "vessel": "VESSEL NAME",
  "voyage": "VOYAGE NUMBER",
  "place_of_receipt": "PLACE NAME OR null (related to pre-carriage before port of loading)",
  "port_of_loading": "PORT NAME",
  "port_of_discharge": "PORT NAME",
  "place_of_delivery": "PLACE NAME OR null",
  "marks_and_numbers": "MARKS DETAILS OR N/M",
  "number_and_type_of_packages": "e.g. 2020 CARTONS",
  "description": "clean commodity names in lowercase only",
  "shipped_on_board_date": "YYYY-MM-DD",
  "containers": [
    {
      "container_no": "4 LETTERS + 7 DIGITS (e.g. XXXX1111111) — REQUIRED",
      "container_type": "e.g. 40HC or 40RH — or null if not found",
      "seal_no": "SEAL NUMBER — or null if not found",
      "package_qty": "NUMBER ONLY (e.g. 2020) — or null if not found",
      "package_type": "e.g. CARTONS (CRITICAL: If the document says 'TOTES', rename it to 'PACKAGE') — or null if not found",
      "gross_weight": "e.g. 13736.000 KGS — or null if not found",
      "measurement": "e.g. 67.590 CBM — or null if not found",
      "goods_description": "clean commodity names in lowercase — or null if not found",
      "temperature": "e.g. -18.0 C — ONLY for reefer containers, null otherwise"
    }
  ],
  "total_gross_weight": "TOTAL WEIGHT",
  "total_measurement": "TOTAL VOLUME",
  "freight_charges": "PREPAID OR COLLECT OR null",
  "issue_place_and_date": "PLACE AND DATE"
}"""


CONTAINER_RETRY_PROMPT = """You are scanning a shipping document PDF for container numbers that were missed in the first extraction pass.

CONTAINER NUMBER PATTERN (ISO 6346):
  Exactly 4 UPPERCASE LETTERS followed by exactly 7 DIGITS = 11 characters total.
  Regex: [A-Z]{{4}}[0-9]{{7}}
  VALID examples (DO NOT output these — they are patterns only):
  ABCD1234567, WXYZ9876543, TEST0000001
  CRITICAL: NEVER return these example values. Extract ONLY from the actual PDF.
  INVALID: 271036842 (pure digits = booking ref), FSNBS2604286 (5 letters = BL ref)

SCANNING INSTRUCTIONS — READ THE ENTIRE PDF, EVERY PAGE, EVERY LINE:

⚠️ WATERMARK WARNING — READ THIS FIRST:
   Many BL documents have large stamps or watermarks such as:
   "COPY NON-NEGOTIABLE", "ORIGINAL", "COPY", "SURRENDERED", "TELEX RELEASE"
   These are PRINT STATUS markings — they are NOT document titles and do NOT affect
   your classification. IGNORE these watermarks completely. Focus on the structured
   data fields (container numbers, seal numbers, weights).

1. BOTTOM OF PAGE: Container lines are often at the VERY BOTTOM of the cargo section,
   below whitespace, after the goods description. Do NOT stop reading at "CEMENT POT"
   or "PLUSH TOYS" — keep scanning downward for the container line.
   EVEN IF a watermark like "COPY NON-NEGOTIABLE" appears at the bottom — the container
   line is ABOVE it. Look for the 4-letter+7-digit pattern in the MARKS & NOS column.
 
   ⚠️ MBL/REFERENCE NUMBER WARNING:
   The description area often contains lines like:
     "MBL : GESG00942500"    ← 4 letters + 8 digits = REFERENCE, not container
     "MBL: MAEU123456789"    ← labeled MBL = REFERENCE, not container
     "MASTER BL: OOLU2168544270" ← B/L reference
   These are REFERENCE NUMBERS (B/L numbers), NOT container numbers!
 
   Container = EXACTLY 4 letters + EXACTLY 7 digits (11 chars total).
   Reference = 4 letters + 8+ digits (12+ chars), OR labeled "MBL"/"BL".
   NEVER extract a value labeled "MBL:", "B/L:", "BOOKING:" as a container.
   NEVER trim digits from a longer number to force-fit the 4+7 pattern.
   ALWAYS check CNTR.NOS / MARKS & NUMBERS column FIRST for real containers.

2. COMPACT SLASH FORMAT (very common, often missed):
   TWO sub-formats exist. You MUST handle BOTH:

   FORMAT A — SPACE between ")" and container:
   "(271036842) MRSU9687548/40'HQ/CN7886301/22PKGS/5270.500KGS/36.800CBM/CY-CY"

   FORMAT B — NO SPACE between ")" and container (CRITICAL — frequently missed!):
   "(271120130)CAAU5763410/40'HQ/CN1709954/41PALLETS/23127.280KGS/55.600CBM/CY-CY"
   There is ZERO whitespace between the closing ")" and the container letters.
   The AI often misreads this as one long string — it is NOT. Split it:
     - (271120130) = BOOKING REFERENCE — ignore entirely
     - CAAU5763410 = CONTAINER NUMBER (4 letters + 7 digits, starts immediately after ")")
     - After first "/": 40'HQ → container_type=40HC
     - CN1709954 → seal_no
     - 41PALLETS → package_qty=41, package_type=PALLETS
     - 23127.280KGS → gross_weight=23127.280 KGS
     - 55.600CBM → measurement=55.600 CBM
     - CY-CY → ignore (movement type)

   FORMAT C — HUNICORN SHIPPING PATTERN (EXTREMELY CRITICAL):
   "(271256659)TCLU5931370/40'HQ/CN6522972/2606CTNS/4759.400KGS/67.190CBM/"
   If the carrier is Hunicorn, the container number is glued immediately to the parenthesis.
   You MUST split it! `(271256659)` is ignored. `TCLU5931370` is the container.

   ⚠️ BOOKING REF IN PARENTHESES — ALPHANUMERIC VERSION (CRITICAL):
   "(HLCUSZX2605ATUI0) UACU4095320/20'GP/HLK6210822/2050CTNS/16195.000KGS/29.800CBM/"
   The parenthesized value (HLCUSZX2605ATUI0) looks like a BL number — IT IS NOT the container.
   It is a BOOKING/SHIPMENT REFERENCE with 8+ characters. IGNORE it entirely.
   UACU4095320 is the CONTAINER NUMBER (exactly 4 letters U-A-C-U + 7 digits 4095320).
   The same rule applies when the ref has letters: (ALPHANUMREF) = ignore, next = container.

   RULE: When you see "(ANY_TEXT_IN_PARENS) ABCD1234567/..." or "(ANY_TEXT_IN_PARENS)ABCD1234567/..."
   the parenthesized value is ALWAYS a reference. The 4-letter+7-digit pattern after ")" is the container.
   Scan for this pattern even if it appears at the BOTTOM of the cargo section after whitespace.

   SHIPPING ADVICE FORMAT:
   "CMAU3193248 / J1630172 / 20GP /  / PKG - 2487 KGS - 15792.45 CBM - 27.999"
   - Format: `Container / Seal / Type / ... / PkgType - PkgQty KGS - Weight CBM - Volume`
   - container_no=CMAU3193248, seal_no=J1630172, container_type=20GP
   - package_type=PKG, package_qty=2487
   - gross_weight=15792.45 KGS, measurement=27.999 CBM

3. SPACE-SEPARATED TABLE FORMAT:
   "TCKU7583148  40'HQ  ML-CN2255994  242 CARTONS  1558.400 KGS  33.707 CBM"
   - Columns: Container_No, Container_Type, Seal_No, Qty, Pkg_Type, Weight, Volume
   - container_no=TCKU7583148, container_type=40HC, seal_no=ML-CN2255994,
     package_qty=242, package_type=CARTONS, gross_weight=1558.400 KGS, measurement=33.707 CBM

   MULTIPLE CONTAINERS TABLE FORMAT (CRITICAL):
   When multiple containers are listed in a table with columns for packages, weight, and measurement,
   you MUST extract the corresponding package qty, weight, and measurement for EACH container.
   Example:
   "ONEU9383360/PHAH15480        3,300 BAGS       2X40 RF...      26,070.00 KGS   54.00 CBM
    TLLU1211386/PHAH15498        3,300 BAGS                       26,070.00 KGS   54.00 CBM"
   - Container 1: container_no=ONEU9383360, seal_no=PHAH15480, package_qty=3300, package_type=BAGS, gross_weight=26070.000 KGS, measurement=54.000 CBM
   - Container 2: container_no=TLLU1211386, seal_no=PHAH15498, package_qty=3300, package_type=BAGS, gross_weight=26070.000 KGS, measurement=54.000 CBM

4. ALSO CHECK THESE LOCATIONS:
   - "MARKS AND NUMBERS" / "MARKS & NOS/CONTAINER NOS" column
   - Any table with columns like Container No | Size | Seal | Qty | Weight | CBM
   - Page 2 or later pages (page 1 often has NO container number)
   - Stamps, typed annotations, footer areas
   - Inside the "PARTICULARS FURNISHED BY SHIPPER" section — scan ALL the way to the bottom

5. EXTRACTION RULES FOR EACH CONTAINER:
   - container_no: The 11-char number (4 letters + 7 digits) — REQUIRED
   - container_type: Normalize to code: 40HC (not 40'HQ), 20GP (not 20'GP)
   - seal_no: Alphanumeric string (e.g. CN7886301, ML-CN2255994, HLK2723365)
   - package_qty: Digits only (e.g. 22, 242, 700)
   - package_type: e.g. PKGS, CARTONS, BAGS, CTNS
   - gross_weight: Number + unit (e.g. "5270.500 KGS")
   - measurement: Number + unit (e.g. "36.800 CBM")
   - goods_description: Product name in lowercase (from description area above)

   If the current "containers" array is empty, CREATE new container objects.
   If containers exist with null container_no, REPLACE them.
   NEVER leave container_no as null if a valid pattern exists ANYWHERE in the PDF.

6. DISJOINTED CONTAINER DETAILS:
   If quantities, weights, or measurements are listed far below the container numbers at the bottom of the page (e.g. all container numbers listed, then a gap, then quantities), you MUST associate them with the container numbers based on their order of appearance. Do not output null for these details if they exist on the page!

Return the SAME JSON below with the containers array populated.
Do NOT change any other field. Return ONLY valid JSON. No markdown. No backticks.

Current extracted JSON:
{current_json}"""


MBL_RETRY_PROMPT = """The following JSON was extracted from this shipping document.
However, the reference_number (B/L number) appears to be incomplete or incorrect.

RULE: Every Bill of Lading has a COMPLETE reference number that includes:
  - A carrier/company prefix (letters) followed by a numeric or alphanumeric sequence.
  - The prefix is part of the number — do NOT strip it.

The reference number is currently: {current_ref}

TASK:
1. Scan the ENTIRE PDF for the B/L number, Waybill number, or reference number.
2. Look in these locations:
   - "B/L No.", "BL No.", "Bill of Lading No." labeled field
   - Document header / title area
   - Top-right corner of the first page
   - Near the carrier logo or company name
   - "BOOKING NO" or "REFERENCE" fields
3. Find the COMPLETE number including any letter prefix.
   - If the prefix is printed SEPARATELY from the digits (e.g. on the line above),
     COMBINE them into one string.
   - Example: "HLCU" printed above "SZX2604CGUJ4" → "HLCUSZX2604CGUJ4"
   - Example: "MAEU" then "123456789" → "MAEU123456789"
   - If there are multiple reference numbers, you MUST separate them with a slash ("/") (e.g. "MAEU123/MAEU456"). NEVER use "+" or "&".
4. Return the SAME JSON below but with reference_number corrected.
5. Do NOT change any other field. Return ONLY valid JSON. No markdown. No backticks.

Current extracted JSON:
{current_json}"""


# ══════════════════════════════════════════════════════════════════════
#  DOCUMENT CONVERSION
# ══════════════════════════════════════════════════════════════════════

def _docx_to_pdf(docx_path: str) -> str:
    """Convert .docx or .doc to .pdf locally and return the PDF path."""
    import platform
    import subprocess
    from pathlib import Path

    pdf_path = str(Path(docx_path).with_suffix(".pdf"))
    system = platform.system()

    if system == "Windows":
        try:
            import pythoncom
            pythoncom.CoInitialize()
            from docx2pdf import convert
            convert(docx_path, pdf_path)
            return pdf_path
        except Exception as e:
            log.warning(f"docx2pdf convert failed: {e}")

        lo_paths = [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
        soffice = next((p for p in lo_paths if os.path.isfile(p)), None)
        if not soffice:
            raise RuntimeError("Neither docx2pdf nor LibreOffice found.")
    else:
        soffice = "libreoffice"

    out_dir = str(Path(docx_path).parent)
    result = subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf", "--outdir", out_dir, docx_path],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Conversion failed: {result.stderr}")
    return pdf_path


# ══════════════════════════════════════════════════════════════════════
#  MAIN EXTRACTION FUNCTION
# ══════════════════════════════════════════════════════════════════════

NON_BL_KEYWORDS = [
    "PACKING LIST", "COMMERCIAL INVOICE", "DEBIT NOTE",
    "CREDIT NOTE", "ARRIVAL NOTICE", "CERTIFICATE OF ORIGIN",
    "BOOKING CONFIRMATION", "PRE-ALERT", "DELIVERY ORDER",
    "AGENT INVOICE",
]

# These words appear on BLs as references — only match if
# they are the SOLE title (first 5 lines), not embedded in body text
CAUTIOUS_KEYWORDS = []

def _fix_skip_override(data, pdf_path=""):
    """Catch documents Gemini wrongly classified as BLs."""
    if data.get("skip"):
        return data

    doc_title = (data.get("document_title") or "").upper()
    ref = (data.get("reference_number") or "").upper()

    for kw in NON_BL_KEYWORDS:
        if kw in doc_title or kw in ref:
            data["skip"] = True
            data["document_title"] = kw
            return data

    if pdf_path and pdf_path.lower().endswith('.pdf'):
        try:
            import PyPDF2
            with open(pdf_path, 'rb') as pf:
                reader = PyPDF2.PdfReader(pf)
                full_first_page = (reader.pages[0].extract_text() or "").upper()
                lines = full_first_page.splitlines()
                # Header = first 8 lines only (title area)
                header_text = " ".join(lines[:8])

            # Safe keywords: check full first page
            for kw in NON_BL_KEYWORDS:
                if kw in full_first_page:
                    # Extra guard: skip if BL indicators also present
                    bl_signals = ["BILL OF LADING", "B/L NO", "WAYBILL",
                                  "SHIPPED ON BOARD", "SHIPPER"]
                    bl_found = sum(1 for s in bl_signals if s in full_first_page)
                    if bl_found >= 2:
                        # Has strong BL structure — this keyword is
                        # probably a reference, not the document type
                        continue
                    data["skip"] = True
                    data["document_title"] = kw
                    return data

            # Cautious keywords: ONLY match if in header area
            # and NO BL indicators present
            for kw in CAUTIOUS_KEYWORDS:
                if kw in header_text:
                    bl_signals = ["BILL OF LADING", "B/L NO", "WAYBILL",
                                  "SWB-NO", "SHIPPED ON BOARD"]
                    if not any(s in full_first_page for s in bl_signals):
                        data["skip"] = True
                        data["document_title"] = kw
                        return data

        except Exception:
            pass

    return data



# Country-to-port mapping for common cases
COUNTRY_TO_PORT = {
    "NETHERLANDS": ["ROTTERDAM", "AMSTERDAM", "ANTWERP"],
    "GERMANY": ["HAMBURG", "BREMERHAVEN", "WILHELMSHAVEN"],
    "BELGIUM": ["ANTWERP", "ZEEBRUGGE"],
    "UNITED KINGDOM": ["FELIXSTOWE", "SOUTHAMPTON", "LONDON GATEWAY"],
    "UK": ["FELIXSTOWE", "SOUTHAMPTON", "LONDON GATEWAY"],
    "FRANCE": ["LE HAVRE", "MARSEILLE", "DUNKIRK"],
    "SPAIN": ["VALENCIA", "BARCELONA", "ALGECIRAS"],
    "ITALY": ["GENOA", "LA SPEZIA", "GIOIA TAURO"],
    "INDIA": ["NHAVA SHEVA", "MUNDRA", "CHENNAI", "ENNORE"],
    "CHINA": ["SHANGHAI", "NINGBO", "QINGDAO", "SHENZHEN"],
    "SINGAPORE": ["SINGAPORE"],
    "MALAYSIA": ["PORT KLANG", "TANJUNG PELEPAS"],
    "SRI LANKA": ["COLOMBO"],
    "TURKEY": ["ISTANBUL", "MERSIN", "IZMIR"],
    "TURKIYE": ["ISTANBUL", "MERSIN", "IZMIR"],
}


def post_process_hbl_extraction(result: dict) -> dict:
    """Fix common AI extraction errors in HBL/doc parsing."""
    if not result or not isinstance(result, dict):
        return result

    # ── 1. Reject non-BL documents ──
    doc_type = (result.get("doc_type") or "").upper()
    title = (result.get("title") or result.get("document_title") or "").upper()
    non_bl_keywords = ["PACKING LIST", "COMMERCIAL INVOICE", "CERTIFICATE OF ORIGIN",
                       "CERTIFICATE OF ANALYSIS", "WEIGHT CERTIFICATE"]
    for kw in non_bl_keywords:
        if kw in title or kw in doc_type:
            result["doc_type"] = title or doc_type
            result["is_hbl"] = False
            return result

    # ── 2. Fix Place of Delivery = country, POD = city in that country ──
    pod = (result.get("port_of_discharge") or "").strip().upper()
    delivery = (result.get("place_of_delivery") or
                result.get("final_destination") or "").strip().upper()

    # Helper for normalization (simple)
    def _norm_c(c):
        return "".join(ch for ch in c if ch.isalpha()).lower()

    if delivery and pod:
        # If delivery is just a country and POD is a city in that country
        if delivery in COUNTRY_TO_PORT:
            pod_base = pod.split(",")[0].strip()
            if any(pod_base in port for port in COUNTRY_TO_PORT[delivery]):
                result["place_of_delivery"] = pod
                result["final_destination"] = pod

        # If POD is a country and delivery is a city — swap
        if pod in COUNTRY_TO_PORT and delivery not in COUNTRY_TO_PORT:
            pass  # keep as is, delivery is more specific

        # If both are the same after normalization
        if _norm_c(pod) == _norm_c(delivery):
            result["place_of_delivery"] = pod

    # ── 3. Fix Place of Receipt vs Port of Loading swap ──
    receipt = (result.get("place_of_receipt") or "").strip().upper()
    pol = (result.get("port_of_loading") or "").strip().upper()

    if receipt and pol:
        # If receipt looks like a sea port and POL looks like an inland city
        KNOWN_PORTS = {
            "ENNORE", "CHENNAI", "NHAVA SHEVA", "MUNDRA", "KOLKATA",
            "VISAKHAPATNAM", "COCHIN", "TUTICORIN", "KANDLA", "PIPAVAV",
            "SHANGHAI", "NINGBO", "QINGDAO", "ROTTERDAM", "HAMBURG",
            "ANTWERP", "SINGAPORE", "COLOMBO", "PORT KLANG",
        }
        receipt_base = receipt.split(",")[0].strip()
        pol_base = pol.split(",")[0].strip()

        if receipt_base in KNOWN_PORTS and pol_base not in KNOWN_PORTS:
            # They're swapped — fix it
            result["place_of_receipt"] = pol
            result["port_of_loading"] = receipt

    # ── 4. If Place of Receipt == Port of Loading, clear receipt ──
    receipt = (result.get("place_of_receipt") or "").strip().upper()
    pol = (result.get("port_of_loading") or "").strip().upper()
    if receipt and pol and _norm_c(receipt) == _norm_c(pol):
        result["place_of_receipt"] = ""

    # ── 5. If Place of Receipt == POD or Place of Delivery, clear receipt ──
    pod = (result.get("port_of_discharge") or "").strip().upper()
    delivery = (result.get("place_of_delivery") or
                result.get("final_destination") or "").strip().upper()

    if receipt:
        receipt_norm = _norm_c(receipt)
        if ((pod and receipt_norm == _norm_c(pod)) or
                (delivery and receipt_norm == _norm_c(delivery))):
            result["place_of_receipt"] = ""

    return result


def extract_document(pdf_path: str) -> dict:
    """
    Send a PDF to Gemini and get structured JSON extraction.
    Returns dict with extraction results.
    If skip=True, document is non-BL and should not generate output JSON.
    """
    if not cfg.GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY not set")

    file_ext = os.path.splitext(pdf_path)[1].lower()
    if file_ext in [".docx", ".doc"]:
        pdf_path = _docx_to_pdf(pdf_path)

    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()

    pdf_base64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")

    # In extract_document(), the MIME_TYPES dict — add image types:
    MIME_TYPES = {
        ".pdf":  "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc":  "application/msword",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png":  "image/png",
    }
    file_ext = os.path.splitext(pdf_path)[1].lower()
    mime_type = MIME_TYPES.get(file_ext, "application/pdf")

    payload = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": mime_type, "data": pdf_base64}},
                {"text": EXTRACTION_PROMPT},
            ]
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": cfg.GEMINI_MAX_EXTRACTION_TOKENS,
            "responseMimeType": "application/json",
        },
    }

    headers = {"Content-Type": "application/json"}
    url = cfg.GEMINI_FAST_URL
    
    parsed = None
    import time
    for attempt in range(1, 4):
        try:
            result = _gemini_call(payload)

            try:
                text = result["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError) as e:
                raise RuntimeError(f"Unexpected Gemini response structure: {e}")

            # Clean markdown fences
            text = text.strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1] if "\n" in text else text[3:]
            if text.endswith("```"):
                text = text[:-3]
            text = text.strip()

            try:
                parsed = json.loads(text, strict=False)
            except json.JSONDecodeError as e:
                # Handle "Extra data" — Gemini sometimes returns 2 JSON objects
                if "Extra data" in str(e):
                    # Take the LAST complete JSON object (the full extraction)
                    objects = []
                    decoder = json.JSONDecoder(strict=False)
                    pos = 0
                    while pos < len(text):
                        try:
                            text_stripped = text[pos:].lstrip()
                            if not text_stripped:
                                break
                            obj, end = decoder.raw_decode(text_stripped)
                            objects.append(obj)
                            pos += len(text) - len(text_stripped) + end
                        except json.JSONDecodeError:
                            break

                    if objects:
                        # If ANY object has "skip": true, prioritize it
                        skip_obj = next((o for o in objects if isinstance(o, dict) and o.get("skip")), None)
                        if skip_obj:
                            parsed = skip_obj
                            log.info("Parsed %d JSON objects, prioritized object with 'skip': true", len(objects))
                        else:
                            # Pick the most complete object (most keys = full extraction)
                            parsed = max(objects, key=lambda o: len(o) if isinstance(o, dict) else 0)
                            log.info("Parsed %d JSON objects from response, using largest (%d keys)",
                                     len(objects), len(parsed) if isinstance(parsed, dict) else 0)
                    else:
                        raise RuntimeError(f"Failed to parse Gemini JSON: {e}\\nRaw: {text[:500]}")
                else:
                    # Other parse errors — try cleaning
                    text = re.sub(r'[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]', '', text)
                    try:
                        parsed = json.loads(text, strict=False)
                    except json.JSONDecodeError as e2:
                        raise RuntimeError(f"Failed to parse Gemini JSON: {e2}\\nRaw: {text[:500]}")
            
            # If we succeed without raising, break out of the retry loop
            break
        except Exception as e:
            log.warning("Gemini extraction attempt %d failed: %s", attempt, e)
            if attempt == 3:
                raise RuntimeError(f"Gemini extraction failed after 3 attempts: {e}")
            time.sleep(2)

    parsed = _fix_skip_override(parsed, pdf_path)

    # Post-process HBL data
    parsed = post_process_hbl_extraction(parsed)
    if not parsed.get("is_hbl", True):
        log.warning("Document is %s, not HBL — skipping", parsed.get("doc_type"))

    # Non-BL document
    
    # Non-BL document
    if parsed.get("skip"):
        doc_title = (parsed.get("document_title") or "").upper()

        # ── GUARD: Sea Waybill / Bill of Lading are BL docs ──
        # Gemini sometimes misclassifies these as non-BL skip documents.
        BL_TITLE_KEYWORDS = ["WAYBILL", "BILL OF LADING", "B/L", "BOL"]
        if any(kw in doc_title for kw in BL_TITLE_KEYWORDS):
            log.warning("Gemini misclassified BL as skip ('%s') — re-extracting as BL", doc_title)
            parsed.pop("skip", None)
            # Re-extract with same PDF, Gemini sometimes gets it right on retry
            try:
                result = _gemini_call(payload)
                text = result["candidates"][0]["content"]["parts"][0]["text"].strip()
                if text.startswith("```"):
                    text = text.split("\n", 1)[1] if "\n" in text else text[3:]
                if text.endswith("```"):
                    text = text[:-3]
                retry_parsed = json.loads(text.strip(), strict=False)
                if not retry_parsed.get("skip") and (retry_parsed.get("shipper") or retry_parsed.get("consignee")):
                    parsed = retry_parsed
                    log.info("BL re-extraction SUCCESS for '%s'", doc_title)
                else:
                    log.warning("BL re-extraction still returned skip/empty — using original")
            except Exception as e:
                log.warning("BL re-extraction failed: %s", e)
            # Fall through to post-processing below (don't return)
        else:
            # Normal non-BL: invoice override check + return
            if "COMMERCIAL" in doc_title or "INVOICE" in doc_title:
                raw_pdf_text = ""
                if pdf_path and str(pdf_path).lower().endswith('.pdf'):
                    try:
                        import PyPDF2
                        with open(pdf_path, 'rb') as pf:
                            reader = PyPDF2.PdfReader(pf)
                            raw_pdf_text = " ".join(page.extract_text() or "" for page in reader.pages).upper()
                    except Exception as e:
                        log.warning("PyPDF2 text extraction failed for invoice: %s", e)
                
                # Check for JORDEX in raw PDF text AND in LLM-extracted data
                jordex_in_parsed = any(
                    "JORDEX" in str(v).upper()
                    for v in parsed.values()
                    if isinstance(v, str)
                )
                if "JORDEX" in raw_pdf_text or jordex_in_parsed:
                    parsed["document_title"] = "AGENT INVOICE"
                    log.info("Invoice override: INVOICE → AGENT (JORDEX found in PDF text or parsed data)")
                elif parsed.get("document_title", "").strip().upper() == "INVOICE":
                    parsed["document_title"] = "COMMERCIAL INVOICE"
                    log.info("Invoice override: INVOICE → COMMERCIAL (JORDEX not found)")
            return parsed

    # Post-processing
    parsed = _fix_document_type(parsed, pdf_path)
    parsed = _fix_bl_type(parsed)
    parsed = _fix_carrier_code(parsed)
    parsed = _fix_notify_flag(parsed)
    parsed = _fix_container_numbers(parsed, pdf_path)
    
    retry_count = 0
    while _has_missing_containers(parsed) and retry_count < 3:
        parsed = _retry_container_extraction(pdf_path, parsed)
        retry_count += 1

    # Completeness check: if critical fields all empty, full re-extract with smart model
    critical_empty = (
        not (parsed.get("shipper") or "").strip()
        and not (parsed.get("consignee") or "").strip()
        and not (parsed.get("carrier_name") or "").strip()
    )
    if critical_empty:
        log.warning("Sparse extraction (shipper+consignee+carrier all empty) — re-extracting with smart model")
        try:
            smart_payload = dict(payload)  # reuse same payload from above
            smart_result = requests.post(cfg.GEMINI_SMART_URL,
                headers={"Content-Type": "application/json"}, json=smart_payload, timeout=120)
            if smart_result.status_code == 200:
                smart_text = smart_result.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if smart_text.startswith("```"):
                    smart_text = smart_text.split("\n", 1)[1] if "\n" in smart_text else smart_text[3:]
                if smart_text.endswith("```"):
                    smart_text = smart_text[:-3]
                smart_parsed = json.loads(smart_text.strip(), strict=False)
                if not smart_parsed.get("skip") and (smart_parsed.get("shipper") or "").strip():
                    log.info("Smart model re-extraction SUCCESS — using smart result")
                    parsed = smart_parsed
                    parsed = _fix_document_type(parsed, pdf_path)
                    parsed = _fix_bl_type(parsed)
                    parsed = _fix_carrier_code(parsed)
                    parsed = _fix_notify_flag(parsed)
                    parsed = _fix_container_numbers(parsed, pdf_path)
        except Exception as e:
            log.warning("Smart model re-extraction failed: %s", e)
        if _has_missing_containers(parsed):
            parsed = _retry_container_extraction(pdf_path, parsed)
            
        mbl_retry_count = 0
        while _has_bad_reference_number(parsed) and mbl_retry_count < 3:
            parsed = _retry_mbl_extraction(pdf_path, parsed)
            mbl_retry_count += 1
            
    return parsed

# ══════════════════════════════════════════════════════════════════════
#  POST-PROCESSING FUNCTIONS
# ══════════════════════════════════════════════════════════════════════

# ── BL reference prefix → carrier name + code mapping ──
REF_PREFIX_TO_CARRIER = {
    "MAEU": ("MAERSK",      "MAEU"),
    "MEDU": ("MSC",         "MSCU"),
    "MSCU": ("MSC",         "MSCU"),
    "OOLU": ("OOCL",        "OOLU"),
    "HLCU": ("HAPAG-LLOYD", "HAPAG LLOYD"),
    "COSU": ("COSCO",       "COEU"),
    "ONEY": ("ONE",         "ONEY"),
    "EGLV": ("EVERGREEN",   "EGLV"),
    "YMLU": ("YANG MING",   "YMJA"),
    "YMJA": ("YANG MING",   "YMJA"),
    "ZIMU": ("ZIM",         "ZIMU"),
    "SUDU": ("HAMBURG SUD", "SUDU"),
    "HDMU": ("HMM",         "HDMU"),
}

def _fix_carrier_code(data):
    name = (data.get("carrier_name") or "").upper().strip()
    code = None

    # 1. Map by extracted carrier_name (name-to-code dictionary)
    import re
    if name:
        for key, val in CARRIER_NAME_TO_CODE.items():
            key_upper = key.upper()
            if re.search(r'\b' + re.escape(key_upper) + r'\b', name) or re.search(r'\b' + re.escape(name) + r'\b', key_upper):
                code = val
                break

    # 2. Fallback (or OVERRIDE for MBL): infer carrier from reference_number prefix.
    #
    # IMPORTANT: On a MASTER BL, the Shipper box is often the NVOCC/forwarder
    # (e.g. HUNICORN SHIPPING CO.,LTD), NOT the actual ocean carrier.
    # When the BL reference number prefix clearly identifies the ocean carrier
    # (e.g. HLCUSZX2605ATUIO → HLC → HAPAG-LLOYD), we ALWAYS override
    # carrier_name and carrier_code — even if carrier_name was non-empty.
    # This ensures the NVOCC name never pollutes the carrier field on MBLs.
    ref = (data.get("reference_number") or "").upper().strip()
    doc_type = (data.get("document_type") or "").upper()
    is_mbl = "MASTER" in doc_type

    for prefix, (carrier_name_resolved, carrier_code_resolved) in REF_PREFIX_TO_CARRIER.items():
        if ref.startswith(prefix):
            if not code or is_mbl:
                # On MBL: ALWAYS override (NVOCC in Shipper ≠ ocean carrier)
                # On HBL: only override if no name-lookup succeeded
                code = carrier_code_resolved
                name = carrier_name_resolved
                log.info(
                    "Carrier resolved from ref prefix '%s': name='%s' code='%s' (MBL=%s)",
                    prefix, name, code, is_mbl,
                )
            break

    if not code or is_mbl:
        if ref.startswith("N") and ref[1:].isdigit() and len(ref) >= 8:
            code = "YMJA"
            name = "YANG MING"
            log.info("Carrier resolved from Yang Ming 'N' prefix: name='YANG MING' code='YMJA'")

    data["carrier_name"] = name
    data["carrier_code"] = code or name

    # 3. MBL Reference Number SCAC Prepending
    doc_type = (data.get("document_type") or "").upper()
    is_mbl = "MASTER" in doc_type
    ref = (data.get("reference_number") or "").upper().strip()
    
    if is_mbl and ref and code:
        import re
        # If the reference number starts with a digit, it lacks a carrier prefix.
        if re.match(r'^\d', ref) or (ref.startswith("N") and code == "YMJA"):
            scac_prefix = None
            if re.match(r'^[A-Z]{4}$', code):
                scac_prefix = code
            elif code == "HAPAG LLOYD":
                scac_prefix = "HLCU"
            elif code == "YMJA":
                scac_prefix = "YMLU"
            
            if scac_prefix:
                data["reference_number"] = scac_prefix + ref
                log.info("Prepended SCAC prefix to MBL reference: %s -> %s", ref, data["reference_number"])

    return data


def _fix_document_type(data, pdf_path=""):
    consignee = (data.get("consignee") or "").upper().strip()
    ref_num = (data.get("reference_number") or "").upper().strip()

    # Add this at the top of _fix_document_type temporarily:
    log.info("_fix_document_type: consignee='%s', ref='%s', carrier_name='%s'",
            (data.get("consignee") or "")[:30],
            (data.get("reference_number") or "")[:25],
            (data.get("carrier_name") or "")[:30])

    if data.get("document_type") in ("SHIPPING ADVICE", "BOOKING CONFIRMATION"):
        log.info("Keeping document_type as %s", data.get("document_type"))
        return data

    # Case 1: Jordex in consignee → standard MBL
    if "JORDEX" in consignee:
        data["document_type"] = "MASTER BILL OF LADING"
        return data

    # Case 1.5: Prominent carrier logo detected → direct MBL
    if data.get("has_prominent_carrier_logo") is True:
        data["document_type"] = "MASTER BILL OF LADING"
        data["is_direct"] = True
        log.info("Direct MBL detected via prominent carrier logo: ref='%s', consignee='%s'",
                 ref_num[:20], consignee[:30])
        return data

    # Case 2: Reference number has known ocean carrier SCAC prefix → direct MBL
    # NOTE: Do NOT use carrier_name here — Gemini often extracts the underlying
    # ocean carrier from HBL description sections (e.g. "CONNECTING VESSEL: MUNKEBO MAERSK")
    # which makes NVOCCs like SHANGHAI FS look like Hapag-Lloyd.
    # The BL reference prefix is deterministic and printed on the document.
    MBL_PREFIXES = list(REF_PREFIX_TO_CARRIER.keys())
    is_mbl_prefix = any(ref_num.startswith(p) for p in MBL_PREFIXES)

    if is_mbl_prefix:
        data["document_type"] = "MASTER BILL OF LADING"
        data["is_direct"] = True
        log.info("Direct MBL detected: ref='%s', consignee='%s'",
                 ref_num[:20], consignee[:30])
        return data

    # Case 3: No MBL signal → HBL
    if consignee:
        data["document_type"] = "HOUSE BILL OF LADING"

    return data

# def _fix_document_type(data, pdf_path=""):
#     consignee = (data.get("consignee") or "").upper().strip()

#     if "JORDEX" in consignee:
#         data["document_type"] = "MASTER BILL OF LADING"
#     elif consignee:
#         data["document_type"] = "HOUSE BILL OF LADING"

#     return data

def _fix_bl_type(data):
    bl_type = (data.get("bl_type") or "").upper().strip()
    if data.get("document_type", "").upper() == "HOUSE BILL OF LADING":
        data["bl_type"] = "ORIGINAL"
    elif "WAYBILL" in bl_type or "NON NEGOTIABLE" in bl_type:
        data["bl_type"] = "SEA WAYBILL"
    elif "ORIGINAL" in bl_type or not bl_type:
        data["bl_type"] = "ORIGINAL"
    else:
        raw = bl_type
        if any(z in raw for z in ("0", "ZERO", "NIL", "ONE", "1")):
            data["bl_type"] = "SEA WAYBILL"
        else:
            data["bl_type"] = "ORIGINAL"
    return data


def _fix_container_numbers(data, pdf_path=""):
    if "containers" not in data:
        data["containers"] = []
    if isinstance(data["containers"], (int, float)):
        data["containers"] = [{"container_no": "NONE"}] * int(data["containers"])
    if not isinstance(data["containers"], list):
        data["containers"] = []

    clean_list = []
    for container in data["containers"]:
        if not isinstance(container, dict):
            container = {"container_no": str(container)}
        raw_no = str(container.get("container_no", container.get("Container_No", ""))).upper().strip()
        if raw_no in ["NONE", "NULL", "N/A", ""]:
            continue
        # Sanitize container number (remove spaces, hyphens) to handle AI formatting issues
        clean_no = re.sub(r'[\s\-]', '', raw_no)
        match = CONTAINER_PATTERN.search(clean_no)
        if match:
            container["container_no"] = match.group(0)
            clean_list.append(container)

    # ── AGGRESSIVE SCAVENGE: search ALL text fields if no containers found ──
    if not clean_list:
        def _collect_strings(obj):
            parts = []
            if isinstance(obj, str):
                parts.append(obj.upper())
            elif isinstance(obj, dict):
                for v in obj.values():
                    parts.extend(_collect_strings(v))
            elif isinstance(obj, list):
                for v in obj:
                    parts.extend(_collect_strings(v))
            return parts
 
        raw_pdf_text = ""
        if pdf_path and pdf_path.lower().endswith('.pdf'):
            try:
                import PyPDF2
                with open(pdf_path, 'rb') as pf:
                    reader = PyPDF2.PdfReader(pf)
                    raw_pdf_text = " ".join(page.extract_text() or "" for page in reader.pages)
            except Exception as e:
                log.warning("PyPDF2 scavenge failed: %s", e)
 
        combined_text = " ".join(_collect_strings(data)) + " " + raw_pdf_text
        found_raw = list(dict.fromkeys(CONTAINER_PATTERN.findall(combined_text)))
 
        # ── NEW: Filter out MBL/BL references that passed regex ──
        # Numbers near "MBL:", "B/L:", "MASTER BL:", "REF:" labels are references
        MBL_LABEL_RE = re.compile(
            r'(?:MBL|MASTER\s*B/?L|B/L|BL\s*NO|BOOKING|REF\.?|REFERENCE)\s*[:\s]\s*\S*?([A-Z]{4}\d{7,})',
            re.IGNORECASE
        )
        mbl_false_positives = set()
        for m in MBL_LABEL_RE.finditer(combined_text):
            full_ref = m.group(1)
            # If the reference has MORE than 7 digits after the 4 letters,
            # the regex would have matched first 11 chars — that's a false positive
            submatch = CONTAINER_PATTERN.search(full_ref)
            if submatch:
                mbl_false_positives.add(submatch.group(0))
                log.info("Scavenge: filtered MBL reference '%s' (from '%s')",
                         submatch.group(0), full_ref)
 
        found = [c for c in found_raw if c not in mbl_false_positives]
 
        if found:
            log.info("Scavenge found %d container(s) in parsed data: %s", len(found), found)
            for cno in found:
                container_entry = _parse_slash_line(combined_text, cno)
                clean_list.append(container_entry)
        else:
            log.warning("Scavenge: no container in any field — retry will re-read PDF")
    data["containers"] = clean_list
    data = _normalize_container_fields(data)
    return data


def _parse_slash_line(text: str, container_no: str) -> dict:
    """Parse container details from slash-separated format.

    Handles multiple formats:
      (BKGREF)UACU4095320/20'GP/HLK6210822/2050CTNS/16195.000KGS/29.800CBM/
      UACU4095320/20GP/HLK4005963/2700CTNS/19170.000KGS/29.300CBM
      MEDU4710277 / 40'HC          ← space-slash-space (FIXED)
      SEAL:                        ← seal on next line (FIXED)
    """
    entry = {
        "container_no": container_no,
        "container_type": None,
        "seal_no": None,
        "package_qty": None,
        "package_type": None,
        "gross_weight": None,
        "measurement": None,
        "goods_description": None,
    }

    # Find the container in text and extract everything after it until newline or end.
    # Allow optional whitespace around the slash (handles "CONTAINER / 40HC" format).
    pattern = re.escape(container_no) + r'\s*[/\\]\s*([^\n]{2,120})'
    match = re.search(pattern, text)
    if not match:
        return entry

    remainder = match.group(1)
    parts = [p.strip() for p in remainder.split("/") if p.strip()]

    # Also scan lines immediately after the container line for "SEAL: VALUE" pattern
    # (common in HBL formats that put seal on a separate line)
    match_end = match.end()
    after_line = text[match_end:match_end + 80]  # look at next ~80 chars
    seal_line_match = re.search(r'SEAL\s*:\s*([A-Z0-9][A-Z0-9\-]{3,20})', after_line)
    if seal_line_match:
        entry["seal_no"] = seal_line_match.group(1).strip()

    for part in parts:
        part_upper = part.upper().replace("'", "").replace("\u2019", "").strip()

        # Container type: 20GP, 40HC, 40HQ, etc.
        if re.match(r'^(20|40|45)\s?(GP|HC|HQ|RF|OT|FR|G[01P]|H[0CQ])', part_upper):
            entry["container_type"] = re.sub(r'[^A-Z0-9]', '', part_upper)
            continue

        # Weight: ends with KGS or KG
        wt_match = re.match(r'^([\d,. ]+)\s*(KGS?|KG)$', part_upper)
        if wt_match:
            entry["gross_weight"] = part.strip()
            continue

        # Volume: ends with CBM
        vol_match = re.match(r'^([\d,. ]+)\s*CBM$', part_upper)
        if vol_match:
            entry["measurement"] = part.strip()
            continue

        # Package qty + type: e.g. 2050CTNS, 2700 CARTONS
        pkg_match = re.match(r'^(\d+)\s*([A-Z]+)$', part_upper)
        if pkg_match:
            qty_str = pkg_match.group(1)
            type_str = pkg_match.group(2)
            # Must be a package type, not a unit like KGS/CBM
            if type_str not in ('KGS', 'KG', 'CBM', 'GP', 'HC', 'HQ', 'RF'):
                entry["package_qty"] = qty_str
                entry["package_type"] = type_str
                continue

        # Seal number: alphanumeric string that's not a container/type/weight
        if not entry["seal_no"] and len(part_upper) >= 5 and not CONTAINER_PATTERN.fullmatch(part_upper):
            # Must have letters+digits mix (not pure digits = could be qty)
            has_letters = any(c.isalpha() for c in part_upper)
            has_digits = any(c.isdigit() for c in part_upper)
            if has_letters and has_digits:
                entry["seal_no"] = part.strip().upper()

    return entry

# Add after _fix_carrier_code in extract_document post-processing
def _fix_notify_flag(data):
    """Set notify_same_as_consignee flag if AI missed it."""
    if data.get("notify_same_as_consignee") is True:
        return data
    consignee = re.sub(r'[^A-Z0-9]', '', (data.get("consignee") or "").upper())[:30]
    notify = re.sub(r'[^A-Z0-9]', '', (data.get("notify") or "").upper())[:30]
    if consignee and notify and consignee == notify:
        data["notify_same_as_consignee"] = True
    elif not data.get("notify_same_as_consignee"):
        data["notify_same_as_consignee"] = False
    return data

def _fix_places(data):
    por = (data.get("place_of_receipt") or "").upper().strip()
    pod = (data.get("port_of_discharge") or "").upper().strip()
    pdl = (data.get("place_of_delivery") or "").upper().strip()
    pol = (data.get("port_of_loading") or "").upper().strip()

    # POR can't be the same as POD or PDL (that's the destination)
    if por and (por == pod or por == pdl):
        log.warning("place_of_receipt '%s' equals destination — clearing", por)
        data["place_of_receipt"] = None

    # PDL can't be the same as POL (that's the origin)
    if pdl and pdl == pol:
        log.warning("place_of_delivery '%s' equals origin — clearing", pdl)
        data["place_of_delivery"] = None

    return data


def _prefer_kgs(weight_str: str) -> str:
    """If a weight string contains both LBS and KGS (e.g. '56,898.00 LBS OR 25,809.00 KGS'),
    extract and return only the KGS value.  If only LBS is given, convert to KGS.
    If already KGS-only, return unchanged.

    Handles patterns like:
      - "56,898.00 LBS OR 25,809.00 KGS"
      - "56898.00 LBS.\nOR\n25809.00 KGS."
      - "56898 LBS / 25809 KGS"
      - "25,809.00 KGS"          (already fine)
      - "56898 LBS"              (LBS-only — convert to KGS)
      - "23300,000 KGS"          (comma used as decimal point)
    """
    if not weight_str or not isinstance(weight_str, str):
        return weight_str

    text = weight_str.upper().replace("\n", " ").replace("\r", " ")

    def parse_numeric(val: str):
        v = val.replace(" ", "")
        if '.' in v and ',' in v:
            if v.rfind(',') > v.rfind('.'):
                v = v.replace('.', '').replace(',', '.')
            else:
                v = v.replace(',', '')
        elif ',' in v:
            # Valid thousands format (e.g. 23,300 or 1,234,567)
            if re.match(r'^\\d{1,3}(,\\d{3})+$', v):
                v = v.replace(',', '')
            else:
                # Invalid thousands format means comma is decimal (e.g. 23300,000 or 150,50)
                v = v.replace(',', '.')
        try:
            return float(v)
        except ValueError:
            return None

    # Pattern: number + KGS (take this if present)
    kgs_match = re.search(r'([\\d,\\.]+)\\s*KGS?\\.?', text)
    lbs_match = re.search(r'([\\d,\\.]+)\\s*LBS?\\.?', text)

    if kgs_match:
        kgs_val = kgs_match.group(1)
        num = parse_numeric(kgs_val)
        if num is None:
            return weight_str
        # Format: preserve up to 3 decimals if non-integer, else integer
        formatted = f"{num:.3f}" if num % 1 != 0 else f"{int(num)}"
        result = f"{formatted} KGS"
        if result != weight_str.strip():
            log.info("Weight fix: %r → %r (KGS preferred over LBS / format normalized)", weight_str.strip(), result)
        return result

    if lbs_match:
        lbs_val = lbs_match.group(1)
        lbs_num = parse_numeric(lbs_val)
        if lbs_num is None:
            return weight_str
        kgs_num = round(lbs_num * 0.453592, 3)
        result = f"{kgs_num:.3f} KGS"
        log.info("Weight fix: %r → %r (LBS converted to KGS)", weight_str.strip(), result)
        return result

    return weight_str


def _normalize_container_fields(data: dict) -> dict:
    REQUIRED_FIELDS = [
        "container_no", "container_type", "seal_no", "package_qty",
        "package_type", "gross_weight", "measurement", "goods_description",
    ]

    # Field name aliases that Gemini sometimes returns
    FIELD_ALIASES = {
        "size": "container_type",
        "container_size": "container_type",
        "type": "container_type",
        "qty": "package_qty",
        "quantity": "package_qty",
        "unit": "package_type",
        "weight": "gross_weight",
        "gross_wt": "gross_weight",
        "volume": "measurement",
        "cbm": "measurement",
    }

    containers = data.get("containers", [])
    for c in containers:
        # Fix aliased field names
        for alias, canonical in FIELD_ALIASES.items():
            if alias in c and canonical not in c:
                c[canonical] = c.pop(alias)
            elif alias in c and c.get(canonical) is None:
                c[canonical] = c.pop(alias)
            elif alias in c:
                del c[alias]  # remove duplicate

        # Ensure all required fields exist
        for field in REQUIRED_FIELDS:
            if field not in c:
                c[field] = None

        # Normalize container_type
        ct = c.get("container_type")
        if ct and isinstance(ct, str):
            ct = ct.replace("'", "").replace("\u2019", "").replace(" ", "").upper()
            # HQ → HC normalization
            ct = ct.replace("HQ", "HC")
            c["container_type"] = ct

 

    # Single-container BL: copy top-level values
    if len(containers) == 1:
        c = containers[0]
        if not c.get("gross_weight") and data.get("total_gross_weight"):
            c["gross_weight"] = data["total_gross_weight"]
        if not c.get("measurement") and data.get("total_measurement"):
            c["measurement"] = data["total_measurement"]

        pkg_str = data.get("number_and_type_of_packages", "") or ""
        if pkg_str and (not c.get("package_qty") or not c.get("package_type")):
            pkg_match = re.match(r'([\d,. ]+)\s+(.+)', pkg_str.strip())
            if pkg_match:
                if not c.get("package_qty"):
                    c["package_qty"] = pkg_match.group(1).replace(",", "").replace(" ", "").strip()
                if not c.get("package_type"):
                    c["package_type"] = pkg_match.group(2).strip().upper()

        if not c.get("goods_description") and data.get("description"):
            c["goods_description"] = data["description"]

        if not c.get("seal_no") and c.get("container_no") and data.get("marks_and_numbers"):
            marks = str(data["marks_and_numbers"])
            cno = c["container_no"]
            seal_match = re.search(re.escape(cno) + r'[/\\]([A-Z0-9]+)', marks, re.IGNORECASE)
            if seal_match:
                c["seal_no"] = seal_match.group(1).upper()

    data["containers"] = containers

    # Fix weight units: always prefer KGS over LBS on all containers
    for c in data["containers"]:
        if c.get("gross_weight"):
            c["gross_weight"] = _prefer_kgs(str(c["gross_weight"]))

    # Fix top-level total weight too
    if data.get("total_gross_weight"):
        data["total_gross_weight"] = _prefer_kgs(str(data["total_gross_weight"]))

    return data

# ══════════════════════════════════════════════════════════════════════
#  GEMINI API CALL WITH RETRY
# ══════════════════════════════════════════════════════════════════════

def _gemini_call(payload: dict, max_retries: int = 3, backoff: int = 5) -> dict:
    """
    Call Gemini with automatic retry on 503/429/500.
    Tries FAST first, falls back to SMART, retries with backoff.
    Returns parsed response JSON or raises RuntimeError.
    """
    import time
    headers = {"Content-Type": "application/json"}
    urls = [cfg.GEMINI_FAST_URL, cfg.GEMINI_SMART_URL]

    for attempt in range(1, max_retries + 1):
        for url in urls:
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=120)
                if resp.status_code == 200:
                    data = resp.json()
                    try:
                        usage = data.get("usageMetadata", {})
                        log_llm_call(
                            model=url.split("/")[-1].split(":")[0],
                            call_type="extraction",
                            input_tokens=usage.get("promptTokenCount", 0),
                            output_tokens=usage.get("candidatesTokenCount", 0)
                        )
                    except Exception as e:
                        log.warning("Failed to log LLM call: %s", e)
                    return data
                if resp.status_code in (429, 503, 500):
                    import random
                    jitter = random.uniform(1, 4)
                    wait_time = backoff + jitter
                    log.warning("Gemini %d on attempt %d (%s), waiting %.1fs...",
                                resp.status_code, attempt, url.split("/")[-1].split(":")[0], wait_time)
                    time.sleep(wait_time)
                    continue  # try next URL or next attempt
                else:
                    try:
                        log_llm_call(
                            model=url.split("/")[-1].split(":")[0],
                            call_type="extraction",
                            is_error=1,
                            error_msg=f"HTTP {resp.status_code}"
                        )
                    except Exception: pass
                    raise RuntimeError(f"Gemini API error {resp.status_code}: {resp.text[:500]}")
            except requests.exceptions.Timeout:
                log.warning("Gemini timeout on attempt %d, waiting %ds...", attempt, backoff)
                time.sleep(backoff)
                continue

    raise RuntimeError(f"Gemini API failed after {max_retries} attempts (503/overload)")
    
# ══════════════════════════════════════════════════════════════════════
#  RETRY LOGIC
# ══════════════════════════════════════════════════════════════════════

def _has_missing_containers(data: dict) -> bool:
    containers = data.get("containers", [])
    if not containers:
        return True
    return any(
        not CONTAINER_PATTERN.fullmatch(str(c.get("container_no", "")).upper().strip())
        for c in containers
    )


def _retry_container_extraction(pdf_path: str, current_data: dict) -> dict:
    log.info("Retrying container extraction for %s...", os.path.basename(pdf_path))
    try:
        with open(pdf_path, "rb") as f:
            pdf_bytes = f.read()
        pdf_base64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
    except Exception as e:
        log.error("Could not read PDF for retry: %s", e)
        return current_data

    current_json_str = json.dumps(current_data, indent=2)
    retry_prompt = CONTAINER_RETRY_PROMPT.replace("{current_json}", current_json_str)

    payload = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": "application/pdf", "data": pdf_base64}},
                {"text": retry_prompt},
            ]
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": cfg.GEMINI_MAX_EXTRACTION_TOKENS,
            "responseMimeType": "application/json",
        },
    }

    headers = {"Content-Type": "application/json"}
    try:
        result = _gemini_call(payload)
        text = result["candidates"][0]["content"]["parts"][0]["text"].strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]

        retry_parsed = json.loads(text.strip())
        retry_containers = retry_parsed.get("containers", [])
        found_any = any(
            CONTAINER_PATTERN.search(str(c.get("container_no", "")).upper())
            for c in retry_containers
        )

        if found_any:
            log.info("Container retry SUCCESS — found %d container(s)", len(retry_containers))
            current_data["containers"] = retry_containers
            current_data = _fix_container_numbers(current_data, pdf_path)
            return current_data

        return current_data
    except Exception as e:
        log.warning("Container retry failed: %s", e)
        return current_data

def _has_bad_reference_number(data: dict) -> bool:
    ref = str(data.get("reference_number") or "").strip()
    if not ref or ref.upper() in ("NONE", "NULL", "N/A", ""):
        return True
    
    # Check if it's a valid Hapag/Maersk numeric booking/SO number (starts with 2)
    if ref.isdigit() and ref.startswith("2") and len(ref) >= 7:
        return False
        
    # Check if it's a valid Yang Ming booking number (starts with N)
    if ref.startswith("N") and ref[1:].isdigit() and len(ref) >= 8:
        return False
        
    # Must contain at least 2 letters + 5 digits
    letters = sum(1 for c in ref if c.isalpha())
    digits = sum(1 for c in ref if c.isdigit())
    return letters < 2 or digits < 5


def _retry_mbl_extraction(pdf_path: str, current_data: dict) -> dict:
    current_ref = (current_data.get("reference_number") or "")
    log.info("Retrying MBL extraction (ref='%s') for %s...", current_ref, os.path.basename(pdf_path))

    try:
        with open(pdf_path, "rb") as f:
            pdf_bytes = f.read()
        pdf_base64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
    except Exception as e:
        log.error("Could not read PDF for MBL retry: %s", e)
        return current_data

    current_json_str = json.dumps(current_data, indent=2)
    retry_prompt = MBL_RETRY_PROMPT.replace("{current_ref}", current_ref).replace("{current_json}", current_json_str)

    payload = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": "application/pdf", "data": pdf_base64}},
                {"text": retry_prompt},
            ]
        }],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": cfg.GEMINI_MAX_EXTRACTION_TOKENS,
            "responseMimeType": "application/json",
        },
    }

    headers = {"Content-Type": "application/json"}
    # NEW:
    try:
        result = _gemini_call(payload)
        text = result["candidates"][0]["content"]["parts"][0]["text"].strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]

        retry_parsed = json.loads(text.strip())
        new_ref = (retry_parsed.get("reference_number") or "").strip()
        is_valid_pure_digit = new_ref.isdigit() and new_ref.startswith("2") and len(new_ref) >= 7
        if new_ref and len(new_ref) >= 6 and (not new_ref.isdigit() or is_valid_pure_digit):
            log.info("MBL retry SUCCESS — ref: '%s' → '%s'", current_ref, new_ref)
            current_data["reference_number"] = new_ref
            return current_data

        return current_data
    except Exception as e:
        log.warning("MBL retry failed: %s", e)
        return current_data