from pathlib import Path

import pytest

from src.redact import REDACTED, Redactor
from src.reports.textfields import (
    DETAIL_SUMMARY_CAP,
    ERROR_SUMMARY_CAP,
    PROGRESS_NOTE_CAP,
    TITLE_CAP,
    detail_summary,
    error_summary,
    normalize_submitter,
    one_line,
    submitter_of,
)

SECRET = "PLANTED-SECRET-XYZ"


@pytest.fixture
def redactor() -> Redactor:
    return Redactor([SECRET])


def test_first_non_empty_line(redactor: Redactor) -> None:
    assert one_line("\n  \nHeadline here\nsecond line", 80, redactor) == "Headline here"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("# Title", "Title"),
        ("### Deep title", "Deep title"),
        ("- item", "item"),
        ("* item", "item"),
        ("> quoted", "quoted"),
        ("`code` start", "code start"),
        ("`fix/x` is back at `40d0383`", "fix/x is back at `40d0383`"),
        ("**Coding rules:** n/a, no code written.", "Coding rules: n/a, no code written."),
        ("- **Next:** merge **now**", "Next: merge now"),
        ("**Done: pushed, not merged.**", "Done: pushed, not merged."),
        ("*Note* the rest", "Note the rest"),
        ("Copy src/**/a.py and lib/**/b.py", "Copy src/**/a.py and lib/**/b.py"),  # globs
        ("2 ** 3 ** 4", "2 ** 3 ** 4"),
        ("```python", "python"),
        ("> - # nested", "nested"),
        ("#hashtag-less", "hashtag-less"),
    ],
)
def test_leading_markdown_markers_stripped(redactor: Redactor, raw: str, expected: str) -> None:
    assert one_line(raw, 80, redactor) == expected


def test_marker_only_line_is_skipped(redactor: Redactor) -> None:
    assert one_line("```\nreal line", 80, redactor) == "real line"


def test_whitespace_collapsed(redactor: Redactor) -> None:
    assert one_line("  a \t b    c  ", 80, redactor) == "a b c"


def test_cap_appends_ellipsis(redactor: Redactor) -> None:
    capped = one_line("x" * 100, 80, redactor)
    assert capped == "x" * 79 + "…" and len(capped) == 80


def test_exactly_cap_is_not_cut(redactor: Redactor) -> None:
    assert one_line("y" * 80, 80, redactor) == "y" * 80


def test_cap_on_character_boundary(redactor: Redactor) -> None:
    capped = one_line("é" * 90, 10, redactor)
    assert capped == "é" * 9 + "…"


def test_redacts_before_cap(redactor: Redactor) -> None:
    # The secret straddles the cap: redacting after the cut would leave its first half.
    text = "a" * 70 + SECRET
    capped = one_line(text, 80, redactor)
    expected = "a" * 70 + REDACTED
    if len(expected) > 80:
        expected = expected[:79] + "…"
    assert capped == expected


def test_redacts_known_token_shapes(redactor: Redactor) -> None:
    line = one_line("call with Authorization: Bearer abcdefghijklmnop1234", 160, redactor)
    assert line is not None and "abcdefghijklmnop1234" not in line


def test_home_prefix_becomes_tilde(redactor: Redactor) -> None:
    home = str(Path.home())
    assert one_line(f"edit {home}/proj/a.py", 160, redactor) == "edit ~/proj/a.py"


@pytest.mark.parametrize("raw", [None, "", "   ", "\n\n", "#", "```\n> \n-"])
def test_null_on_empty(redactor: Redactor, raw: str | None) -> None:
    assert one_line(raw, 80, redactor) is None


def test_caps_per_spec() -> None:
    assert (TITLE_CAP, PROGRESS_NOTE_CAP, ERROR_SUMMARY_CAP, DETAIL_SUMMARY_CAP) == (
        80, 500, 200, 160,
    )  # fmt: skip


def test_error_summary_takes_traceback_exception_line(redactor: Redactor) -> None:
    error = (
        'Traceback (most recent call last):\n  File "x.py", line 1, in <module>\n'
        "    boom()\nValueError: bad value\n\n"
    )
    assert error_summary(error, redactor) == "ValueError: bad value"


def test_error_summary_first_line_otherwise(redactor: Redactor) -> None:
    assert error_summary("stall: no output for 600 s\nmore", redactor) == (
        "stall: no output for 600 s"
    )


@pytest.mark.parametrize("detail", ["[123, 456]", " [1] ", '{"pids": [1]}', "[]", '"x"'])
def test_detail_summary_drops_json(redactor: Redactor, detail: str) -> None:
    assert detail_summary(detail, redactor) is None


def test_detail_summary_keeps_prose(redactor: Redactor) -> None:
    assert detail_summary("[warn] exit 1: tests failed", redactor) == "[warn] exit 1: tests failed"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("alice", "alice"),
        ("Team-Leader", "team-leader"),
        ("  bob  ", "bob"),
        ("claude-code", "claude-code"),
        ("a.b_c-1", "a.b_c-1"),
        ("x" * 32, "x" * 32),
        ("x" * 33, None),
        ("has space", None),
        ("ünïcode", None),
        ("", None),
        (None, None),
        ("a/b", None),
    ],
)
def test_normalize_submitter(raw: str | None, expected: str | None) -> None:
    assert normalize_submitter(raw) == expected


def test_home_sibling_is_not_rewritten(redactor: Redactor) -> None:
    home = str(Path.home())
    assert one_line(f"see {home}x/y", 160, redactor) == f"see {home}x/y"


@pytest.mark.parametrize(
    ("explicit", "client", "expected"),
    [
        ("Alice", "claude-code", "alice"),
        (None, "claude-code", "claude-code"),
        ("bad value!", "claude-code", "claude-code"),
        ("bad value!", "also bad!", "unknown"),
        (None, None, "unknown"),
    ],
)
def test_submitter_chain(explicit: str | None, client: str | None, expected: str) -> None:
    assert submitter_of(explicit, client) == expected
