"""HTTP entry point for gunicorn: `gunicorn -c gunicorn.conf.py wsgi:app`.

That process serves pages. It is not the job worker. The job worker stays a
single `python -m app.worker`. Debug stays off here.
"""

from app import create_app

app = create_app()
