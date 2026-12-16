"""HTTP server settings for the test server.

One process, so the scientific libraries load once. Threads, so a long upload
does not freeze the other pages. The timeout is one hour because a multi-GB
upload is one request and gunicorn's default of 30 seconds would stop it.
The job worker is a separate process, not one of these HTTP workers.
Four threads means at most four uploads at once.
graceful_timeout is only for stopping this HTTP process.
Gunicorn 27 opens a control socket unless this is turned off. Nothing here uses it.
"""

bind = "0.0.0.0:8000"
# One worker: the lookup limiter lives in this process. Move it to SQLite
# or nginx before raising this number.
workers = 1
worker_class = "gthread"
threads = 4
control_socket_disable = True
timeout = 3600
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
# No path, query, request line, or referer: a token sits in all of them.
access_log_format = '%(h)s %(t)s "%(m)s %(H)s" %(s)s %(b)s %(M)s "%(a)s"'
