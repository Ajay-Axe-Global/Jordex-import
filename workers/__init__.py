"""
workers/ — Background task modules
===================================
- queue_manager:    Runtime state persistence (queue, tracker, log, mode)
- tracking_worker:  Carrier dispatch and async tracking threads
- email_worker:     Gmail fetch → parallel extraction → tracking dispatch
"""

from workers.queue_manager import (
    load_queue, save_queue, push_to_queue, remove_from_queue,
    get_pending_items, get_update_items, update_item_status,
    load_tracker, save_tracker, update_tracker,
    add_log, get_logs,
    load_mode, save_mode,
    load_settings, save_settings,
)

from workers.tracking_worker import (
    dispatch_tracking,
    get_active_tracking,
    tracking_executor,
)

from workers.email_worker import (
    start_worker, stop_worker, set_mode, get_mode,
    get_status as get_worker_status,
    run_extraction_cycle,
)