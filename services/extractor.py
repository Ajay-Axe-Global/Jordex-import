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
CONTAINER_PATTERN = re.compile(r'[A-Z]{4}\d{7}')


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
    "BOOKING CONFIRMATION", "PACKING LIST", "CERTIFICATE OF ORIGIN"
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
Return ONLY this JSON and STOP IMMEDIATELY:

  {"document_title": "<EXACT DOCUMENT TYPE>", "skip": true}

MANDATORY document_title values (pick the BEST match):
  - Header contains "DEBIT NOTE" or "D/N" or "DEBIT ADVICE" → "DEBIT NOTE"
  - Header contains "CREDIT NOTE" → "CREDIT NOTE"  
  - Header contains "ARRIVAL NOTICE" or "NOTICE OF ARRIVAL" → "ARRIVAL NOTICE"
  - Header contains "PACKING LIST" → "PACKING LIST"
  - Header contains "CERTIFICATE OF ORIGIN" → "CERTIFICATE OF ORIGIN"
  - Header contains "BOOKING CONFIRMATION" → "BOOKING CONFIRMATION"
  - INVOICE CLASSIFICATION RULES:
      CRITICAL: If the document contains the word "INVOICE" or "INVOICE NO." prominently in the header/top right, it is ALWAYS an Invoice. Even if it lists House B/L numbers or shipment references in the body, DO NOT extract it as a Bill of Lading. It is an Invoice!
      Step A: Find the BILL TO / CONSIGNEE / CLIENT / ADDRESSED TO / To: / TO section of the invoice.
             This is the party being BILLED (not the shipper, not the consignee of the shipment).
      Step B: If that party contains "JORDEX" (any variation like JORDEX SHIPPING, JORDEX BV,
             JORDEX FORWARDING) → document_title = "AGENT INVOICE". CRITICAL: If Jordex is listed in the "To:" or "Bill To" section, it is STRICTLY an AGENT INVOICE.
      Step C: If that party is any OTHER company (exporter, manufacturer, etc.) →
             document_title = "COMMERCIAL INVOICE"
      Step D: If unclear or no bill-to party found → document_title = "COMMERCIAL INVOICE" (default)
      
      CRITICAL INVOICE RULE: There are ONLY two invoice types: "AGENT INVOICE" and "COMMERCIAL INVOICE".
      If the document is ANY kind of invoice (e.g., "PROFORMA INVOICE", "EXPORT INVOICE", "TAX INVOICE"),
      you MUST classify it as either "AGENT INVOICE" or "COMMERCIAL INVOICE" based on the Jordex addressee rule.
      NEVER return "INVOICE", "PROFORMA INVOICE", or any other invoice variant.
  - Header contains "DELIVERY ORDER" or "RELEASE ORDER" → "DELIVERY ORDER"
  - Header contains "INSURANCE" → "INSURANCE CERTIFICATE"
  - Header contains "MANIFEST" → "MANIFEST"
  - Anything else → Use the EXACT header text (e.g. "FREIGHT INVOICE", "STORAGE NOTICE")
  
CRITICAL: "UNKNOWN" is NEVER acceptable. Read the document header/title and use it.
If you truly cannot read any header text, use "OTHER DOCUMENT".

CRITICAL: A debit note or invoice may mention vessel names, port names, BL numbers,
and container numbers as REFERENCES. That does NOT make it a Bill of Lading.
Financial documents reference shipments. Only actual BL documents should be extracted.

ONLY if NONE of the above non-BL indicators are found, proceed to Step 2.

A document IS a BL if it has ALL of these together:
  - A dedicated Shipper box with a company name/address
  - A dedicated Consignee box with a company name/address
  - A B/L No., Sea Waybill No., or Bill of Lading No. field
  - Vessel/Voyage, Port of Loading, Port of Discharge fields
  - "Shipped on Board" date and carrier signature
  - Header/title containing "BILL OF LADING" or "WAYBILL" or "B/L"

IMPORTANT: "SEA WAYBILL" IS a type of Bill of Lading. Do NOT skip it.

=====================================================================
STEP 2 — MASTER BL vs HOUSE BL (ONLY FOR BL DOCUMENTS)
=====================================================================

There are ONLY two valid document types. No exceptions.

Read the CONSIGNEE box on the document:

  RULE A: CONSIGNEE contains "JORDEX" (any variation) →
    document_type = "MASTER BILL OF LADING"
    Example: "JORDEX SHIPPING & FORWARDING BV, AMBACHTSWEG 6, 3161 GL RHOON"

  RULE B: CONSIGNEE is any other company (NOT JORDEX) →
    document_type = "HOUSE BILL OF LADING"
    Example: "UNDIES INTERNATIONAL B.V., PROF. EYKMANWEG 21-23, 5144 ND WAALWIJK"

  RULE C: If the document has a prominent ocean carrier logo or name at the top that EXACTLY matches one of these top-tier carriers (MSC, Maersk, ONE, Evergreen, Yang Ming, Hapag-Lloyd, COSCO, HMM, ZIM, PIL, OOCL, Wan Hai, CMA), it is a "MASTER BILL OF LADING". 
    CRITICAL: House Bills of Lading (HBLs) often have prominent logos and headers for freight forwarders (e.g., "SHANGHAI FS CONTAINER LINE S.A.", "KUEHNE + NAGEL", "DB SCHENKER"). If the logo/header is NOT on the top-tier list above, it is a HOUSE BILL OF LADING.

CRITICAL TIE-BREAKER:
  - The document header (e.g. "SEA WAYBILL") does NOT determine MBL vs HBL.
  - JORDEX in Delivery Agent, Notify, or Also Notify does NOT count.
  - ONLY the CONSIGNEE box determines MBL vs HBL. If the Consignee is NOT Jordex, it is almost ALWAYS a "HOUSE BILL OF LADING". Do NOT override this with Rule C unless the carrier is definitively on the top-tier list above.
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
  - If the document header says "SEA WAYBILL" or "NON NEGOTIABLE" → bl_type = "SEA WAYBILL"
  - If no originals count is mentioned → bl_type = "ORIGINAL"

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
  - If the B/L No. field shows ONLY digits (e.g. "260335736"), scan the HEADER of the document
    for a carrier code prefix (4 letters, e.g. "HLCU", "MAEU", "OOLU").
    COMBINE prefix + digits = reference_number.
    NEVER return a purely numeric reference_number.

MULTIPLE HBLs IN ONE DOCUMENT:
  - Some PDF files contain MULTIPLE House Bills of Lading (HBLs), each on a different page/sheet.
  - You MUST compress numbers that share the same prefix to save space.
  - Example: "NLLS26065576 / NLLS26065577 / NLLS26065578" MUST become "NLLS26065576/77/78"
  - You must scan the ENTIRE document and combine all reference numbers into a single compressed string.

SELF-CHECK: The reference_number should contain BOTH letters and digits.
  If you have only digits, you are likely missing the prefix — look harder.

=====================================================================
STEP 5 — CONTAINER NUMBER (STRICT ISO 6346 PATTERN)
=====================================================================

Container number = EXACTLY 4 UPPERCASE LETTERS + 7 DIGITS (total 11 characters).
Regex pattern: ^[A-Z]{4}[0-9]{7}$

SELF-CHECK BEFORE RETURNING: Count the characters in your container_no value.
  - It MUST have EXACTLY 4 letters then EXACTLY 7 digits. No more, no less.
  - If your value has more than 4 letters or more/fewer than 7 digits, it is WRONG.

VALID:   CAIU3221795 (C-A-I-U = 4 letters, 3221795 = 7 digits)
VALID:   HLXU1215052, OOCU5376542, FANU1151538, TCLU7845231, ONEU6840355
INVALID: HLCUSZX2604CGUJ4 (7 letters + mixed — NOT a container, it is a BL reference!)
INVALID: OOLU2168544270 (10 digits — too many digits, this is a BL number)
INVALID: OOLJVU0265 (6 letters — too many letters)
INVALID: FSNBS2604286 (5 letters — this is a BL reference number, NOT a container)

COMMON MISTAKE — BL REFERENCE vs CONTAINER:
  - BL/booking references (like HLCUSZX2604CGUJ4, FSNBS2604286) often appear NEAR
    container numbers in parentheses or on the same line. They are NOT containers.
    They have 5+ letters or mixed letter/digit patterns in the digit section.
  - Container numbers are ALWAYS exactly 4 letters + 7 pure digits. No exceptions.

WHERE CONTAINERS APPEAR IN COMPLEX LINES:
  - Lines like: "(HLCUSZX2604CGUJ4) CAIU3221795/20' GP/HLK4005963/2700CTNS/19170.000KGS/29.300CBM"
    The parenthesized value (HLCUSZX2604CGUJ4) is a REFERENCE — ignore it.
    CAIU3221795 is the container (4 letters + 7 digits).
    After the first slash: 20' GP = container size/type.
    HLK4005963 = seal number.
    Remaining = package count, weight, volume for this container.
  - Extract: container_no=CAIU3221795, container_type=20GP, seal_no=HLK4005963,
    package_qty=2700, package_type=CTNS, gross_weight=19170.000 KGS, measurement=29.300 CBM

DISAMBIGUATION (SLASHES & SPACES):
  - Container / Seal pattern: "YMMU1395094 / YMAU451322"
    → container_no=YMMU1395094, seal_no=YMAU451322
  - Container / Type / Seal pattern: "FSCU8898370/40HC/OOLLDJ0699"
    → container_no=FSCU8898370, container_type=40HC, seal_no=OOLLDJ0699
  - SPACE-SEPARATED TABLES / COLUMNS: If you see container rows formatted as a table separated by spaces (e.g. "MSMU1729605 20'GP FX47607913 51 ROLLS 14700 KGS 25 CBM"), the columns are: Container_No, Container_Type, Seal_No, Package_Qty, Package_Type, Gross_Weight, Measurement.
    → container_no=MSMU1729605, container_type=20GP, seal_no=FX47607913, package_qty=51, package_type=ROLLS, gross_weight=14700 KGS, measurement=25 CBM.
  - CRITICAL: DO NOT leave fields null if they are printed on the same line as the container!
  - RULE: First value = container. If the second value is a size (e.g. 40HC, 20GP), it is the container_type, and the third value is the seal_no.
  - CRITICAL: Never extract a seal string as a separate container.

PACKAGE DETAILS (IMPORTANT - STAGGERED LAYOUTS):
  - Weights, volumes, and package types are often STAGGERED on the lines *below* or *to the right* of the container number.
  - Scan the ENTIRE vertical column underneath the container number!
  - If you see `1 FLEXIBAG` below the container line, `1` is the qty and `FLEXIBAG` is the type.
  - If you see `20,320.00 KGS` below the container line in the weight column, that is the weight.
  - If you see `1X20' GP` below the container line, `20GP` is the container_type.
  - Do not leave them null if the document breaks them down per container! Look carefully at the lines beneath the container number.
  - NEVER leave package_qty or package_type null if ANY package description exists on the page.
  - If only one container and total packages shown in header, copy them to the container.

SUMMARY / TOTAL ROWS — DO NOT CREATE CONTAINER ENTRIES FOR THESE:
  - BLs with multiple containers often have a TOTAL/SUMMARY row at the bottom
    that sums up weights and volumes across all containers.
  - Example: A line showing "36693.800 KGS" and "58.500 CBM" WITHOUT any
    container number (4 letters + 7 digits) is a TOTAL row.
  - DO NOT create a container entry for total/summary rows.
  - ONLY create container entries for rows/lines that have a valid container number.
  - Put total weight/volume in the top-level total_gross_weight and total_measurement.

SCAN ALL PAGES & MULTIPLE HBL SHEETS:
  - Container numbers often appear on PAGE 2 or later pages, not on page 1.
  - Page 1 may show description, qty, weight WITHOUT the container number.
  - If the document contains multiple HBLs (multiple reference numbers), you MUST scan EVERY HBL sheet and aggregate ALL containers from ALL sheets into the single "containers" array.
  - YOU MUST READ EVERY PAGE before concluding container_no is null.
  - Look in: "MARKS AND NUMBERS", "DESCRIPTION OF GOODS", "PARTICULARS".
  - If you find a container number on ANY page, use it.
  - NEVER return container_no as null if a valid 4-letter+7-digit pattern exists anywhere.

=====================================================================
STEP 6 — DESCRIPTION / GOODS CLEANUP
=====================================================================

Extract ONLY the actual product/commodity names. The goal is a clean, meaningful
description like "NOTEBOOK & EXERCISE BOOK" or "GARMENTS" or "AUTO PARTS".

STRIP ALL OF THESE (they are NOT product names):
  - Shipping instructions: "SHIPPER'S LOAD & COUNT", "SAID TO CONTAIN",
    "SHIPPER'S WEIGHT", "LOADED ON BOARD", "CLEAN ON BOARD"
  - Movement types: "CY-CY", "CY/CY", "FCL/FCL", "CFS/CFS", "DOOR/DOOR"
  - Container specs: "1X20'GP", "2X40'HQ", "S/40", "IN 20' CONTAINER"
  - Quantity prefixes: "10PCS", "500 CTNS", "2020 CARTONS" (put these in package_qty/type instead)
  - Reference numbers: "MBL#...", "S/C:...", "NAC NO:...", "PO#...", "REF NO:..."
  - Contact info: "TEL:...", "EMAIL:...", "FAX:..."
  - HS codes: "HS CODE: 4820.10", "H.S. CODE 8471"
  - Freight terms: "FREIGHT PREPAID", "FREIGHT COLLECT", "*FREIGHT COLLECT*"
  - Boilerplate: "AS PER ATTACHED LIST", "SEE ATTACHED", "DETAILS AS ABOVE"
    (if this appears, read the attachment pages for actual product names)
  - Container/seal numbers and BL references that appear in the description area
  - Weight/volume text: "19170.000KGS", "29.300CBM" (put these in weight/measurement)

WHAT TO KEEP — examples of valid goods descriptions:
  - NOTEBOOK & EXERCISE BOOK
  - GARMENTS, TEXTILES
  - FURNITURE, WOODEN FURNITURE
  - AUTO PARTS, SPARE PARTS
  - ELECTRONIC COMPONENTS
  - TOYS, PLASTIC TOYS
  - FOOTWEAR, SHOES
  - CERAMIC TILES
  - HOUSEHOLD GOODS

FOR "description" FIELD: The main product name(s) for the entire shipment.
FOR EACH container's "goods_description": The product name for that specific container.
If all containers carry the same goods, each container's goods_description = same value.

SEPARATOR: Use "\\n" (newline) between multiple product names.
  Example: "NOTEBOOK\\nEXERCISE BOOK" not "NOTEBOOK&EXERCISE BOOK"

=====================================================================
STEP 7 — REMAINING RULES
=====================================================================

1. ALL text MUST be UPPERCASE, EXCEPT for "description" and "goods_description" which MUST be in lowercase.
2. FREIGHT: Extract ONLY from the Freight box (PREPAID or COLLECT). Return null if unclear.
3. NOTIFY: If "Same as Consignee", copy full consignee details.
4. ATTACH LIST: If present, extract goods/weights/CBM from its rows.
5. CARRIER: From logo, header, or SIGNED BY section.

=====================================================================
STEP 8 — VESSEL DETAILS (NEW)
=====================================================================

Extract ALL vessel mentions in the document:
- vessel: The OCEAN CARRIER vessel (the one arriving at port of discharge).
- voyage: The voyage number of the OCEAN CARRIER vessel (arrival voyage).
- loaded_vessel: If there is a FEEDER/PRE-CARRIAGE vessel (loaded at POL), extract it here.
- loaded_voyage: Voyage number of the feeder vessel.

In direct routes (no transshipment): vessel = loaded_vessel, voyage = loaded_voyage.
In transshipment routes: vessel ≠ loaded_vessel. They are different ships.

=====================================================================
OUTPUT — ONLY for BL documents. Return valid JSON. No markdown. No backticks.
=====================================================================

CRITICAL RULES FOR CONTAINERS:
  1. EVERY container object MUST include ALL 8 fields listed below.
     If a value is not found in the document, set it to null — do NOT omit the field.
  2. DO NOT split containers into separate objects based on package lines.
     One container number = exactly ONE object.
  3. Format the container_type as a simple string (e.g., "40HC", "20GP", "45HC").
  4. If multiple containers have different package/weight details, scan the columns/lines to the right or below the container number to correctly associate those values to the specific container.
  5. SINGLE-CONTAINER BLs: When there is only ONE container, the package qty,
     package type, gross weight, and measurement are usually shown in the HEADER
     row (e.g. "No. of Pkgs" / "Gross Weight" / "Measurement" columns at the top).
     You MUST copy those values into the container's fields.
     Example: If header shows "3,288 CTNS" and "9,690.000KGS" and "67.006CBM"
     and there is one container TGBU8922277, then that container gets:
       package_qty=3288, package_type=CTNS, gross_weight=9690.000 KGS,
       measurement=67.006 CBM
  6. AGGREGATE IDENTICAL CONTAINERS: If the same container number appears multiple times (e.g. on different lines for different products), you MUST combine them into a SINGLE container object by summing their package_qty, gross_weight, and measurement. NEVER output the same container_no multiple times. Combine their goods_description with newlines.
  7. Container type MUST be in standard code format. Normalize ALL variants:
       HC and HQ are the SAME — both mean High Cube → "40HC" or "45HC"
       - "40'HC", "40HQ", "40' HIGH CUBE", "40X96HIGHCUBE", "40HC" → "40HC"
       - "20' GP", "20GP", "1X20GP", "20G0" → "20GP"
       - "40' GP", "40GP", "1X40GP" → "40GP"
       - Reefer ALWAYS needs a size: "20RF" or "40RF". NEVER return just "REEFER".
         If document says "REEFER" without size, use context to find size, default "20RF".
       - Remove: apostrophes, spaces, leading count prefix ("1X", "2X", "3X"), X inches spec ("X96")
       - Example: "40X96\"HIGHCUBE" → strip X96 → "40HIGHCUBE" → "40HC"
  8. Container numbers and seal numbers often appear separated by slashes in a long string:
     "MRSU7913121/ML-ID1040329/40HC/1000BAGS/25750.000KGS/43.000CBM"
     In this example, the FIRST matching pattern (4 letters+7 digits) is container_no=MRSU7913121, and seal_no=ML-ID1040329.

{
  "document_type": "MASTER BILL OF LADING or HOUSE BILL OF LADING",
  "bl_type": "ORIGINAL or SEA WAYBILL (resolved value only, not raw text)",
  "reference_number": "B/L OR WAYBILL NUMBER",
  "shipper": "FULL SHIPPER NAME AND ADDRESS",
  "consignee": "FULL CONSIGNEE NAME AND ADDRESS",
  "notify": "FULL NOTIFY PARTY NAME AND ADDRESS (if data is same as consignee then place the consinee address here)",
  "carrier_name": "CARRIER NAME (only need to take Name  example : 
HAPAG-LLOYD AKTIENGESELLSCHAFT, HAMBURG Then Value only HAPAG-LLOYD only)",
  "carrier_code": "JORDEX DROPDOWN CODE e.g. OOLU for OOCL, HAPAG LLOYD for Hapag-Lloyd, MSCU for MSC, ZIMU for ZIM",
  "vessel": "The OCEAN CARRIER vessel (the one arriving at port of discharge)",
  "voyage": "The voyage number of the OCEAN CARRIER vessel (arrival voyage)",
  "loaded_vessel": "FEEDER VESSEL NAME or null",
  "loaded_voyage": "FEEDER VOYAGE or null",
  "port_of_loading": "PORT NAME",
  "port_of_discharge": "PORT NAME",
  "place_of_delivery": "PLACE NAME OR null",
  "marks_and_numbers": "MARKS DETAILS OR N/M",
  "number_and_type_of_packages": "e.g. 2020 CARTONS",
  "description": "clean commodity names in lowercase only",
  "shipped_on_board_date": "YYYY-MM-DD (CRITICAL: If both a 'Loaded' date and a 'Departure' date are provided for the same location, you MUST extract the 'Departure' date. Do not use the 'Loaded' date if a distinct 'Departure' date exists)",
  "containers": [
    {
      "container_no": "4 LETTERS + 7 DIGITS (e.g. OOCU5376542) — REQUIRED",
      "container_type": "e.g. 40HC — or null if not found",
      "seal_no": "SEAL NUMBER — or null if not found",
      "package_qty": "NUMBER ONLY (e.g. 2020) — or null if not found",
      "package_type": "e.g. CARTONS — or null if not found",
      "gross_weight": "e.g. 13736.000 KGS — or null if not found",
      "measurement": "e.g. 67.590 CBM — or null if not found",
      "goods_description": "clean commodity names in lowercase — or null if not found"
    }
  ],
  "total_gross_weight": "TOTAL WEIGHT",
  "total_measurement": "TOTAL VOLUME",
  "freight_charges": "PREPAID OR COLLECT OR null",
  "issue_place_and_date": "PLACE AND DATE"
}"""


CONTAINER_RETRY_PROMPT = """The following JSON was extracted from this shipping document (Bill of Lading).
However, the container number(s) are missing.

RULE: Every Bill of Lading ALWAYS contains at least one container number.
Container number = EXACTLY 4 UPPERCASE LETTERS + 7 DIGITS (ISO 6346 pattern: [A-Z]{{4}}[0-9]{{7}})

Examples of valid container numbers: OOCU5376542, FANU1151538, TCLU7845231, HLBU3704517

WHERE TO LOOK IN THE PDF:
  - "MARKS AND NUMBERS" column or box
  - "CONTAINER NO." or "CNTR NO" column in any table
  - "PARTICULARS FURNISHED BY SHIPPER" section
  - Any table row — container numbers often appear on PAGE 2 or later pages
  - Lines containing slash-separated values like "MRSU7913121/ML-ID1040329/40HC/1000BAGS/25750.000KGS/43.000CBM"
    (In this example, container_no = MRSU7913121, seal_no = ML-ID1040329)
  - RULE: If strings are separated by slashes "/", the FIRST matching the pattern is usually the container.
  - Near the goods description, weight, or measurement columns
  - Stamp or typed text anywhere on any page of the document

TASK:
1. Scan EVERY PAGE of the attached PDF carefully for the container number pattern.
2. Find ALL container numbers (4 uppercase letters + 7 digits).
3. Return the SAME JSON as below but with container_no filled in.
4. IMPORTANT: If the current "containers" array is empty [], you MUST create a new container object for each container number you find (e.g., {{"container_no": "MRSU7913121"}}).
5. If a container entry already exists with missing/null data, update it.
6. Do NOT change any other field outside of the "containers" array. Return ONLY valid JSON. No markdown. No backticks.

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
            from docx2pdf import convert
            convert(docx_path, pdf_path)
            return pdf_path
        except Exception:
            pass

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

    MIME_TYPES = {
        ".pdf":  "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc":  "application/msword",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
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

    resp = requests.post(url, headers=headers, json=payload, timeout=120)

    # Fallback model on rate limit / overload
    if resp.status_code in (429, 503, 500):
        log.warning("Primary model failed (%d), falling back to smart model", resp.status_code)
        url = cfg.GEMINI_SMART_URL
        resp = requests.post(url, headers=headers, json=payload, timeout=120)

    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API error {resp.status_code}: {resp.text[:500]}")

    result = resp.json()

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
                # Pick the most complete object (most keys = full extraction)
                parsed = max(objects, key=lambda o: len(o) if isinstance(o, dict) else 0)
                log.info("Parsed %d JSON objects from response, using largest (%d keys)",
                         len(objects), len(parsed) if isinstance(parsed, dict) else 0)
            else:
                raise RuntimeError(f"Failed to parse Gemini JSON: {e}\nRaw: {text[:500]}")
        else:
            # Other parse errors — try cleaning
            text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
            try:
                parsed = json.loads(text, strict=False)
            except json.JSONDecodeError as e2:
                raise RuntimeError(f"Failed to parse Gemini JSON: {e2}\nRaw: {text[:500]}")

    # Non-BL document
    if parsed.get("skip"):
        return parsed

    # Post-processing
    parsed = _fix_document_type(parsed, pdf_path)
    parsed = _fix_bl_type(parsed)
    parsed = _fix_carrier_code(parsed)
    parsed = _fix_container_numbers(parsed)

    # HBL container retry
    retry_count = 0
    while _has_missing_containers(parsed) and retry_count < 3:
        parsed = _retry_container_extraction(pdf_path, parsed)
        retry_count += 1

    # MBL reference retry
    if _has_bad_reference_number(parsed):
        parsed = _retry_mbl_extraction(pdf_path, parsed)

    return parsed


# ══════════════════════════════════════════════════════════════════════
#  POST-PROCESSING FUNCTIONS
# ══════════════════════════════════════════════════════════════════════

def _fix_carrier_code(data):
    name = (data.get("carrier_name") or "").upper().strip()
    code = None
    for key, val in CARRIER_NAME_TO_CODE.items():
        if key.upper() in name or name in key.upper():
            code = val
            break
    data["carrier_code"] = code or name
    return data


def _fix_document_type(data, pdf_path=""):
    filename = os.path.basename(pdf_path).upper() if pdf_path else ""
    if "MASTER" in filename or "MBL" in filename:
        data["document_type"] = "MASTER BILL OF LADING"
        return data
    elif "HOUSE" in filename or "HBL" in filename:
        data["document_type"] = "HOUSE BILL OF LADING"
        return data

    consignee = (data.get("consignee") or "").upper()
    doc_type = (data.get("document_type") or "").upper()

    # Prioritize Jordex consignee as MBL
    if "JORDEX" in consignee:
        data["document_type"] = "MASTER BILL OF LADING"
    # Otherwise, trust the AI's classification (which now looks at Carrier Logos)
    elif "MASTER" in doc_type or "MBL" in doc_type:
        data["document_type"] = "MASTER BILL OF LADING"
    elif "HOUSE" in doc_type or "HBL" in doc_type:
        data["document_type"] = "HOUSE BILL OF LADING"
    else:
        # Fallback
        data["document_type"] = "HOUSE BILL OF LADING"
    return data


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


def _fix_container_numbers(data):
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
        match = CONTAINER_PATTERN.search(raw_no)
        if match:
            container["container_no"] = match.group(0)
            clean_list.append(container)

    # Scavenge from marks_and_numbers
    if not clean_list and data.get("marks_and_numbers"):
        marks = str(data["marks_and_numbers"]).upper()
        matches = CONTAINER_PATTERN.findall(marks)
        for m_no in matches:
            clean_list.append({
                "container_no": m_no,
                "container_type": "UNKNOWN",
                "goods_description": data.get("description", ""),
            })

    data["containers"] = clean_list
    data = _normalize_container_fields(data)
    return data


def _normalize_container_fields(data: dict) -> dict:
    REQUIRED_FIELDS = [
        "container_no", "container_type", "seal_no", "package_qty",
        "package_type", "gross_weight", "measurement", "goods_description",
    ]

    containers = data.get("containers", [])
    for c in containers:
        for field in REQUIRED_FIELDS:
            if field not in c:
                c[field] = None
        ct = c.get("container_type")
        if ct and isinstance(ct, str):
            ct = ct.replace("'", "").replace("\u2019", "").replace(" ", "").upper()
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
    return data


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
        resp = requests.post(cfg.GEMINI_FAST_URL, headers=headers, json=payload, timeout=120)
        if resp.status_code in (429, 503, 500):
            resp = requests.post(cfg.GEMINI_SMART_URL, headers=headers, json=payload, timeout=120)
        if resp.status_code != 200:
            return current_data

        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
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
            retry_parsed = _fix_document_type(retry_parsed)
            retry_parsed = _fix_bl_type(retry_parsed)
            retry_parsed = _fix_carrier_code(retry_parsed)
            retry_parsed = _fix_container_numbers(retry_parsed)
            return retry_parsed

        return current_data
    except Exception as e:
        log.warning("Container retry failed: %s", e)
        return current_data


def _has_bad_reference_number(data: dict) -> bool:
    ref = str(data.get("reference_number") or "").strip()
    if not ref or ref.upper() in ("NONE", "NULL", "N/A", ""):
        return True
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
    try:
        resp = requests.post(cfg.GEMINI_FAST_URL, headers=headers, json=payload, timeout=120)
        if resp.status_code in (429, 503, 500):
            resp = requests.post(cfg.GEMINI_SMART_URL, headers=headers, json=payload, timeout=120)
        if resp.status_code != 200:
            return current_data

        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]

        retry_parsed = json.loads(text.strip())
        new_ref = (retry_parsed.get("reference_number") or "").strip()
        if new_ref and len(new_ref) >= 6 and not new_ref.isdigit():
            log.info("MBL retry SUCCESS — ref: '%s' → '%s'", current_ref, new_ref)
            current_data["reference_number"] = new_ref
            return current_data

        return current_data
    except Exception as e:
        log.warning("MBL retry failed: %s", e)
        return current_data