"""Flask app factory. No ORM and no frontend build step, so the project stays small.

The permanent cookie lasts as long as session retention. A page request
slides it. A token request does not set one, even when the browser already
has one. Static files do not set or refresh the cookie. A token lookup that has
failed too often gets 429 and no cookie. The count is kept in this process.
SESSION_COOKIE_SECURE follows
TRAJMAP_COOKIE_SECURE (default true) so plain HTTP can turn the flag off.
An existing session directory gets a fresh .last_seen about every 10 minutes.
The help page reads the retention setting from the app config.
"""

from __future__ import annotations

from datetime import timedelta

from flask import Flask, jsonify, render_template, request
from flask import session as flask_session

from . import config, db
from .ratelimit import SlidingWindow
from .sessions import (
    TokenBypassSessionInterface,
    get_or_create_session_id,
    is_token_request,
    touch_last_seen,
)


def _another_site_sent_the_browser() -> bool:
    """True when another site made the browser request this URL.

    Browsers set Sec-Fetch-Site and a page cannot change it. That covers an
    image, a fetch, and a navigation started by the other site, so none of
    them can fill this address's lookup limit. A typed address, a same-site
    request, and a client that sends no such header still count.
    """
    return request.headers.get("Sec-Fetch-Site", "").strip().lower() == "cross-site"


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
    app.extensions["trajmap_lookup_limiter"] = SlidingWindow()

    @app.before_request
    def _ensure_session():
        """Slide the cookie on an ordinary request. A token request is left alone."""
        if request.endpoint == "static" or is_token_request():
            return
        session_id = get_or_create_session_id()
        flask_session.modified = True
        touch_last_seen(session_id)

    @app.before_request
    def _block_token_lookups():
        """Refuse a token lookup from an address that is already over the limit.

        This runs after the session hook and before the view, so a blocked
        address is not looked up and cannot tell a real token from a miss.
        """
        if not is_token_request():
            return None
        blocked, retry_after = app.extensions["trajmap_lookup_limiter"].check(
            request.remote_addr or "unknown",
            config.LOOKUP_FAILURE_MAX,
            config.LOOKUP_WINDOW_SECONDS,
        )
        if not blocked:
            return None
        if request.endpoint == "pages.result_page":
            response = app.make_response(
                render_template(
                    "result.html",
                    blocked=True,
                    message="Too many requests. Try again later.",
                )
            )
        else:
            response = jsonify({"error": "Too many requests. Try again later."})
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response

    @app.after_request
    def _token_privacy(response):
        if not is_token_request():
            return response
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.after_request
    def _record_lookup_miss(response):
        """Count a token 404. A 200, a 429, and a browser request from another site are not counted.

        Registered after the privacy hook, so Flask runs this first and the
        status it sees is the one the view or the block hook returned.
        """
        if (
            is_token_request()
            and response.status_code == 404
            and not _another_site_sent_the_browser()
        ):
            app.extensions["trajmap_lookup_limiter"].record(
                request.remote_addr or "unknown",
                config.LOOKUP_WINDOW_SECONDS,
            )
        return response

    return app
