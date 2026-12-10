"""HTTP server settings for the test server.

One process, so the scientific libraries load once. Threads, so a long upload
does not freeze the other pages. The timeout is one hour because a multi-GB
upload is one request and gunicorn's default of 30 seconds would stop it.
The job worker is a separate process, not one of these HTTP workers.
graceful_timeout is only for stopping this HTTP process.
"""

bind = "0.0.0.0:8000"
workers = 1
worker_class = "gthread"
threads = 4
timeout = 3600
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
