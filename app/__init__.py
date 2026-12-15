"""Flask app factory. No ORM and no frontend build step, so the project stays small.

The permanent cookie lasts as long as session retention. A page request
slides it. A token request does not set one, even when the browser already
has one. Static files do not set or refresh the cookie. SESSION_COOKIE_SECURE follows
TRAJMAP_COOKIE_SECURE (default true) so plain HTTP can turn the flag off.
An existing session directory gets a fresh .last_seen about every 10 minutes.
The help page reads the retention setting from the app config.
"""

from __future__ import annotations

from datetime import timedelta

from flask import Flask, request
from flask import session as flask_session

from . import config, db
from .sessions import (
    TokenBypassSessionInterface,
    get_or_create_session_id,
    is_token_request,
    touch_last_seen,
)


def create_app(*, debug: bool = False) -> Flask:
    """Build the app. Only python run.py passes debug=True.

    A server start refuses to run until TRAJMAP_SECRET_KEY is set.
    """
    config.check_settings()
    app = Flask(__name__)
    app.debug = debug
    app.config["SECRET_KEY"] = config.require_secret_key(dev=debug)
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # True once the site is HTTPS. The plain-HTTP test server sets this to false.
    app.config["SESSION_COOKIE_SECURE"] = config.env_flag("TRAJMAP_COOKIE_SECURE", True)
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=config.SESSION_RETENTION_DAYS)
    app.config["SESSION_RETENTION_DAYS"] = config.SESSION_RETENTION_DAYS

    config.ensure_directories()
    db.init_db()

    from .routes.pages import pages_bp
    from .routes.api import api_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp, url_prefix="/api")
    app.session_interface = TokenBypassSessionInterface()

    @app.before_request
    def _ensure_session():
        """Slide the cookie on an ordinary request. A token request is left alone."""
        if request.endpoint == "static" or is_token_request():
            return
        session_id = get_or_create_session_id()
        flask_session.modified = True
        touch_last_seen(session_id)

    @app.after_request
    def _token_privacy(response):
        if not is_token_request():
            return response
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
