from datetime import date, datetime, timezone
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from astroreport import arxiv_client as arxiv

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

    def test_announcement_with_only_replace_returns_valid_empty_not_error(self):
        feed = rss(rss_item("2509.18677", "v3", "replace"))
        with patch.object(arxiv, "_request_xml", return_value=feed):
            res = arxiv.fetch_announcement_papers(
                ["astro-ph.SR"], now=NOW, include_replace=False, enrich_metadata=False
            )
        self.assertEqual(res.papers, [])
        self.assertEqual(res.raw_count, 1)
        self.assertEqual(res.filtered_replace_count, 1)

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

    def test_two_fresh_empty_feeds(self):
        with patch.object(arxiv, "_request_xml", side_effect=[rss(), atom_news(False)]):
            res = arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)
        self.assertEqual(res.papers, [])

    def test_unverified_empty_raises_runtime_error(self):
        for feeds in (
            [rss(), RuntimeError("network")],
            [rss(stamp="Mon, 30 Nov 2026 00:00:00 -0500"), atom_news(False, "2026-11-30T05:00:00Z")],
        ):
            with self.subTest(feeds=feeds), patch.object(arxiv, "_request_xml", side_effect=feeds):
                with self.assertRaisesRegex(RuntimeError, "no report sent"):
                    arxiv.fetch_announcement_papers(["astro-ph.SR"], now=NOW, enrich_metadata=False)

    def test_atom_error_entry_rejected(self):
        bad = ET.fromstring('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Error</title></entry></feed>')
        with self.assertRaises(ValueError):
            arxiv.parse_news_feed(bad, "atom", date(2026, 12, 1))


if __name__ == "__main__":
    unittest.main()
