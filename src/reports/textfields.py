"""The one-line text fields reports scope may carry (``title``, ``progress_note``,
``error_summary``, ``detail_summary``) and the ``submitted_by`` name.

Each is derived from text dioxide already stores and never copied in full: the first non-empty
line, leading markdown markers and bold stripped, whitespace collapsed, redacted (before the
cap, so a cut never leaves half a secret), the server user's home directory shown as ``~``, then
capped on a character boundary with ``…``. The reports body is redacted again as a whole on its way
out (belt and braces).
"""

import json
import re
from pathlib import Path

from src.redact import Redactor

TITLE_CAP = 80
# A whole status line (a pre-flight summary runs past 160): cut only a runaway line.
PROGRESS_NOTE_CAP = 500
ERROR_SUMMARY_CAP = 200
DETAIL_SUMMARY_CAP = 160
ELLIPSIS = "…"
TRACEBACK_HEADER = "Traceback (most recent call last):"

_MARKERS = "#-*>`"
# Balanced ``**bold**`` (never a glob's ``**``: no word, slash or star touches it from outside).
_BOLD = re.compile(r"(?<![\w/*])\*\*(?=[^\s*])([^*]*[^\s*])\*\*(?![\w/*])")
# A ``code`` or *emphasis* span that opens the line: unwrapped whole, not only its first marker.
_LEADING_SPAN = re.compile(r"(`|\*)(?=[^\s`*])([^`*]*[^\s`*])\1(?![\w./`*])")
_WHITESPACE = re.compile(r"\s+")
_SUBMITTER = re.compile(r"[a-z0-9._-]{1,32}")


def _strip_markers(line: str) -> str:
    """Unwrap bold text and drop leading markdown markers one at a time (``> - # x`` → ``x``)."""
    text = _BOLD.sub(r"\1", line.strip())
    while text and text[0] in _MARKERS:
        if span := _LEADING_SPAN.match(text):
            text = span[2] + text[span.end() :]
        else:
            text = text[1:].lstrip()
    return text


def _cap(text: str, cap: int) -> str:
    return text if len(text) <= cap else text[: cap - 1] + ELLIPSIS


def clean_line(line: str) -> str:
    """``line`` without its markdown markers, whitespace collapsed (not redacted, not capped)."""
    return _WHITESPACE.sub(" ", _strip_markers(line)).strip()


def _finish(line: str, cap: int, redactor: Redactor) -> str:
    redacted: str = redactor.redact_json(line)
    home = str(Path.home())
    if home not in ("", "/"):  # the home dir itself, never a sibling sharing its name prefix
        redacted = re.sub(re.escape(home) + r"(?![\w.-])", "~", redacted)
    return _cap(redacted, cap)


def one_line(text: str | None, cap: int, redactor: Redactor) -> str | None:
    """The first line with content after cleaning, redacted and capped; None when there is none."""
    for raw in (text or "").splitlines():
        if line := clean_line(raw):
            return _finish(line, cap, redactor)
    return None


def _last_line(text: str) -> str | None:
    for raw in reversed(text.splitlines()):
        if line := clean_line(raw):
            return line
    return None


def error_summary(error: str | None, redactor: Redactor) -> str | None:
    """A task error's line: a Python traceback's exception line (its last line), else the first."""
    if error is not None and TRACEBACK_HEADER in error:
        line = _last_line(error)
        return None if line is None else _finish(line, ERROR_SUMMARY_CAP, redactor)
    return one_line(error, ERROR_SUMMARY_CAP, redactor)


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def detail_summary(detail: str | None, redactor: Redactor) -> str | None:
    """An attempt detail's line. A detail that is JSON (a pid list, say) is data, not a message:
    None, so raw JSON never reaches reports scope. Prose is kept."""
    if detail is None or _is_json(detail.strip()):
        return None
    return one_line(detail, DETAIL_SUMMARY_CAP, redactor)


def normalize_submitter(value: str | None) -> str | None:
    """Lowercased and trimmed when it matches ``[a-z0-9._-]{1,32}``; None otherwise (a value
    that does not fit is dropped, never mangled into one that does)."""
    if not isinstance(value, str):
        return None
    name = value.strip().lower()
    return name if _SUBMITTER.fullmatch(name) else None


UNKNOWN_SUBMITTER = "unknown"


def submitter_of(explicit: str | None, client_name: str | None) -> str:
    """Who asked: the explicit ``submitted_by``, else the MCP client's ``clientInfo.name``, else
    ``unknown``. A value that fails ``normalize_submitter`` falls through to the next source."""
    return normalize_submitter(explicit) or normalize_submitter(client_name) or UNKNOWN_SUBMITTER
