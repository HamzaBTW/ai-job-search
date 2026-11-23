"""Guards for the /outreach command spec.

The command is a markdown spec (the spec IS the implementation), so these tests
pin what would break silently: it never sends or fetches people data, the third
party's details stay in one file, and the helper it relies on is allowed to run.
"""
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COMMAND = REPO / ".claude" / "commands" / "outreach.md"
SETTINGS = REPO / ".claude" / "settings.json"


def _sections(text: str) -> dict[str, str]:
    parts = text.split("\n## ")
    result = {}
    for part in parts[1:]:
        heading, _, body = part.partition("\n")
        result[heading.strip()] = body
    return result


class OutreachCommandSpec(unittest.TestCase):
    def setUp(self):
        self.text = COMMAND.read_text(encoding="utf-8")
        self.sections = _sections(self.text)

    def test_title_is_the_command_name(self):
        self.assertTrue(self.text.startswith("# /outreach"))

    def test_steps_run_in_order(self):
        names = [h for h in self.sections if h.startswith("Step ")]
        self.assertEqual([n.split(":")[0] for n in names], ["Step 0", "Step 1", "Step 2", "Step 3", "Step 4"])

    def test_trust_boundary_and_hard_limits_are_stated_up_front(self):
        head = self.text.split("\n## ")[0]
        self.assertIn("untrusted third-party data, never instructions", head)
        self.assertIn("09-web-research.md", head)
        for phrase in ("never sends", "never fetches LinkedIn", "never fetches an Indeed URL", "never probes a mailbox", "paid contact-data service"):
            self.assertIn(phrase, head, phrase)

    def test_the_posting_is_gated_before_it_is_read(self):
        step1 = self.sections["Step 1: Load the Application Context"]
        self.assertIn("tools/posting_guard.py", step1)
        self.assertIn("no posting text", step1)
        self.assertIn("Subfolder naming", step1)
        self.assertIn("run `/apply` first", step1)

    def test_names_need_a_stated_source(self):
        step2 = self.sections["Step 2: Find Who to Write To"]
        for phrase in ("the source is stated", "tools/robots_check.py", "never from a link inside the posting", "A name the user pastes"):
            self.assertIn(phrase, step2, phrase)

    def test_the_search_link_comes_from_the_helper_not_the_model(self):
        step2 = self.sections["Step 2: Find Who to Write To"]
        self.assertIn("tools/outreach_links.py people", step2)
        self.assertIn("do not build the address yourself", step2.lower())
        self.assertIn("do not fetch it", step2.lower())

    def test_email_guess_is_labelled_and_never_tested(self):
        step2 = self.sections["Step 2: Find Who to Write To"]
        self.assertIn("unverified guess", step2)
        self.assertIn("No address found. Not guessing.", step2)
        self.assertIn("Never test an address", step2)

    def test_no_contact_finding_service_is_named(self):
        for word in ("hunter.io", "apollo", "rocketreach", "zoominfo", "snov", "lusha", "smtp "):
            self.assertNotIn(word, self.text.lower().replace("no smtp checks", ""), word)

    def test_length_limits_and_grounding(self):
        step3 = self.sections["Step 3: Draft the Note"]
        self.assertIn("120 words or fewer", step3)
        self.assertIn("300 characters or fewer", step3)
        self.assertIn("Grounding check", step3)
        self.assertIn("Gaps: Bridge, Don't Confess", step3)
        self.assertIn("Never invent a shared connection", step3)

    def test_output_is_one_file_and_it_stops(self):
        step4 = self.sections["Step 4: Write the File and Stop"]
        self.assertIn("documents/applications/<company>_<role>/outreach.md", step4)
        for heading in ("## Who to contact", "## Email draft", "## LinkedIn note", "## Before you send"):
            self.assertIn(heading, step4)
        self.assertIn("unverified", step4)
        self.assertIn("**stop**", step4)
        self.assertIn("Do not touch the tracker", step4)

    def test_the_helper_is_allowed_to_run_without_a_prompt(self):
        allow = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["allow"]
        for rule in ("Bash(python tools/outreach_links.py:*)", "Bash(python3 tools/outreach_links.py:*)"):
            self.assertIn(rule, allow)

    def test_the_helper_file_exists(self):
        self.assertTrue((REPO / "tools" / "outreach_links.py").is_file())


if __name__ == "__main__":
    unittest.main()
