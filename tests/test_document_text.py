"""Text extraction for county summaries, minutes and notices, and the
summary/minutes/notice flags that briefings rely on.

No network: a fake session serves small generated PDFs.
"""

from __future__ import annotations

import json

import pytest
from pdfmaker import make_pdf

from foco import cache, cli, pdftext, render
from foco.config import Config, load_config
from foco.model import Document, Meeting

SUMMARY_URL = "https://www.forsythco.com/app/uploads/2026/07/Summary-12.8.2026-Work-Session-UA.pdf"
NOTICE_URL = "https://www.forsythco.com/app/uploads/2026/07/Public-Notice-12.8.2026-UA.pdf"
CC_URL = "https://forsythcoga.api.civicclerk.com/v1/Meetings/GetMeetingFileStream(fileId=1,plainText=false)"


class FakeResp:
    def __init__(self, status, content=b"", headers=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}


class FakeSession:
    def __init__(self, files):
        self.files = files
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, headers=None, **_):
        self.calls.append((url, dict(headers or {})))
        if headers and headers.get("If-None-Match") == "v1" and url in self.files:
            return FakeResp(304)
        if url not in self.files:
            return FakeResp(404)
        return FakeResp(200, self.files[url], {"ETag": "v1"})


@pytest.fixture
def cfg():
    return load_config()


def _meeting(date="2026-12-08", docs=None):
    return Meeting(
        slug=f"{date}-board-of-commissioners-work-session-meeting",
        body="Board of Commissioners", meeting_type="Work Session Meeting",
        title="BOC Work Session", date=date, start_time="14:00",
        start_iso=f"{date}T14:00:00-05:00", location=None, sources=["county"],
        county_meeting_id=17579,
        documents=docs if docs is not None else [
            Document(label="Summary PDF", url=SUMMARY_URL, kind="summary", source="county"),
            Document(label="Public Notice PDF", url=NOTICE_URL, kind="notice", source="county"),
        ],
    )


FILES = {
    SUMMARY_URL: make_pdf(["SUMMARY OF ACTIONS", "1. Approved 5-0"]),
    NOTICE_URL: make_pdf(["PUBLIC NOTICE", "Work session December 8"]),
    CC_URL: make_pdf(["CivicClerk agenda"]),
}


# ---------------------------------------------------------------------------
# flags
# ---------------------------------------------------------------------------

def test_flags_present_in_json():
    d = _meeting().to_dict()
    assert d["summary_posted"] is True
    assert d["notice_posted"] is True
    assert d["minutes_posted"] is False
    # Derived, not stored: a reload must not choke on them.
    assert Meeting.from_dict(d).summary_posted is True


def test_meeting_without_summary_or_minutes_says_votes_unconfirmed(cfg):
    m = _meeting(docs=[])
    d = m.to_dict()
    assert d["summary_posted"] is False and d["minutes_posted"] is False
    assert "unconfirmed" in d["outcome_note"]
    html = render.render_meeting(m, cfg)
    assert "unconfirmed" in html
    assert "Summary posted: no" in html


def test_minutes_count_as_a_record():
    m = _meeting(docs=[Document(label="Minutes", url="https://x/m.pdf",
                                kind="minutes", source="county")])
    assert m.minutes_posted and "unconfirmed" not in m.outcome_note


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def test_extracts_summary_and_notice_with_header(cfg, tmp_path):
    m = _meeting()
    n = pdftext.extract_documents([m], FakeSession(FILES), cfg, tmp_path,
                                  today="2026-12-15")
    assert n == 2
    summary = m.documents[0]
    assert summary.text_file and summary.text_file.startswith("summary-")
    assert summary.text_extracted_at == "2026-12-15"
    text = pdftext.text_store_path(tmp_path, SUMMARY_URL).read_text("utf-8")
    first = text.splitlines()[0]
    assert first == f"UNOFFICIAL TEXT EXTRACTION of {SUMMARY_URL}, extracted 2026-12-15."
    assert "NOT authoritative" in text
    assert "Approved 5-0" in text


def test_civicclerk_and_agenda_documents_are_not_extracted(cfg, tmp_path):
    m = _meeting(docs=[
        Document(label="Agenda", url=CC_URL, kind="minutes", source="civicclerk"),
        Document(label="Agenda PDF", url=SUMMARY_URL, kind="agenda", source="county"),
    ])
    sess = FakeSession(FILES)
    assert pdftext.extract_documents([m], sess, cfg, tmp_path, today="2026-12-15") == 0
    assert sess.calls == []


def test_unchanged_pdf_keeps_original_extraction_date(cfg, tmp_path):
    sess = FakeSession(FILES)
    pdftext.extract_documents([_meeting()], sess, cfg, tmp_path, today="2026-12-15")
    m = _meeting()
    written = pdftext.extract_documents([m], sess, cfg, tmp_path, today="2026-12-16")
    assert written == 0
    assert m.documents[0].text_extracted_at == "2026-12-15"
    # The second request was conditional.
    assert sess.calls[-1][1].get("If-None-Match") == "v1"


def test_settled_documents_are_not_revalidated(cfg, tmp_path):
    pdftext.extract_documents([_meeting()], FakeSession(FILES), cfg, tmp_path,
                              today="2026-12-15")
    sess = FakeSession(FILES)
    m = _meeting()
    pdftext.extract_documents([m], sess, cfg, tmp_path, today="2027-03-01")
    assert sess.calls == []
    assert m.documents[0].text_file  # still linked


def test_text_is_capped(cfg, tmp_path):
    small = Config(sources={**cfg.sources, "documents": {
        **cfg.sources["documents"], "max_text_chars": 20}}, topics=cfg.topics)
    m = _meeting()
    pdftext.extract_documents([m], FakeSession(FILES), small, tmp_path,
                              today="2026-12-15")
    assert m.documents[0].text_truncated is True
    text = pdftext.text_store_path(tmp_path, SUMMARY_URL).read_text("utf-8")
    assert "[Truncated at 20 characters." in text
    assert SUMMARY_URL in text.splitlines()[-1]


def test_pdf_without_text_layer_publishes_nothing(cfg, tmp_path):
    m = _meeting()
    files = {SUMMARY_URL: make_pdf([]), NOTICE_URL: make_pdf([])}
    assert pdftext.extract_documents([m], FakeSession(files), cfg, tmp_path,
                                     today="2026-12-15") == 0
    assert all(d.text_file is None for d in m.documents)


# ---------------------------------------------------------------------------
# build output
# ---------------------------------------------------------------------------

def test_build_publishes_text_flags_and_redirects(cfg, tmp_path):
    data, out = tmp_path / "data", tmp_path / "site"
    m = _meeting()
    pdftext.extract_documents([m], FakeSession(FILES), cfg, data, today="2026-12-15")
    other = _meeting(date="2026-12-09", docs=[
        Document(label="Summary PDF", url="https://x/never-extracted.pdf",
                 kind="summary", source="county", text_file="summary-deadbeef.txt")])
    cache.save([m, other], data)
    cache.save_redirects(data, {"2026-12-08-old-slug": m.slug})

    assert cli.main(["--data-dir", str(data), "build", "--out", str(out),
                     "--site-base", "https://example.test"]) == 0

    page = out / "meetings" / m.slug
    txt = page / m.documents[0].text_file
    assert txt.exists()
    assert txt.read_text("utf-8").startswith("UNOFFICIAL TEXT EXTRACTION of ")
    j = json.loads((page / "index.json").read_text("utf-8"))
    assert j["summary_posted"] is True and j["minutes_posted"] is False
    assert j["documents"][0]["text_file"] == m.documents[0].text_file
    html = (page / "index.html").read_text("utf-8")
    assert f'href="./{m.documents[0].text_file}"' in html
    assert f'href="{SUMMARY_URL}"' in html  # the county original stays linked

    # A text file we do not hold is never linked.
    other_j = json.loads((out / "meetings" / other.slug / "index.json").read_text("utf-8"))
    assert other_j["documents"][0]["text_file"] is None

    redirect = (out / "meetings" / "2026-12-08-old-slug" / "index.html").read_text("utf-8")
    assert f"url=../{m.slug}/" in redirect
    assert "<script" not in redirect
    sitemap = (out / "sitemap.xml").read_text("utf-8")
    assert "old-slug" not in sitemap
