from datetime import date, datetime, timezone
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
import xml.etree.ElementTree as ET

from astroreport import arxiv_client as arxiv
from astroreport.models import Paper

NOW = datetime(2026, 12, 1, 5, 35, tzinfo=timezone.utc)
STAMP = "Tue, 01 Dec 2026 00:00:00 -0500"


def rss(*items, stamp=STAMP):
    return ET.fromstring(
        '<rss xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" version="2.0">'
        f"<channel><pubDate>{stamp}</pubDate><lastBuildDate>{stamp}</lastBuildDate>"
        + "".join(items)
        + "</channel></rss>"
    )


def rss_item(
    paper_id="2611.38838",
    version="v1",
    announce_type="new",
    creator="Glenn White (Open University, UK), L\\'ena Jlassi",
    comment="",
):
    comment_xml = f"<arxiv:comment>{comment}</arxiv:comment>" if comment else ""
    return f"""<item><title>AU Mic ALMA flare</title>
    <guid>oai:arXiv.org:{paper_id}{version}</guid>
    <pubDate>{STAMP}</pubDate><category>astro-ph.SR</category>
    <arxiv:announce_type>{announce_type}</arxiv:announce_type>
    {comment_xml}
    <description>arXiv:{paper_id}{version} Announce Type: {announce_type}
    Abstract: Prolonged flare.</description>
    <dc:creator>{creator}</dc:creator></item>"""


def atom_news(has_entry=True, updated="2026-12-01T05:20:00Z", announce_type="new"):
    entry = f"""<entry><id>oai:arXiv.org:2611.38838v1</id>
    <title>AU Mic ALMA flare</title><published>2026-12-01T05:00:00Z</published>
    <author><name>Glenn White</name></author><category term="astro-ph.SR"/>
    <summary>arXiv:2611.38838v1 Announce Type: {announce_type} Abstract: Prolonged flare.</summary>
    </entry>"""
    return ET.fromstring(
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        f"<updated>{updated}</updated>"
        + (entry if has_entry else "")
        + "</feed>"
    )


def atom_api_enrichment():
    return ET.fromstring(
        """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
        <entry>
            <id>http://arxiv.org/abs/2611.38838v1</id>
            <title>AU Mic ALMA flare</title>
            <summary>Prolonged flare.</summary>
            <published>2026-11-28T10:00:00Z</published>
            <author><name>Glenn White</name><arxiv:affiliation>Open University</arxiv:affiliation></author>
            <author><name>L\\'ena Jlassi</name></author>
            <arxiv:comment>  14 pages, 6 figures; accepted by A&amp;A </arxiv:comment>
            <arxiv:journal_ref>A&amp;A 2026</arxiv:journal_ref>
            <arxiv:primary_category term="astro-ph.SR"/>
            <category term="astro-ph.SR"/>
        </entry>
        </feed>"""
    )


class ArxivClientTests(unittest.TestCase):
    def test_rate_limit_respects_retry_after_without_blocking_later_checks(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"<rss/>"
        for wait in (12, 600):
            error = HTTPError("url", 429, "rate limited", {"Retry-After": str(wait)}, None)
            with self.subTest(wait=wait), patch.object(arxiv.time, "sleep") as sleep, \
                 patch.object(arxiv.urllib.request, "urlopen", side_effect=[error, response]) as request:
                if wait == 12:
                    self.assertEqual(arxiv._request_xml(arxiv.ARXIV_API).tag, "rss")
                    sleep.assert_called_once_with(12)
                else:
                    with self.assertRaises(RuntimeError):
                        arxiv._request_xml(arxiv.ARXIV_API)
                    sleep.assert_not_called()
                    request.assert_called_once()

    def test_batches_dedup_and_filter_replace_by_default(self):
        feed = rss(
            rss_item("2611.38838", "v1", "new"),
            rss_item("2611.38838", "v2", "new"),
            rss_item("2509.18677", "v3", "replace"),
            rss_item("2608.27400", "v2", "replace-cross"),
        )
        with patch.object(arxiv, "_request_xml", side_effect=[feed, atom_api_enrichment()]) as req:
            res = arxiv.fetch_announcement_papers(
                ["astro-ph.SR", "astro-ph.EP"], now=NOW, include_replace=False, enrich_metadata=True
            )
        self.assertEqual([p.id for p in res.papers], ["2611.38838"])
        self.assertEqual(res.raw_count, 3)
        self.assertEqual(res.filtered_replace_count, 2)
        self.assertEqual(res.papers[0].comments, "14 pages, 6 figures; accepted by A&A")
        self.assertEqual(res.papers[0].journal_ref, "A&A 2026")
        self.assertEqual(res.papers[0].authors, ["Glenn White", "Léna Jlassi"])
        self.assertEqual(res.papers[0].first_author_affiliation, "Open University, UK")
        self.assertEqual(req.call_count, 2)

    def test_include_replace_keeps_revisions(self):
        feed = rss(rss_item("2611.38838", "v1", "new"), rss_item("2509.18677", "v3", "replace"))
        with patch.object(arxiv, "_request_xml", return_value=feed):
            res = arxiv.fetch_announcement_papers(
                ["astro-ph.SR"], now=NOW, include_replace=True, enrich_metadata=False
            )
        self.assertEqual([p.id for p in res.papers], ["2611.38838", "2509.18677"])
        self.assertEqual(res.filtered_replace_count, 0)

    def test_only_revisions_checked_against_atom_and_listing(self):
        feed = rss(rss_item("2509.18677", "v3", "replace"))
        revision = Paper("2509.18677", "T", "S", announce_type="replace")
        with patch.object(arxiv, "_request_xml", side_effect=[feed, atom_news(announce_type="replace")]), \
             patch.object(arxiv, "_fetch_listings", return_value=[revision]) as listing:
            res = arxiv.fetch_announcement_papers(
                ["astro-ph.SR"], now=NOW, include_replace=False, enrich_metadata=False
            )
        listing.assert_called_once_with(["astro-ph.SR"], NOW.date())
        self.assertEqual(res.papers, [])
        self.assertEqual(res.raw_count, 1)
        self.assertEqual(res.filtered_replace_count, 1)

    def test_only_revisions_in_rss_recovered_by_atom(self):
        feed = rss(rss_item(announce_type="replace"))
        with patch.object(arxiv, "_request_xml", side_effect=[feed, atom_news()]), \
             patch.object(arxiv, "_fetch_listings") as listing:
            res = arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)
        self.assertEqual(res.source, "atom")
        self.assertEqual([p.id for p in res.papers], ["2611.38838"])
        listing.assert_not_called()

    def test_enrichment_failure_degrades_gracefully(self):
        feed = rss(rss_item("2611.38838", "v1", "new", comment="8 pages"))
        with patch.object(arxiv, "_request_xml", side_effect=[feed, RuntimeError("API 503")]):
            res = arxiv.fetch_announcement_papers(
                ["astro-ph.SR"], now=NOW, enrich_metadata=True
            )
        self.assertEqual(len(res.papers), 1)
        self.assertEqual(res.papers[0].comments, "8 pages")
        self.assertEqual(res.papers[0].authors, ["Glenn White", "Léna Jlassi"])
        self.assertEqual(res.papers[0].first_author_affiliation, "Open University, UK")

    def test_empty_rss_requires_atom_crosscheck(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom_news()]):
            res = arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)
        self.assertEqual(len(res.papers), 1)

    def test_stale_rss_falls_back_to_fresh_atom(self):
        with patch.object(
            arxiv,
            "_request_xml",
            side_effect=[rss(stamp="Mon, 30 Nov 2026 00:00:00 -0500"), atom_news()],
        ):
            res = arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)
        self.assertEqual(len(res.papers), 1)

    def test_two_fresh_empty_feeds_still_require_listings(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom_news(False)]), \
             patch.object(arxiv, "_fetch_listings", return_value=[]) as listing:
            res = arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)
        listing.assert_called_once()
        self.assertEqual(res.source, "list")
        self.assertEqual(res.papers, [])

    def test_empty_feeds_recovered_per_category_with_cross_list_dedup_and_enrichment(self):
        cross = Paper("2611.38838", "T", "S", announce_type="cross")
        original = Paper("2611.38838", "T", "S", announce_type="new")
        revision = Paper("2509.18677", "T", "S", announce_type="replace-cross")
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom_news(False), atom_api_enrichment()]), \
             patch.object(arxiv, "_request_bytes", return_value=b"<html/>"), \
             patch.object(arxiv, "parse_listing", side_effect=[[cross, revision], [original]]) as listing, \
             patch.object(arxiv.time, "sleep"):
            res = arxiv.fetch_announcement_papers(["astro-ph.EP", "astro-ph.SR", "astro-ph.EP"], now=NOW)
        self.assertEqual([c.args[1] for c in listing.call_args_list], ["astro-ph.EP", "astro-ph.SR"])
        self.assertEqual(res.source, "list")
        self.assertEqual(res.raw_count, 2)
        self.assertEqual(res.filtered_replace_count, 1)
        self.assertEqual(res.papers, [original])
        self.assertEqual(res.enriched_count, 1)
        self.assertIn("accepted", original.comments)

    def test_partial_listing_is_not_delivered(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom_news(False)]), \
             patch.object(arxiv, "_request_bytes", return_value=b"<html/>"), \
             patch.object(arxiv, "parse_listing", side_effect=[[Paper("2611.38838", "T", "S")], ValueError("stale")]), \
             patch.object(arxiv.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "stale"):
                arxiv.fetch_announcement_papers(["astro-ph.EP", "astro-ph.SR"], now=NOW)

    def test_unverified_empty_raises_runtime_error(self):
        for feeds in (
            [rss(), RuntimeError("network")],
            [rss(stamp="Mon, 30 Nov 2026 00:00:00 -0500"), atom_news(False, "2026-11-30T05:00:00Z")],
        ):
            with self.subTest(feeds=feeds), patch.object(arxiv, "_request_xml", side_effect=feeds), \
                 patch.object(arxiv, "_fetch_listings", side_effect=RuntimeError("offline")):
                with self.assertRaisesRegex(RuntimeError, "公告核验失败"):
                    arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)

    def test_atom_error_entry_rejected(self):
        bad = ET.fromstring('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Error</title></entry></feed>')
        with self.assertRaises(ValueError):
            arxiv.parse_news_feed(bad, "atom", date(2026, 12, 1))


if __name__ == "__main__":
    unittest.main()
