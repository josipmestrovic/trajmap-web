"""Development entry point: `python run.py`.

This is the only place that turns debug on. gunicorn uses wsgi.py and leaves
debug off, so error pages do not show tracebacks.

The development server log masks every path segment after /result/,
/api/jobs/, and /api/results/, and the from= value on /analyze. The filter
is attached before app.run so the reloader child process, which is the one
that serves requests, has it too.
"""

import logging
import re

from app import create_app

# The segment ends at the next slash, question mark, or space, so a file
# name after the token (map.png) stays visible. from= is the same bearer
# token on the analyze page, so that query value is masked too.
_TOKEN_IN_PATH = re.compile(r"(/(?:result|api/jobs|api/results)/)[^/? ]+")
_TOKEN_IN_FROM = re.compile(r"([?&]from=)[^& ]+")


class TokenPathFilter(logging.Filter):
    """Replace a request-path segment with <token> before the line is emitted.

    Werkzeug passes the request line as a %s argument, so the token is not
    in record.msg until getMessage() interpolates it.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        text = _TOKEN_IN_PATH.sub(r"\1<token>", record.getMessage())
        record.msg = _TOKEN_IN_FROM.sub(r"\1<token>", text)
        record.args = ()
        return True


def mask_dev_server_log() -> None:
    """Attach the path filter to Werkzeug's request logger."""
    logging.getLogger("werkzeug").addFilter(TokenPathFilter())


app = create_app(debug=True)

if __name__ == "__main__":
    mask_dev_server_log()
    app.run(debug=True, port=5000)
