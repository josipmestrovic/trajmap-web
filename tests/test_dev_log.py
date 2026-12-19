"""The development server log must not print a token or a job id."""

import logging


def _record(message, args):
    return logging.LogRecord(
        name="werkzeug",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=args,
        exc_info=None,
    )


def test_a_werkzeug_style_record_masks_every_path_segment():
    from run import TokenPathFilter

    line = '127.0.0.1 - - [16/Dec/2026 10:00:00] "%s" %s %s'
    paths = (
        "/result/" + "A" * 43,
        "/api/jobs/" + "B" * 42,
        "/api/results/" + "ab" * 16 + "/map.png",
        "/api/jobs/" + "C" * 43 + "/renders/latest",
        "/api/results/" + "D" * 43 + "/render/1/map.png",
    )
    expected = (
        "/result/<token>",
        "/api/jobs/<token>",
        "/api/results/<token>/map.png",
        "/api/jobs/<token>/renders/latest",
        "/api/results/<token>/render/1/map.png",
    )
    mask = TokenPathFilter()
    for path, masked in zip(paths, expected):
        record = _record(line, (f"GET {path} HTTP/1.1", "200", "-"))
        assert mask.filter(record)
        text = record.getMessage()
        assert masked in text
        assert path not in text
        assert "map.png" not in path or "map.png" in text

    query = "/analyze?from=" + "D" * 43
    record = _record(line, (f"GET {query} HTTP/1.1", "200", "-"))
    assert mask.filter(record)
    text = record.getMessage()
    assert "/analyze?from=<token>" in text
    assert "D" * 43 not in text


def test_a_record_with_no_args_is_masked_the_same_way():
    from run import TokenPathFilter

    token = "C" * 43
    record = _record(
        f'127.0.0.1 - - [16/Dec/2026 10:00:00] "GET /api/jobs/{token} HTTP/1.1" 200 -',
        None,
    )
    assert TokenPathFilter().filter(record)
    assert token not in record.getMessage()
    assert "/api/jobs/<token>" in record.getMessage()
