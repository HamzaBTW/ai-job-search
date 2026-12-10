"""Guard for /apply Step 5's mechanical page-count check.

The 2-page CV and 1-page cover letter limits are the hard rules of
05-cv-templates.md and 06-cover-letter-templates.md. `tools/verify_layout.py`
declines to check page count because `verify_pdf.py --pages` does, and
`tools/build_doc.py` runs `verify_pdf.verify_pdf(..., expected_pages=...)`
before `run_layout_check()`. These tests pin that `/apply` Step 5 passes
`--pages 2` for the CV and `--pages 1` for the cover letter, and that
`build_doc.py` checks `verify_pdf` before `verify_layout`.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APPLY = REPO / ".claude" / "commands" / "apply.md"
BUILD_DOC = REPO / "tools" / "build_doc.py"
VERIFY_LAYOUT = REPO / "tools" / "verify_layout.py"


def step5_section(path):
    """The full Step 5 body of apply.md, up to Step 6."""
    text = path.read_text(encoding="utf-8")
    start = text.index("## Step 5:")
    rest = text[start + len("## Step 5:") :]
    end = re.search(r"^## Step 6:", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def page_count_invocations(text):
    """(pdf path, page count) for every runnable build_doc.py / verify_pdf.py --pages line."""
    found = []
    for src, pages in re.findall(
        r"^python3 tools/build_doc\.py --source (\S+) --pages (\d+)\b.*$",
        text,
        re.MULTILINE,
    ):
        pdf = re.sub(r"\.(?:tex|typ)$", ".pdf", src)
        found.append((pdf, pages))
    for pdf, pages in re.findall(
        r"^python3 tools/verify_pdf\.py (\S+) --pages (\d+)\s*$",
        text,
        re.MULTILINE,
    ):
        found.append((pdf, pages))
    return found


class ApplyRunsThePageCountCheck(unittest.TestCase):
    def setUp(self):
        self.step_5 = step5_section(APPLY)

    def test_step_5_checks_both_documents_with_the_guides_page_limits(self):
        invocations = dict(page_count_invocations(self.step_5))
        self.assertEqual(
            invocations.get("cv/main_<company>_<role>.pdf"),
            "2",
            "Step 5 must enforce --pages 2 on the CV",
        )
        self.assertEqual(
            invocations.get("cover_letters/cover_<company>_<role>.pdf"),
            "1",
            "Step 5 must enforce --pages 1 on the cover letter",
        )

    def test_page_count_runs_before_the_layout_measurement_in_build_doc(self):
        source = BUILD_DOC.read_text(encoding="utf-8")
        body = source[source.index("def build_document(") :]
        pdf_check = body.index("verify_pdf.verify_pdf(")
        layout_check = body.index("run_layout_check(")
        self.assertLess(pdf_check, layout_check)

    def test_no_step_defers_the_check_to_a_step_that_does_not_run_it(self):
        text = APPLY.read_text(encoding="utf-8")
        self.assertNotIn("Step 5d already runs it", text)

    def test_layout_tools_deferral_is_backed_by_a_runnable_invocation(self):
        docstring = VERIFY_LAYOUT.read_text(encoding="utf-8")
        self.assertIn("verify_pdf.py --pages", docstring)
        self.assertGreaterEqual(
            len(page_count_invocations(APPLY.read_text(encoding="utf-8"))),
            2,
        )


if __name__ == "__main__":
    unittest.main()
