"""Development entry point: `python run.py`. Production uses wsgi.py with gunicorn."""

from app import create_app

app = create_app(debug=True)

if __name__ == "__main__":
    app.run(debug=True, port=5000)
