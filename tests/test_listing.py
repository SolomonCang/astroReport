import datetime as dt
import unittest

from astroreport.listing import parse_listing


DAY = dt.date(2026, 12, 1)
HEADER = """
<a href="/list/astro-ph.SR/recent">recent</a>
<h3>Showing new listings for Tuesday, 1 December 2026</h3>
<div class="paging">Total of 3 entries</div>
"""


def section(name, pid, subjects):
    return f"""
    <dl id="articles"><h3>{name} submissions (showing 1 of 1 entries)</h3>
    <dt><a href="/abs/{pid}" title="Abstract">arXiv:{pid}</a></dt>
    <dd><div class="meta">
      <div class="list-title mathjax"><span>Title:</span> Stars &amp; dust</div>
      <div class="list-authors"><a>Alice</a>, <a>Bob</a></div>
      <div class="list-comments"><span>Comments:</span> 5 pages</div>
      <div class="list-journal-ref"><span>Journal-ref:</span> A&amp;A</div>
      <div class="list-subjects"><span>Subjects:</span> {subjects}</div>
      <p class="mathjax">Stellar <a href="/abs/2601.12345">observations</a>.</p>
    </div></dd></dl>"""


STELLAR = "Solar and Stellar Astrophysics (astro-ph.SR)"
GALAXIES = "Astrophysics of Galaxies (astro-ph.GA)"
PAGE = (
    HEADER
    + section("New", "2612.00001", STELLAR)
    + section("Cross", "2612.00002", f"{GALAXIES}; {STELLAR}")
    + section("Replacement", "2502.00003v2", STELLAR)
)


class ListingTests(unittest.TestCase):
    def test_section_types_and_metadata(self):
        papers = parse_listing(PAGE, "astro-ph.SR", DAY)
        self.assertEqual([p.id for p in papers], ["2612.00001", "2612.00002", "2502.00003"])
        self.assertEqual([p.announce_type for p in papers], ["new", "cross", "replace"])
        paper = papers[1]
        self.assertEqual(paper.title, "Stars & dust")
        self.assertEqual(paper.summary, "Stellar observations.")
        self.assertEqual(paper.comments, "5 pages")
        self.assertEqual(paper.journal_ref, "A&A")
        self.assertEqual(paper.authors, ["Alice", "Bob"])
        self.assertEqual(paper.categories, ["astro-ph.GA", "astro-ph.SR"])
        self.assertEqual(paper.primary_category, "astro-ph.GA")
        self.assertEqual(paper.published, "2026-12-01T00:00:00-05:00")

    def test_explicit_empty_page(self):
        self.assertEqual(parse_listing(HEADER.replace("3 entries", "0 entries"), "astro-ph.SR", DAY), [])

    def test_cross_listed_revision_stays_a_revision(self):
        page = HEADER.replace("3 entries", "1 entry") + section(
            "Replacement", "2502.00003v2", f"{GALAXIES}; {STELLAR}"
        )
        self.assertEqual(parse_listing(page, "astro-ph.SR", DAY)[0].announce_type, "replace-cross")

    def test_rejects_wrong_batch_incomplete_or_malformed_pages(self):
        for page in (
            "<h1>Service unavailable</h1>",
            PAGE.replace("1 December", "2 December"),
            PAGE.replace("SR/recent", "GA/recent"),
            PAGE.replace(STELLAR, GALAXIES, 1),
            PAGE.replace("3 entries", "4 entries"),
            PAGE.replace("1 of 1", "1 of 2"),
            PAGE.replace("Cross submissions", "Unknown submissions"),
            PAGE.replace("2612.00002", "2612.00001"),
            PAGE.replace("2612.00002", "broken"),
            PAGE.replace("<p class=", "<p id="),
            PAGE.rsplit("</dd>", 1)[0],
        ):
            with self.subTest(page=page[:150]), self.assertRaises(ValueError):
                parse_listing(page, "astro-ph.SR", DAY)
