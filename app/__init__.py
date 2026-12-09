"""Flask app factory. No ORM and no frontend build step, so the project stays small.

The permanent cookie lasts as long as session retention, and each request
slides it. An existing session directory gets a fresh .last_seen.
"""

from __future__ import annotations

from datetime import timedelta

from flask import Flask
from flask import session as flask_session

from . import config, db
from .sessions import get_or_create_session_id, touch_last_seen


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = config.SECRET_KEY
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = not app.debug
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=config.SESSION_RETENTION_DAYS)

    config.ensure_directories()
    db.init_db()

    from .routes.pages import pages_bp
    from .routes.api import api_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp, url_prefix="/api")

    @app.before_request
    def _ensure_session():
        session_id = get_or_create_session_id()
        flask_session.modified = True
        touch_last_seen(session_id)

    return app
