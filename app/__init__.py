"""Flask app factory. No ORM and no frontend build step, so the project stays small.

The permanent cookie lasts as long as a submitted job's files are kept.
A page request slides it. A token request does not set one, even when the
browser already has one. Static files do not set or refresh the cookie.
A token lookup that has failed too often gets 429 and no cookie. The count
is kept in this process. SESSION_COOKIE_SECURE follows
TRAJMAP_COOKIE_SECURE (default true) so plain HTTP can turn the flag off.
The help page reads the retention setting from the app config.
An unknown browser URL renders the Page not found page. An unknown URL
under /api/ stays a JSON 404. /result/<token> keeps its own not-found page.
Only the homepage is indexable. Every other response sends
X-Robots-Tag: noindex, nofollow.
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
    is_preview_read_request,
    is_public_sample_request,
    is_token_request,
)


def create_app(*, debug: bool = False) -> Flask:
    """Build the app. Only python run.py passes debug=True.

    A server start refuses to run until TRAJMAP_SECRET_KEY is set.
    """
    config.check_settings()
    app = Flask(__name__)
    app.debug = debug
    app.config["SECRET_KEY"] = config.require_secret_key(dev=debug)
    app.config["MAX_CONTENT_LENGTH"] = config.content_length_bytes()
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
    app.extensions["trajmap_upload_limiter"] = SlidingWindow()
    app.extensions["trajmap_submit_limiter"] = SlidingWindow()
    app.extensions["trajmap_render_limiter"] = SlidingWindow()

    @app.before_request
    def _ensure_session():
        """Slide the cookie on an ordinary request. A token request is left alone."""
        if (
            request.endpoint == "static"
            or is_token_request()
            or is_public_sample_request()
            or is_preview_read_request()
        ):
            return
        get_or_create_session_id()
        flask_session.modified = True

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
    def _index_homepage_only(response):
        """Keep search engines on the landing page. Other routes stay out of the index."""
        if request.path != "/":
            response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response

    @app.after_request
    def _record_lookup_miss(response):
        """Count a token 404. A 200 and a 429 are not counted.

        Sec-Fetch-Site is not consulted. A script can set it and skip the
        limit, and on plain HTTP a browser does not send it at all.
        Registered after the privacy hook, so Flask runs this first and the
        status it sees is the one the view or the block hook returned.
        """
        if is_token_request() and response.status_code == 404:
            app.extensions["trajmap_lookup_limiter"].record(
                request.remote_addr or "unknown",
                config.LOOKUP_WINDOW_SECONDS,
            )
        return response

    @app.errorhandler(404)
    def page_not_found(_error):
        """HTML for a browser miss. A path under /api/ stays JSON.

        A view that already returned its own 404, including the result
        page, does not come through here.
        """
        if request.path == "/api" or request.path.startswith("/api/"):
            return jsonify({"error": "Not found."}), 404
        return render_template("404.html"), 404

    @app.errorhandler(413)
    def request_too_large(_error):
        """JSON instead of an HTML error when the body exceeds the request cap.

        Werkzeug checks Content-Length before the view and removes its spooled
        temp file when the request closes. Nothing is written under uploads/.
        """
        from .routes.api import file_too_large_message

        declared = request.content_length or config.MAX_FILE_MIB * 1024 * 1024
        return jsonify({"error": file_too_large_message(declared)}), 413

    return app
