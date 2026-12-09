"""Production entry point for gunicorn: `gunicorn -w 2 -b 0.0.0.0:8000 wsgi:app`.

Those workers serve HTTP. The job worker is separate and must stay a single
`python -m app.worker`.
"""

from app import create_app

app = create_app()
