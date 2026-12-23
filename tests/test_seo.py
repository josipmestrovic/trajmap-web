"""Homepage indexing, robots.txt, and landing metadata."""

_NOINDEX = "noindex, nofollow"
_DESCRIPTION = (
    "TrajMap analyzes molecular dynamics simulations in the browser. "
    "Build a displacement matrix, draw a trajectory map, and inspect "
    "residue shifts without an account."
)


def test_robots_txt_allows_the_homepage_and_static_files_only():
    from app import create_app

    response = create_app().test_client().get("/robots.txt")
    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    text = response.get_data(as_text=True)
    assert "User-agent: *" in text
    assert "Allow: /$" in text
    assert "Allow: /static/" in text
    assert "Disallow: /analyze" in text
    assert "Disallow: /samples" in text
    assert "Disallow: /help" in text
    assert "Disallow: /example" in text
    assert "Disallow: /result" in text
    assert "Disallow: /api" in text
    assert "Sitemap:" not in text


def test_only_the_homepage_is_indexable():
    from app import create_app

    client = create_app().test_client()
    home = client.get("/")
    assert home.status_code == 200
    assert home.headers.get("X-Robots-Tag") is None
    home_text = home.get_data(as_text=True)
    assert "<title>TrajMap — analyze molecular dynamics trajectory maps</title>" in home_text
    assert f'<meta name="description" content="{_DESCRIPTION}">' in home_text
    assert 'name="robots"' not in home_text
    assert 'type="application/ld+json"' in home_text
    assert '"@type": "WebApplication"' in home_text
    assert '"name": "TrajMap"' in home_text
    assert "molecular dynamics" in home_text
    assert "trajectory map" in home_text

    for path in (
        "/analyze",
        "/samples",
        "/help",
        "/example/map",
        "/does-not-exist",
        "/static/style.css",
        "/api/limits",
        "/robots.txt",
    ):
        response = client.get(path)
        assert response.headers["X-Robots-Tag"] == _NOINDEX, path
        if response.mimetype == "text/html":
            assert f'<meta name="robots" content="{_NOINDEX}">' in response.get_data(as_text=True)
