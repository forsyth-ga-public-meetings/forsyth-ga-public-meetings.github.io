"""Canonical board names and document kinds.

One place for the rules that decide what a meeting is called and what its
documents are, so a live fetch and an offline repair of the cache (`foco
reconcile`) can never disagree.
"""

from __future__ import annotations

import re

from .config import Config
from .model import Meeting, _norm, split_body_and_type

_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|"
    "november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
# A date at the very start of a name: "December 8, 2026", "Dec. 8", "12.8.2026",
# "12/08/26". CivicClerk event names are sometimes written this way.
_LEADING_DATE = re.compile(
    rf"^\s*(?:(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?(?:\s+\d{{4}})?"
    rf"|\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2,4}})\b[\s,:-]*",
    re.I,
)
_AGENDA_WORD = re.compile(r"^\s*agenda\b[\s:-]*", re.I)


def looks_like_board_name(name: str) -> bool:
    """False for names that are clearly a document or date, not a board."""
    if not name or not name.strip():
        return False
    if _LEADING_DATE.match(name):
        return False
    return not re.search(r"\bagenda\b", name, re.I)


def strip_date_prefix(name: str) -> str:
    """'December 8, 2026 Agenda BOC' -> 'BOC'. Leaves other names alone."""
    out = _LEADING_DATE.sub("", name or "", count=1)
    out = _AGENDA_WORD.sub("", out, count=1)
    return out.strip(" -–—,:")


def _singular_types(text: str) -> str:
    """CivicClerk categories are plural: 'Board of Commissioners Work Sessions'."""
    return re.sub(r"\b(Session|Meeting)s\b", r"\1", text or "", flags=re.I)


def alias_table(cfg: Config) -> dict[str, str]:
    """Normalised variant -> canonical name, from config/sources.toml."""
    table: dict[str, str] = {}
    for entry in cfg.sources.get("bodies", {}).get("aliases", []):
        canonical = entry["canonical"]
        table[_norm(canonical)] = canonical
        for v in entry.get("variants", []):
            key = _norm(v)
            if key in table and table[key] != canonical:
                raise ValueError(
                    f"config: body alias {v!r} maps to both {table[key]!r} "
                    f"and {canonical!r}"
                )
            table[key] = canonical
    return table


def canonical_body(name: str, cfg: Config) -> str:
    """Exact (case- and spacing-insensitive) alias lookup. Never fuzzy."""
    return alias_table(cfg).get(_norm(name), name)


def civicclerk_body_and_type(
    event_name: str | None, category_name: str | None
) -> tuple[str, str | None]:
    """Body and meeting type for a CivicClerk event.

    The event name is usually "Board of Commissioners Work Session", but is
    sometimes a document-style title such as "December 8, 2026 Agenda BOC Work
    Session". When the body part does not look like a board name, the event's
    category ("Board of Commissioners Work Sessions") is used instead; with no
    category, the date and the word "Agenda" are stripped and the remainder
    goes through the alias table later.
    """
    name = (event_name or "").strip() or (category_name or "").strip()
    body, mtype = split_body_and_type(name)
    if looks_like_board_name(body):
        return body, mtype

    if category_name:
        # As written first, then singularised; take the first that yields a
        # recognised meeting type so the type is stripped from the body.
        for cand in (category_name, _singular_types(category_name)):
            cbody, ctype = split_body_and_type(cand)
            if ctype and looks_like_board_name(cbody):
                return cbody, mtype or ctype
        if looks_like_board_name(category_name):
            return category_name.strip(), mtype

    stripped = strip_date_prefix(body)
    return (stripped or body), mtype


# ---------------------------------------------------------------------------
# document kinds
# ---------------------------------------------------------------------------

def classify_county_document(url: str, label: str) -> str:
    """Document kind for a forsythco.com link, from its label and URL.

    A file named as both an agenda and a summary (the Zoning Board of Appeals'
    "Agenda_Summary" files, or "Public-Hearing-Agenda-...-summary") is kept as
    an agenda: it is published before the meeting and is the only agenda those
    boards post. Calling it a summary would tell a briefing that outcomes are
    known when they are not.
    """
    low = f"{label} {url}".lower()
    if "packet" in low:
        return "packet"
    if "notice" in low:
        return "notice"
    if "minute" in low:
        return "minutes"
    if "agenda" in low:
        return "agenda"
    if "summary" in low:
        return "summary"
    return "other"


def normalize_meeting(m: Meeting, cfg: Config) -> Meeting:
    """Apply canonical naming and document kinds. Idempotent."""
    if m.body_as_published is None:
        m.body_as_published = m.body
    if not looks_like_board_name(m.body):
        # Cached records made before the CivicClerk fix carry names like
        # "December 8, 2026 Agenda BOC".
        m.body = strip_date_prefix(m.body) or m.body
    m.body = canonical_body(m.body, cfg)

    for d in m.documents:
        if d.source == "county" and d.kind not in ("portal",):
            d.kind = classify_county_document(d.url, d.label)
        elif d.kind == "transcript":
            # Older caches labelled CivicClerk's plain-text agenda "transcript",
            # which in a council context means a verbatim record of the meeting.
            low = d.label.lower()
            d.kind = "minutes" if "minute" in low else "agenda"
            d.content_type = d.content_type or "text/plain"
    return m
