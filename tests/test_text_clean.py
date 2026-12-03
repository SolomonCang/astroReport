import unittest

from astroreport.text_clean import (
    clean_abstract_and_type,
    decode_tex_accents,
    format_authors_parts,
    format_authors_string,
    latex_to_unicode,
    normalize_arxiv_id,
    parse_rss_authors,
)


class TextCleanTests(unittest.TestCase):
    def test_normalize_arxiv_id_variants(self):
        cases = {
            "https://arxiv.org/abs/2612.02520v2": "2612.02520",
            "http://arxiv.org/pdf/2612.02520v1.pdf": "2612.02520",
            "oai:arXiv.org:2611.38838v3": "2611.38838",
            "arXiv:2610.13200v1?utm_source=rss": "2610.13200",
            "astro-ph/0601001v2": "astro-ph/0601001",
            "": "",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_arxiv_id(raw), expected)

    def test_decode_tex_accents_for_real_astro_authors(self):
        self.assertEqual(decode_tex_accents(r"L\'ena Jlassi"), "Léna Jlassi")
        self.assertEqual(decode_tex_accents(r"Borja P\'erez-D\'iaz"), "Borja Pérez-Díaz")
        self.assertEqual(decode_tex_accents(r'Karin I. \"Oberg'), "Karin I. Öberg")
        self.assertEqual(decode_tex_accents(r"Jaroslav Dud\'{i}k"), "Jaroslav Dudík")
        self.assertEqual(decode_tex_accents(r"Universit\`a degli Studi"), "Università degli Studi")
        self.assertEqual(decode_tex_accents(r"Fran\c{c}ois M{\o}ller"), "François Møller")

    def test_parse_rss_authors_handles_commas_inside_affiliations(self):
        raw = (
            r"E. Distefano (INAF - Osservatorio Astrofisico di Catania, Italy), "
            r"A. C. Lanzafame (INAF - Osservatorio Astrofisico di Catania, Italy, "
            r"Universit\`a degli Studi di Catania), "
            r"L\'ena Jlassi"
        )
        authors, affil = parse_rss_authors(raw)
        self.assertEqual(authors, ["E. Distefano", "A. C. Lanzafame", "Léna Jlassi"])
        self.assertEqual(affil, "INAF - Osservatorio Astrofisico di Catania, Italy")
        for author in authors:
            self.assertNotIn("(", author)
            self.assertNotIn(")", author)

    def test_parse_rss_authors_skips_on_behalf_of_as_affiliation(self):
        raw = "M. Karbon (on behalf of JWG IAG 3.1), S. B\\\"ohm (TU Wien)"
        authors, affil = parse_rss_authors(raw)
        self.assertEqual(authors, ["M. Karbon", "S. Böhm"])
        self.assertEqual(affil, "")

    def test_format_authors_uses_et_al_when_truncated(self):
        authors = ["Alice", "Bob", "Carol", "Dave", "Eve", "Frank"]
        first, rest, total = format_authors_parts(authors, max_authors=4)
        self.assertEqual(first, "Alice")
        self.assertEqual(rest, "Bob, Carol, Dave et al.")
        self.assertEqual(total, 6)
        self.assertEqual(format_authors_string(authors, max_authors=3), "Alice, Bob, Carol et al.")

    def test_latex_to_unicode_for_titles_and_summaries(self):
        self.assertEqual(
            latex_to_unicode(r"The Protoplanetary Disks of $\alpha$-Enhanced Stars"),
            "The Protoplanetary Disks of α-Enhanced Stars",
        )
        self.assertEqual(
            latex_to_unicode(r"quiescent galaxies at $1 < z < 5$ with $\log{(M_\star/M_\odot)}=9.6-11.6$"),
            "quiescent galaxies at 1 < z < 5 with log(M★/M⊙)=9.6-11.6",
        )
        self.assertEqual(
            latex_to_unicode(r"massive ($M_{\star}\geq10^{10}\,M_{\odot}$) tests.}"),
            "massive (M★≥10¹⁰ M⊙) tests.",
        )

    def test_clean_abstract_and_announce_type(self):
        summary, atype = clean_abstract_and_type(
            "arXiv:2612.02520v1 Announce Type: replace-cross \nAbstract: A disk   study."
        )
        self.assertEqual(atype, "replace-cross")
        self.assertEqual(summary, "A disk study.")


if __name__ == "__main__":
    unittest.main()
