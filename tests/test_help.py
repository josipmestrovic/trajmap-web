"""Help lists the live limits and the multi-chain hint."""

_CHAIN = (
    "If a later chain starts with a residue number lower than the previous residue, "
    "that residue is renumbered to the previous number plus 1."
)


def test_help_lists_the_current_limits_and_the_chain_hint(monkeypatch):
    from app import config, create_app
    from app.routes.pages import HELP_SECTIONS

    monkeypatch.setattr(config, "MAX_FILE_MIB", 1500)
    monkeypatch.setattr(config, "MAX_AVERAGE_MATRICES", 3)
    client = create_app().test_client()
    page = client.get("/help").get_data(as_text=True)
    assert "1500 MiB" in page
    assert "up to 3." in page
    assert "up to eight" not in page
    for section_id, title in HELP_SECTIONS:
        assert f'href="#{section_id}"' in page
        assert f'id="{section_id}"' in page
        assert title in page
    for label in (
        "Maximum file size",
        "Maximum input per job",
        "Maximum files per job",
        "Maximum matrices in an average",
        "Retention",
        "Maximum run time",
    ):
        assert label in page
    assert "Trajectory map" in page
    assert "Analyses (workflows)" in page
    assert "difference.csv" in page
    assert "Protein or DNA" in page
    assert "Number of residues" not in page
    assert "2 to 3 compatible CSV matrices" in page
    assert "2-3 compatible" not in page
    assert "matrix2map" not in page
    assert _CHAIN in page
    assert _CHAIN in client.get("/analyze").get_data(as_text=True)
    assert 'id="multi-chain"' in page
    assert "MIT License" in page
    assert 'href="https://doi.org/10.1093/nargab/lqad114"' in page
    assert "img/unizg-logo.webp" not in page
    assert "img/pmf-logo.webp" not in page
    assert "img/funded-by-eu.webp" not in page


def test_help_says_a_job_can_be_stopped_for_memory_or_storage():
    from app import create_app

    client = create_app().test_client()
    page = client.get("/help").get_data(as_text=True)
    assert (
        "A running job that uses too much memory or storage, or runs while "
        "the server disk is nearly full, is stopped and shows status "
        "Stopped: resource limit, with the reason."
    ) in page
    assert "Maximum memory" not in page
    body = client.get("/api/limits").get_json()
    assert "max_memory_mib" not in body
    assert "max_job_workspace_mib" not in body
