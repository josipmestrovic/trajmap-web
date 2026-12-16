"""Development entry point: `python run.py`.

This is the only place that turns debug on. gunicorn uses wsgi.py and leaves
debug off, so error pages do not show tracebacks.

The development server log masks every path segment after /result/,
/api/jobs/, and /api/results/. The filter is attached before app.run so the
reloader child process, which is the one that serves requests, has it too.
"""

import logging
import re

from app import create_app

# The segment ends at the next slash, question mark, or space, so a file
# name after the token (map.png) stays visible.
_TOKEN_IN_PATH = re.compile(r"(/(?:result|api/jobs|api/results)/)[^/? ]+")


class TokenPathFilter(logging.Filter):
    """Replace a request-path segment with <token> before the line is emitted.

    Werkzeug passes the request line as a %s argument, so the token is not
    in record.msg until getMessage() interpolates it.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _TOKEN_IN_PATH.sub(r"\1<token>", record.getMessage())
        record.args = ()
        return True


def mask_dev_server_log() -> None:
    """Attach the path filter to Werkzeug's request logger."""
    logging.getLogger("werkzeug").addFilter(TokenPathFilter())


app = create_app(debug=True)

if __name__ == "__main__":
    mask_dev_server_log()
    app.run(debug=True, port=5000)
