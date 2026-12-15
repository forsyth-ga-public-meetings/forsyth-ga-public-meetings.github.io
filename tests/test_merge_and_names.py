"""Board naming, cross-source merging and slug permanence.

Regression cover for the Dec 8 2026 Board of Commissioners work session, which
was published twice because CivicClerk's eventName for it was the agenda's
title ("December 8, 2026 Agenda BOC Work Session") rather than a board name.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from foco import cache, civicclerk, sitegen
from foco.config import Config, load_config
from foco.model import Document, Meeting
from foco.normalize import (
    alias_table,
    canonical_body,
    civicclerk_body_and_type,
    classify_county_document,
    looks_like_board_name,
    normalize_meeting,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def cfg():
    return load_config()


@pytest.fixture(scope="module")
def events():
    return json.loads((FIXTURES / "civicclerk_events.json").read_text("utf-8"))["value"]


@pytest.fixture(scope="module")
def agenda():
    return json.loads((FIXTURES / "civicclerk_agenda_389.json").read_text("utf-8"))


def _county(body, mtype, date, time, county_id, docs=(), items=None, title=None):
    return Meeting(
        slug="", body=body, meeting_type=mtype,
        title=title or f"{body} {mtype}", date=date, start_time=time,
        start_iso=f"{date}T{time}:00-05:00", location="BOC Building",
        sources=["county"], county_meeting_id=county_id,
        documents=list(docs), items=items or [],
    )


def _date_prefixed_event(events):
    """Event 434 as CivicClerk served Dec 8: eventName set to the agenda title."""
    ev = copy.deepcopy(next(e for e in events if e["id"] == 434))
    ev["eventName"] = ev["agendaName"]  # "August 11, 2026 Agenda BOC Work Session"
    return ev


# ---------------------------------------------------------------------------
# body derivation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "December 8, 2026 Agenda BOC",
    "Dec. 8 2026 Agenda BOC",
    "12.8.2026 Agenda BOC",
    "Agenda BOC",
])
def test_date_or_agenda_names_are_not_board_names(name):
    assert not looks_like_board_name(name)


@pytest.mark.parametrize("name", [
    "Board of Commissioners", "Zoning Board of Appeals", "TriPartite Meeting",
    "Cumming Development Authority",
])
def test_real_board_names_pass(name):
    assert looks_like_board_name(name)


def test_date_prefixed_event_name_falls_back_to_category():
    body, mtype = civicclerk_body_and_type(
        "December 8, 2026 Agenda BOC Work Session",
        "Board of Commissioners Work Sessions",
    )
    assert (body, mtype) == ("Board of Commissioners", "Work Session")


def test_plural_regular_meeting_category_splits():
    body, mtype = civicclerk_body_and_type(
        "December 17, 2026 Agenda BOC Regular Meeting / Public Hearings",
        "Board of Commissioners Regular Meetings/Public Hearings",
    )
    assert body == "Board of Commissioners"
    assert mtype == "Regular Meeting / Public Hearings"


def test_category_that_is_only_a_board_name():
    assert civicclerk_body_and_type(
        "December 8, 2026 Agenda BOC Work Session", "Board of Commissioners"
    ) == ("Board of Commissioners", "Work Session")


def test_without_category_the_date_is_stripped_and_alias_applies(cfg):
    body, mtype = civicclerk_body_and_type(
        "December 8, 2026 Agenda BOC Work Session", None)
    assert (body, mtype) == ("BOC", "Work Session")
    assert canonical_body(body, cfg) == "Board of Commissioners"


def test_normal_event_name_is_untouched():
    assert civicclerk_body_and_type(
        "Board of Commissioners Regular Meeting",
        "Board of Commissioners Regular Meetings/Public Hearings",
    ) == ("Board of Commissioners", "Regular Meeting")


def test_build_meeting_uses_category_for_date_prefixed_event(events, cfg):
    m = civicclerk.build_meeting(_date_prefixed_event(events), None, cfg)
    assert m.body == "Board of Commissioners"
    assert m.meeting_type == "Work Session"
    # The source's own wording is kept as the title.
    assert m.title.startswith("August 11, 2026 Agenda BOC")


# ---------------------------------------------------------------------------
# merging
# ---------------------------------------------------------------------------

def test_date_prefixed_event_merges_with_county_listing(events, agenda, cfg):
    cc = civicclerk.build_meeting(_date_prefixed_event(events), agenda, cfg)
    shared = cc.documents[1].url  # same file linked from both sources
    county_docs = [
        Document(label="Summary PDF", url="https://www.forsythco.com/app/uploads/x/Summary-8.11.pdf",
                 kind="summary", source="county"),
        Document(label="Agenda PDF", url=shared, kind="agenda", source="county"),
    ]
    from foco.model import AgendaItem
    flat = [AgendaItem(number=str(i), outline_path=str(i), title=f"flat {i}")
            for i in range(1, 10)]
    county = _county("Board of Commissioners", "Work Session Meeting",
                     "2026-08-11", "14:00", 17579, county_docs, flat)
    county.agenda_derived_from_pdf = True

    merged = cache.merge([county], [cc])

    assert len(merged) == 1
    m = merged[0]
    assert m.sources == ["civicclerk", "county"]
    # Structured CivicClerk items win over the flattened PDF ones.
    assert len(list(m.all_items())) == len(list(cc.all_items())) > 9
    assert m.agenda_derived_from_pdf is False
    urls = [d.url for d in m.documents]
    assert len(urls) == len(set(urls)), "documents must be de-duplicated by URL"
    assert set(urls) == {d.url for d in county_docs} | {d.url for d in cc.documents}


def test_normal_event_name_still_merges(events, agenda, cfg):
    """The Dec 17 shape: a normal eventName joined before the fix and must still."""
    ev = next(e for e in events if e["id"] == 455)
    cc = civicclerk.build_meeting(ev, agenda, cfg)
    county = _county("Board of Commissioners", "Regular Meeting / Public Hearings",
                     "2026-08-06", "17:00", 17580)
    merged = cache.merge([county], [cc])
    assert len(merged) == 1
    assert merged[0].civicclerk_event_id == 455


def test_merge_does_not_join_a_second_event_into_a_joined_record():
    a = _county("Board of Commissioners", "Work Session", "2026-08-11", "14:00", 1)
    a.civicclerk_event_id = 434
    a.sources = ["civicclerk", "county"]
    b = _county("Board of Commissioners", "Work Session", "2026-08-11", "14:00", None)
    b.sources, b.county_meeting_id, b.civicclerk_event_id = ["civicclerk"], None, 999
    assert len(cache.merge([a], [b])) == 2


# ---------------------------------------------------------------------------
# slugs, redirects and the archive
# ---------------------------------------------------------------------------

COUNTY_SLUG = "2026-12-08-board-of-commissioners-work-session-meeting"
CC_SLUG = "2026-12-08-december-8-2026-agenda-boc-work-session"


def _cached_pair():
    """The two records as they sat in data/meetings.json before the fix."""
    from foco.model import AgendaItem
    county = _county("Board of Commissioners", "Work Session Meeting",
                     "2026-12-08", "14:00", 17579, [
                         Document(label="Summary PDF", kind="other", source="county",
                                  url="https://www.forsythco.com/app/uploads/2026/07/Summary-12.8.2026-Work-Session-UA.pdf"),
                         Document(label="Agenda PDF", kind="agenda", source="county",
                                  url="https://www.forsythco.com/app/uploads/2026/07/Agenda-12.8.2026-Work-Session-UA.pdf"),
                     ],
                     [AgendaItem(number=str(i), outline_path=str(i), title=f"flat {i}")
                      for i in range(1, 10)])
    county.slug = COUNTY_SLUG
    county.agenda_derived_from_pdf = True
    parent = AgendaItem(number="I", outline_path="I", title="Section",
                        children=[AgendaItem(number=str(i), outline_path=f"I.{i}",
                                             title=f"structured {i}")
                                  for i in range(1, 60)])
    cc = Meeting(
        slug=CC_SLUG, body="December 8, 2026 Agenda BOC", meeting_type="Work Session",
        title="December 8, 2026 Agenda BOC Work Session", date="2026-12-08",
        start_time="14:00", start_iso="2026-12-08T14:00:00-05:00", location=None,
        sources=["civicclerk"], civicclerk_event_id=470, civicclerk_agenda_id=5460,
        items=[parent],
        documents=[Document(
            label="Agenda 12.8.2026 Work Session (plain text)", kind="transcript",
            source="civicclerk", content_type="text/plain",
            url="https://forsythcoga.api.civicclerk.com/v1/Meetings/GetMeetingFileStream(fileId=5460,plainText=true)")],
    )
    ledger = {"county:17579:2026-12-08": COUNTY_SLUG, "cc:470": CC_SLUG}
    return county, cc, ledger


def test_reconcile_merges_the_cached_dec_8_pair(cfg):
    county, cc, ledger = _cached_pair()
    redirects: dict[str, str] = {}
    out = cache.reconcile([county, cc], cfg, ledger, redirects)

    assert len(out) == 1
    m = out[0]
    # The older (county) slug survives; the CivicClerk one redirects to it.
    assert m.slug == COUNTY_SLUG
    assert redirects == {CC_SLUG: COUNTY_SLUG}
    assert ledger["cc:470"] == COUNTY_SLUG
    assert m.body == "Board of Commissioners"
    assert len(list(m.all_items())) == 60
    assert m.agenda_derived_from_pdf is False
    kinds = {d.url.rsplit("/", 1)[-1]: d.kind for d in m.documents}
    assert kinds["Summary-12.8.2026-Work-Session-UA.pdf"] == "summary"
    assert "transcript" not in kinds.values()


def test_reconcile_is_idempotent(cfg):
    county, cc, ledger = _cached_pair()
    redirects: dict[str, str] = {}
    once = cache.reconcile([county, cc], cfg, ledger, redirects)
    hashes = [m.content_hash for m in once]
    twice = cache.reconcile(
        [Meeting.from_dict(m.to_dict()) for m in once], cfg, ledger, redirects)
    assert [m.slug for m in twice] == [m.slug for m in once]
    assert [m.content_hash for m in twice] == hashes
    assert redirects == {CC_SLUG: COUNTY_SLUG}


def test_archive_drops_retired_slug():
    county, cc, _ = _cached_pair()
    fresh = copy.deepcopy(county)
    kept = cache.archive([county, cc], [fresh], retired={CC_SLUG})
    assert [m.slug for m in kept] == [COUNTY_SLUG]


def test_retired_slug_is_never_reassigned():
    m = _county("Board of Commissioners", "Work Session", "2026-12-08", "14:00", None)
    m.title = "December 8, 2026 Agenda BOC Work Session"
    m.body = "December 8, 2026 Agenda BOC"
    m.county_meeting_id = None
    cache.assign_slugs([m], {}, {CC_SLUG: COUNTY_SLUG})
    # Would have been CC_SLUG itself without the redirect guard.
    assert m.slug != CC_SLUG


def test_redirect_chains_stay_flat():
    ledger = {"county:1:2026-01-01": "a", "cc:9": "b"}
    redirects = {"z": "b"}
    m = _county("X Board", "Meeting", "2026-01-01", "10:00", 1)
    m.civicclerk_event_id = 9
    cache.assign_slugs([m], ledger, redirects)
    assert redirects == {"b": "a", "z": "a"}


# ---------------------------------------------------------------------------
# aliases
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant, canonical", [
    ("Parks & Rec Advisory Board", "Parks & Recreation Advisory Board"),
    ("Parks & Recreation Board", "Parks & Recreation Advisory Board"),
    ("Parks  &  Recreation Advisory Board", "Parks & Recreation Advisory Board"),
    ("Water and Sewerage Authority", "Water & Sewerage Authority"),
    ("water & sewerage authority", "Water & Sewerage Authority"),
    ("Board of Voter Registrations & Election Public Notice of Risk Limiting Audit",
     "Board of Voter Registrations & Elections"),
    ("BOC", "Board of Commissioners"),
])
def test_aliases_map_to_canonical(cfg, variant, canonical):
    assert canonical_body(variant, cfg) == canonical


def test_development_authorities_are_not_merged(cfg):
    """Forsyth County's and the City of Cumming's are different bodies."""
    assert canonical_body("Development Authority", cfg) == "Development Authority"
    assert canonical_body("Cumming Development Authority", cfg) == \
        "Cumming Development Authority"
    county = _county("Development Authority", "Regular Meeting", "2026-12-17",
                     "08:00", 1)
    city = Meeting(slug="", body="Cumming Development Authority", meeting_type=None,
                   title="Cumming Development Authority", date="2026-12-17",
                   start_time=None, start_iso=None, location=None, sources=["cumming"])
    ms = [normalize_meeting(county, cfg), normalize_meeting(city, cfg)]
    cache.assign_slugs(ms, {})
    assert ms[0].slug != ms[1].slug
    assert {m.body for m in ms} == {"Development Authority",
                                    "Cumming Development Authority"}


def test_alias_matching_is_exact_not_substring(cfg):
    assert canonical_body("Parks & Recreation Board Subcommittee", cfg) == \
        "Parks & Recreation Board Subcommittee"


def test_conflicting_alias_config_fails_loudly(cfg):
    bad = Config(sources={**cfg.sources, "bodies": {"aliases": [
        {"canonical": "A Board", "variants": ["X"]},
        {"canonical": "B Board", "variants": ["X"]},
    ]}}, topics=cfg.topics)
    with pytest.raises(ValueError):
        alias_table(bad)


def test_original_name_is_kept_for_provenance(cfg):
    m = _county("Parks & Rec Advisory Board", "Meeting", "2027-01-06", "18:00", 5)
    normalize_meeting(m, cfg)
    normalize_meeting(m, cfg)  # idempotent: provenance not overwritten
    assert m.body == "Parks & Recreation Advisory Board"
    assert m.body_as_published == "Parks & Rec Advisory Board"
    assert m.to_dict()["body_as_published"] == "Parks & Rec Advisory Board"


def test_alias_never_changes_an_existing_slug(cfg):
    m = _county("Parks & Rec Advisory Board", "Meeting", "2027-01-06", "18:00", 5)
    ledger = {"county:5:2027-01-06": "2027-01-06-parks-rec-advisory-board-meeting"}
    normalize_meeting(m, cfg)
    cache.assign_slugs([m], ledger)
    assert m.slug == "2027-01-06-parks-rec-advisory-board-meeting"


def test_new_slugs_use_canonical_name(cfg):
    m = _county("Parks & Rec Advisory Board", "Meeting", "2027-03-03", "18:00", 6)
    normalize_meeting(m, cfg)
    cache.assign_slugs([m], {})
    assert m.slug == "2027-03-03-parks-recreation-advisory-board-meeting"


def test_board_lists_have_no_variant_duplicates(cfg):
    names = ["Parks & Rec Advisory Board", "Parks & Recreation Advisory Board",
             "Parks & Recreation Board", "Water & Sewerage Authority",
             "Water and Sewerage Authority", "Development Authority",
             "Cumming Development Authority"]
    ms = [normalize_meeting(_county(n, "Meeting", f"2026-10-{i + 10:02d}", "10:00", i),
                            cfg) for i, n in enumerate(names)]
    cache.assign_slugs(ms, {})
    llms = sitegen.render_llms_txt(ms, cfg, site_base="https://example.test")
    boards = [ln[2:] for ln in llms.split("## Boards covered", 1)[1]
              .split("##", 1)[0].splitlines() if ln.startswith("- ")]
    assert boards == sorted({"Parks & Recreation Advisory Board",
                             "Water & Sewerage Authority", "Development Authority",
                             "Cumming Development Authority"})
    index = sitegen.render_index(ms, cfg, site_base="https://example.test")
    assert "Parks &amp; Rec Advisory Board" not in index
    assert "Water and Sewerage Authority" not in index


# ---------------------------------------------------------------------------
# county document kinds
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label, url, kind", [
    ("Summary PDF", "https://www.forsythco.com/app/uploads/2026/07/Summary-12.8.2026-Work-Session-UA.pdf", "summary"),
    ("November 12 Summary", "https://www.forsythco.com/app/uploads/2026/10/11.12.2026-Parks-Recreation-Board-Summary-UA.pdf", "summary"),
    # Published before the meeting as the board's only agenda: stays an agenda.
    ("Summary PDF", "https://www.forsythco.com/app/uploads/2026/06/ZBA_Work_Session_Agenda_Summary_070726.pdf", "agenda"),
    ("Meeting Agenda", "https://www.forsythco.com/app/uploads/2026/06/Public-Hearing-Agenda-6.23.26-summary.pdf", "agenda"),
    ("Public Notice PDF", "https://www.forsythco.com/app/uploads/2026/07/Public-Notice-12.8.2026-UA.pdf", "notice"),
    ("Official Minutes", "https://www.forsythco.com/app/uploads/2026/07/Official_Minutes_7.9.2026-web-UA.pdf", "minutes"),
    ("Agenda PDF", "https://www.forsythco.com/app/uploads/2026/07/Agenda-12.17.2026-UA.pdf", "agenda"),
])
def test_county_document_kinds(label, url, kind):
    assert classify_county_document(url, label) == kind
