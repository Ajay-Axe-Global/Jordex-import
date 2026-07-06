"""
run.py — Jordex Import Manager entry point
============================================
Creates Flask app, registers the routes blueprint, starts worker if auto mode.

Usage:
    python run.py
"""

import logging
from flask import Flask

from config import cfg


# ── Quiet werkzeug request logs ───────────────────────────────────────

class QuietRequestFilter(logging.Filter):
    """Only show 4xx/5xx errors from werkzeug."""
    def filter(self, record):
        msg = record.getMessage()
        if '" HTTP/' in msg:
            for code in ('400', '401', '403', '404', '500', '502', '503'):
                if f'" {code}' in msg:
                    return True
            return False
        return True


werkzeug_log = logging.getLogger('werkzeug')
werkzeug_log.setLevel(logging.WARNING)
werkzeug_log.addFilter(QuietRequestFilter())


# ── Create Flask app ──────────────────────────────────────────────────

def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(cfg.PROJECT_ROOT / "templates"),
        static_folder=str(cfg.STATIC_DIR),
    )
    app.secret_key = cfg.FLASK_SECRET_KEY

    # Initialize SQLite analytics DB (additive — existing JSON files untouched)
    try:
        from services.db import init_db
        init_db()
    except Exception as _db_err:
        import logging as _log
        _log.getLogger("run").warning("DB init warning (non-critical): %s", _db_err)

    # Register all routes
    from routes import api
    app.register_blueprint(api)

    return app


# ── Main ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = create_app()

    # Auto-start worker if persisted mode is 'auto'
    from workers.email_worker import start_worker, get_mode
    if get_mode() == "auto":
        start_worker(app)

    # Always start persistent scraper (watches queue autonomously)
    from jordex.scraper import start_persistent_scraper
    try:
        start_persistent_scraper()
    except Exception as e:
        print(f"Warning: Could not start persistent scraper: {e}")

    print(f"\n  Jordex Import Manager")
    print(f"  http://localhost:{cfg.FLASK_PORT}\n")

    app.run(
        debug=cfg.FLASK_DEBUG,
        port=cfg.FLASK_PORT,
        use_reloader=False,
    )