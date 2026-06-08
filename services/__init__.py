"""
services/ — Core business logic modules
=========================================
- gmail:       OAuth, token management, email parsing
- extractor:   PDF → Gemini AI extraction
- comparison:  AI comparison engine (main + routing in parallel)
"""

from services.gmail import (
    get_valid_token, get_access_token, refresh_access_token,
    save_tokens, load_tokens_from_file,
    api_request, api_post,
    parse_header, parse_sender, extract_body,
    get_attachments_info, format_size, format_email_date,
    extract_oi_number, is_new_shipment,
    fetch_messages_parallel,
)

from services.extractor import extract_document, CARRIER_NAME_TO_CODE

from services.comparison import compare_with_ai, _safe_parse_json, _clean_system_data