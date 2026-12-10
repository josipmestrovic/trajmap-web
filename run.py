"""Development entry point: `python run.py`.

This is the only place that turns debug on. gunicorn uses wsgi.py and leaves
debug off, so error pages do not show tracebacks.
"""

from app import create_app

app = create_app(debug=True)

if __name__ == "__main__":
    app.run(debug=True, port=5000)
