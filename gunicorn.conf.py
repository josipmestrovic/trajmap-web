"""HTTP server settings for the test server.

One process, so the scientific libraries load once. Threads, so a long upload
does not freeze the other pages. The timeout is one hour because a multi-GB
upload is one request and gunicorn's default of 30 seconds would stop it.
The job worker is a separate process, not one of these HTTP workers.
Threads are the global upload cap plus eight, so pages stay reachable
while uploads are in flight.
graceful_timeout is only for stopping this HTTP process.
Gunicorn 27 opens a control socket unless this is turned off. Nothing here uses it.
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config import MAX_CONCURRENT_UPLOADS_GLOBAL

bind = "0.0.0.0:8000"
# One worker: the lookup limiter lives in this process. Move it to SQLite
# or nginx before raising this number.
workers = 1
worker_class = "gthread"
threads = MAX_CONCURRENT_UPLOADS_GLOBAL + 8
control_socket_disable = True
timeout = 3600
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
# No path, query, request line, or referer: a token sits in all of them.
access_log_format = '%(h)s %(t)s "%(m)s %(H)s" %(s)s %(b)s %(M)s "%(a)s"'
