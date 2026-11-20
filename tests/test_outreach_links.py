"""Guards for tools/outreach_links.py: the one address /outreach builds, which the
user opens in their own browser. The host is fixed and the text is cleaned."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import outreach_links  # noqa: E402


class PeopleSearch(unittest.TestCase):
    def test_host_is_fixed_and_https(self):
        url = outreach_links.people_search("Acme Corp", "Engineering Manager")
        parts = urlsplit(url)
        self.assertEqual(parts.scheme, "https")
        self.assertEqual(parts.netloc, "www.linkedin.com")
        self.assertEqual(parts.path, "/search/results/people/")

    def test_keywords_are_encoded(self):
        url = outreach_links.people_search("Acme & Sons", "Head of Data")
        self.assertEqual(parse_qs(urlsplit(url).query), {"keywords": ["Head of Data Acme & Sons"]})
        self.assertNotIn(" ", url)
        self.assertNotIn("&Sons", url)

    def test_text_cannot_change_the_address(self):
        for evil in ("a.com/‮x", "x#frag", "x?next=http://evil.example", "x\r\nHost: evil.example", "../../x"):
            url = outreach_links.people_search(evil, "Recruiter")
            parts = urlsplit(url)
            self.assertEqual(parts.netloc, "www.linkedin.com")
            self.assertEqual(parts.path, "/search/results/people/")
            self.assertEqual(parts.fragment, "")
            self.assertEqual(list(parse_qs(parts.query)), ["keywords"])

    def test_control_and_direction_characters_are_removed(self):
        self.assertEqual(outreach_links.clean("Acme‮\x00 Corp\n"), "Acme Corp")

    def test_long_input_is_cut(self):
        self.assertEqual(len(outreach_links.clean("x" * 500)), outreach_links.MAX_PART)

    def test_empty_or_non_text_is_refused(self):
        for company, title in (("", "Recruiter"), ("  ‮ ", "Recruiter"), ("Acme", ""), (None, "Recruiter"), ("Acme", 5)):
            with self.assertRaises(ValueError):
                outreach_links.people_search(company, title)


class CommandLine(unittest.TestCase):
    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, str(REPO / "tools" / "outreach_links.py"), *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_prints_one_json_line(self):
        r = self.run_tool("people", "--company", "Acme Corp", "--title", "Recruiter")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["url"].startswith("https://www.linkedin.com/search/results/people/?keywords="))

    def test_empty_company_fails_with_json_error(self):
        r = self.run_tool("people", "--company", " ", "--title", "Recruiter")
        self.assertEqual(r.returncode, 1)
        self.assertFalse(json.loads(r.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
