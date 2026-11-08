"""tools/outcome_state.py: a status change recorded without an AI turn."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import outcome_state as os_  # noqa: E402

HEADER = "date,company,sector,role,role_type,channel,status,contact_person,fit_rating,notes,cv_file,cover_letter_file,source,deadline\n"
ROW_A = 'x,Acme,Tech,BI Analyst,full,portal,drafted,,70,"has, comma",cv/main_acme_bi_analyst.tex,cover_letters/cover_acme_bi_analyst.tex,https://a.com/1,2026-12-01\n'
ROW_B = "2026-10-01,Beta,Tech,Dev,full,portal,applied,,60,plain,,,https://b.com/2,\n"


def workspace(text):
    d = tempfile.TemporaryDirectory()
    root = Path(d.name)
    (root / "job_search_tracker.csv").write_text(text, encoding="utf-8", newline="")
    (root / "cv").mkdir()
    (root / "cv" / "main_acme_bi_analyst.tex").write_text("cv", encoding="utf-8")
    return d, root


class RecordTests(unittest.TestCase):
    def test_status_note_and_date_change_and_other_rows_stay_identical(self):
        d, root = workspace(HEADER + ROW_A + ROW_B)
        with d:
            res = os_.record(root, "acme", "bi analyst", "applied", "2026-11-08", "sent, via portal")
            text = (root / "job_search_tracker.csv").read_text(encoding="utf-8")
            self.assertTrue(text.endswith(ROW_B))
            self.assertTrue(text.startswith(HEADER))
            self.assertIn(",applied,", text)
            self.assertIn("has, comma; applied 2026-11-08 - sent - via portal", text)
            self.assertTrue(text.splitlines()[1].startswith("2026-11-08,Acme"))
            self.assertTrue(res["date_set"])
            self.assertEqual(res["previous"], "drafted")
            self.assertIn("https://a.com/1,2026-12-01", text)

    def test_other_status_keeps_the_date(self):
        d, root = workspace(HEADER + ROW_B)
        with d:
            res = os_.record(root, "Beta", "Dev", "interview", "2026-11-08", "")
            text = (root / "job_search_tracker.csv").read_text(encoding="utf-8")
            self.assertTrue(text.splitlines()[1].startswith("2026-10-01,Beta"))
            self.assertFalse(res["date_set"])
            self.assertIn("plain; interview 2026-11-08", text)

    def test_no_row_or_duplicate_rows_write_nothing(self):
        d, root = workspace(HEADER + ROW_B + ROW_B)
        with d:
            before = (root / "job_search_tracker.csv").read_bytes()
            with self.assertRaises(os_.Refusal):
                os_.record(root, "Beta", "Dev", "offer", None, "")
            with self.assertRaises(os_.Refusal):
                os_.record(root, "Nobody", "Dev", "offer", None, "")
            self.assertEqual(before, (root / "job_search_tracker.csv").read_bytes())
            self.assertFalse((root / "documents").exists())

    def test_bad_status_and_date_are_refused(self):
        d, root = workspace(HEADER + ROW_B)
        with d:
            with self.assertRaises(os_.Refusal):
                os_.record(root, "Beta", "Dev", "great", None, "")
            with self.assertRaises(os_.Refusal):
                os_.record(root, "Beta", "Dev", "offer", "yesterday", "")

    def test_crlf_and_bom_are_preserved(self):
        d, root = workspace(HEADER.replace("\n", "\r\n") + ROW_B.replace("\n", "\r\n"))
        with d:
            p = root / "job_search_tracker.csv"
            p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
            os_.record(root, "Beta", "Dev", "offer", "2026-11-08", "")
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_archive_is_created_updated_and_drafts_copied(self):
        d, root = workspace(HEADER + ROW_A)
        with d:
            res = os_.record(root, "Acme", "BI Analyst", "applied", "2026-11-08", "")
            folder = root / "documents" / "applications" / "acme_bi_analyst"
            self.assertEqual(res["archive"], "documents/applications/acme_bi_analyst")
            self.assertEqual(res["copied"], ["cv_draft.tex"])
            self.assertTrue(res["posting_missing"])
            os_.record(root, "Acme", "BI Analyst", "rejected", "2026-11-20", "no feedback")
            out = (folder / "outcome.md").read_text(encoding="utf-8")
            self.assertIn("**Status:** rejected", out)
            self.assertIn("**Date resolved:** 2026-11-20", out)
            self.assertIn("- 2026-11-08: applied", out)
            self.assertIn("- 2026-11-20: rejected - no feedback", out)
            self.assertEqual(out.count("**Status:**"), 1)

    def test_folder_name_rule(self):
        self.assertEqual(os_.folder_name("Novo Nordisk A/S", "ML  Engineer"), "novo_nordisk_as_ml_engineer")
        with self.assertRaises(os_.Refusal):
            os_.folder_name("///", "!!")

    def test_cli_prints_json_and_exits_2_on_refusal(self):
        d, root = workspace(HEADER + ROW_B)
        with d:
            run = lambda *a: subprocess.run([sys.executable, str(REPO / "tools" / "outcome_state.py"), "record", "--root", str(root), *a], capture_output=True, text=True)
            ok = run("--company", "Beta", "--role", "Dev", "--status", "offer", "--date", "2026-11-08")
            self.assertEqual(ok.returncode, 0)
            self.assertTrue(json.loads(ok.stdout)["ok"])
            bad = run("--company", "Zed", "--role", "Dev", "--status", "offer")
            self.assertEqual(bad.returncode, 2)
            self.assertFalse(json.loads(bad.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
