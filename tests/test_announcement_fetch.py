from datetime import date, datetime, timezone
import io
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import fetch_arxiv as arxiv
from scripts import run_daily
from scripts import summarize_openai as summarizer

NOW = datetime(2026, 12, 1, 5, 35, tzinfo=timezone.utc)
STAMP = "Tue, 01 Dec 2026 00:00:00 -0500"


def rss(*items, stamp=STAMP):
    return ET.fromstring(
        '<rss xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
        f'<channel><pubDate>{stamp}</pubDate><lastBuildDate>{stamp}</lastBuildDate>'
        + "".join(items) + "</channel></rss>")


def item(version="v1"):
    return f"""<item><title>AU Mic ALMA flare</title>
    <guid>oai:arXiv.org:2611.38838{version}</guid>
    <pubDate>{STAMP}</pubDate><category>astro-ph.SR</category>
    <description>arXiv:2611.38838{version} Announce Type: new
    Abstract: Prolonged flare.</description><dc:creator>Glenn White</dc:creator></item>"""


def atom(has_entry=True, updated="2026-12-01T05:20:00Z"):
    entry = """<entry><id>oai:arXiv.org:2611.38838v1</id>
    <title>AU Mic ALMA flare</title><published>2026-12-01T05:00:00Z</published>
    <author><name>Glenn White</name></author><category term="astro-ph.SR"/>
    <summary>arXiv:2611.38838v1 Announce Type: new Abstract: Prolonged flare.</summary>
    </entry>"""
    return ET.fromstring('<feed xmlns="http://www.w3.org/2005/Atom">'
                         f'<updated>{updated}</updated>'
                         + (entry if has_entry else "") + '</feed>')


class AnnouncementTests(unittest.TestCase):
    def test_batches_use_announcement_not_old_submission_date_and_dedup(self):
        # arXiv:2611.38838 was submitted on Nov 28 but announced on Dec 1.
        with patch.object(arxiv, "_request_xml", return_value=rss(item(), item("v2"))) as get:
            papers = arxiv.fetch_papers(["astro-ph.SR", "astro-ph.EP"], now=NOW)
        self.assertEqual([p["id"] for p in papers], ["2611.38838"])
        self.assertEqual(papers[0]["published"], "2026-12-01T05:00:00+00:00")
        self.assertEqual(papers[0]["summary"], "Prolonged flare.")
        get.assert_called_once_with("https://rss.arxiv.org/rss/astro-ph.SR+astro-ph.EP")

    def test_empty_rss_requires_atom_crosscheck(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom()]):
            self.assertEqual(len(arxiv.fetch_papers(["astro-ph.SR"], now=NOW)), 1)

    def test_stale_rss_falls_back_to_fresh_atom(self):
        with patch.object(arxiv, "_request_xml", side_effect=[
            rss(stamp="Mon, 30 Nov 2026 00:00:00 -0500"), atom()
        ]):
            self.assertEqual(len(arxiv.fetch_papers(["astro-ph.SR"], now=NOW)), 1)

    def test_two_fresh_empty_feeds(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom(False)]):
            self.assertEqual(arxiv.fetch_papers(["astro-ph.SR"], now=NOW), [])

    def test_unverified_empty_is_failure_not_zero(self):
        for feeds in ([rss(), RuntimeError("network")], [
            rss(stamp="Mon, 30 Nov 2026 00:00:00 -0500"),
            atom(False, "2026-11-30T05:00:00Z"),
        ]):
            with self.subTest(feeds=feeds), patch.object(arxiv, "_request_xml", side_effect=feeds):
                with self.assertRaisesRegex(RuntimeError, "no report sent"):
                    arxiv.fetch_papers(["astro-ph.SR"], now=NOW)

    def test_atom_search_error_entry_not_parsed_as_empty(self):
        bad = ET.fromstring('<feed xmlns="http://www.w3.org/2005/Atom">'
                            '<entry><title>Error</title></entry></feed>')
        with self.assertRaises(ValueError):
            arxiv._parse_news(bad, "atom", date(2026, 12, 1))

    def test_daily_fetch_only_entry_point_has_no_side_effects(self):
        with patch.object(run_daily, "fetch_papers", return_value=[{"id": "2611.38838"}]), \
             patch.object(run_daily, "_save_text") as save, \
             patch.object(run_daily, "send_digest_email") as mail, \
             patch.object(run_daily, "summarize_papers") as llm:
            self.assertEqual(run_daily.main(["--fetch-only"]), 0)
            save.assert_not_called()
            mail.assert_not_called()
            llm.assert_not_called()

    def test_http_diagnostic_drops_provider_body(self):
        from urllib.error import HTTPError
        with patch("sys.stdin", io.StringIO(
            '{"url":"https://api.example.com","api_key":"key-123","payload":{}}'
        )), patch.object(summarizer.urllib.request, "urlopen", side_effect=HTTPError(
            "", 429, "rate limited", {}, io.BytesIO(
                b'{"error":{"code":"insufficient_quota","message":"do-not-print-this"}}'
            )
        )), patch("sys.stdout", new_callable=io.StringIO) as output:
            summarizer._request_worker()
            self.assertIn("HTTP 429 (insufficient_quota)", output.getvalue())
            self.assertNotIn("do-not-print-this", output.getvalue())


if __name__ == "__main__":
    unittest.main()
