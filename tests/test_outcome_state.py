"""Exercise the outcome CLI against isolated workspaces and real tracker bytes."""

from contextlib import redirect_stdout
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import outcome_state

HEADER = ",".join(outcome_state.COLUMNS)
OLD_HEADER = HEADER.removesuffix(",deadline")
CV = "cv/main_acme_data_engineer.tex"
COVER = "cover_letters/cover_acme_data_engineer.typ"


def tracker_row(*, company="Acme", status="drafted", notes="", deadline="", day="2026-06-01"):
    return [day, company, "Technology", "Data Engineer", "", "portal", status,
            "", "79", notes, CV, COVER, "https://example.com/jobs/data", deadline]


def csv_line(row, ending="\r\n"):
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator=ending).writerow(row)
    return out.getvalue()


class OutcomeStateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.root = self.temp / "work space"
        self.root.mkdir()
        self.tracker = self.root / "job_search_tracker.csv"
        self.archive = self.root / "documents" / "applications" / "acme_data_engineer"

    def save(self, path, content):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def create_docs(self):
        for source in (CV, COVER):
            self.save(source, b"source file")
            self.save(Path(source).with_suffix(".pdf"), b"%PDF fixture")

    def write_tracker(self, *rows, header=HEADER, bom=False, ending="\r\n"):
        text = header + ending + "".join(csv_line(row, ending) for row in rows)
        self.tracker.write_bytes(text.encode("utf-8-sig" if bom else "utf-8"))

    def rows(self):
        with self.tracker.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def execute(self, subcommand, *extra, company="Acme", role="Data Engineer", expected=0):
        result = subprocess.run(
            [sys.executable, "-I", str(TOOLS / "outcome_state.py"), subcommand,
             f"--root={self.root}", f"--company={company}", f"--role={role}", *extra],
            cwd=self.root, encoding="utf-8", capture_output=True, check=False,
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["ok"], expected == 0)
        return data

    def draft(self, *extra, **kwargs):
        return self.execute("draft", "--fit-rating=83", f"--cv-file={CV}", f"--cover-file={COVER}",
                            *extra, **kwargs)

    def make_receipt(self, *, cleaned="Role: Data Engineer\nPrimary duties.", digest=None, **extras):
        counts = dict.fromkeys(outcome_state.COUNT_KEYS, 0)
        counts["hidden_blocks"], counts["hidden_urls"] = 2, 1
        receipt = {
            "schema": "posting_receipt.v1",
            "sha256": digest or hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
            "cleaned_text": cleaned,
            "verdict": "posting_guard: clean (2 hidden blocks and 1 hidden URL removed, none instruction-like)",
            "counts": counts,
            "source_kind": "url",
            "instruction_like": ["hidden excerpt must never be archived"],
            **extras,
        }
        path = self.temp / "posting receipt.json"
        path.write_text(json.dumps(receipt), encoding="utf-8")
        return path

    def test_draft_creates_tracker_and_archives_pdfs_without_sources_by_default(self):
        self.create_docs()
        result = self.draft("--channel=portal", "--deadline=2026-07-22")
        row, = self.rows()
        self.assertEqual(list(row), list(outcome_state.COLUMNS))
        self.assertEqual((row["status"], row["fit_rating"], row["deadline"]), ("drafted", "83", "2026-07-22"))
        self.assertEqual((row["cv_file"], row["cover_letter_file"]), (CV, COVER))
        self.assertEqual((self.archive / "cv_draft.pdf").read_bytes(), b"%PDF fixture")
        self.assertEqual((self.archive / "cover_letter.pdf").read_bytes(), b"%PDF fixture")
        self.assertFalse((self.archive / "cv_draft.tex").exists())
        self.assertFalse((self.archive / "cover_letter.typ").exists())
        self.assertFalse(result["posting_archived"])
        self.assertTrue(result["posting_missing"])

    def test_migrates_header_only_and_keeps_untouched_rows_byte_for_byte(self):
        self.create_docs()
        first = tracker_row(status="no response", notes="already closed")
        other = tracker_row(company="Other", notes='a quoted, "multiline"\r\nfield', status="applied")
        self.write_tracker(first[:-1], other[:-1], header=OLD_HEADER, bom=True)
        before = self.tracker.read_bytes()
        result = self.draft()
        expected = before.replace(OLD_HEADER.encode(), HEADER.encode(), 1)
        self.assertTrue(self.tracker.read_bytes().startswith(expected))
        self.assertTrue(result["appended_alongside_final"])
        self.assertIsNone(self.rows()[1]["deadline"])
        self.assertEqual([row["status"] for row in self.rows()], ["no response", "applied", "drafted"])

    def test_redraft_keeps_open_status_date_deadline_and_original_archive(self):
        self.create_docs()
        final = tracker_row(status="offer declined")
        opened = tracker_row(status="interview", notes="interview 2026-06-05", deadline="2026-06-21")
        self.write_tracker(final, opened, bom=True)
        before_first = self.tracker.read_bytes().splitlines(keepends=True)[1]
        archived = self.save(self.archive / "job_posting.md", b"old posting")
        result = self.draft("--include-sources", "--source=https://example.com/jobs/new",
                            f"--posting-receipt={self.make_receipt()}", company="ACME")
        self.assertEqual(result["action"], "updated")
        self.assertFalse(result["posting_archived"])
        self.assertFalse(result["posting_missing"])
        self.assertEqual(archived.read_bytes(), b"old posting")
        self.assertEqual(self.tracker.read_bytes().splitlines(keepends=True)[1], before_first)
        updated = self.rows()[1]
        self.assertEqual(updated["company"], "Acme")
        self.assertEqual((updated["status"], updated["date"], updated["deadline"]),
                         ("interview", "2026-06-01", "2026-06-21"))
        self.assertEqual(updated["notes"], "interview 2026-06-05; redrafted")
        self.assertEqual(updated["source"], "https://example.com/jobs/new")
        self.assertEqual((self.archive / "cv_draft.tex").read_bytes(), b"source file")
        self.assertEqual((self.archive / "cover_letter.typ").read_bytes(), b"source file")

    def test_record_selects_unique_open_match_and_accepts_shortlist_argv(self):
        self.create_docs()
        self.write_tracker(tracker_row(status="no response"), tracker_row())
        earlier = self.tracker.read_bytes().splitlines(keepends=True)[1]
        result = self.execute("record", "--status=applied", "--date=2026-07-01",
                              '--note=- callback, with "details"', company="acme")
        self.assertEqual((result["previous"], result["status"], result["date_set"]),
                         ("drafted", "applied", True))
        self.assertTrue(result["posting_missing"])
        row = self.rows()[1]
        self.assertEqual(row["date"], "2026-07-01")
        self.assertEqual(row["notes"], "applied 2026-07-01 - - callback - with details")
        self.assertEqual(self.tracker.read_bytes().splitlines(keepends=True)[1], earlier)
        self.assertTrue((self.archive / "cover_letter.typ").is_file())

    def test_record_is_idempotent_and_preserves_existing_archive_notes(self):
        self.write_tracker(tracker_row(status="applied"))
        args = ("--status=interview", "--stage=technical", "--date=2026-06-23", "--note=Discussion")
        self.assertTrue(self.execute("record", *args)["stage_added"])
        snapshot = self.tracker.read_bytes()
        archive = self.archive / "outcome.md"
        outcome = archive.read_text(encoding="utf-8")
        self.assertIn("- [x] Technical interview (2026-06-23)", outcome)
        self.assertFalse(self.execute("record", *args)["stage_added"])
        self.assertEqual(self.tracker.read_bytes(), snapshot)
        self.assertEqual(archive.read_text(encoding="utf-8"), outcome)

    def test_ambiguous_open_matches_do_not_change_tracker(self):
        self.create_docs()
        self.write_tracker(tracker_row(), tracker_row(status="applied"))
        before = self.tracker.read_bytes()
        for result in (self.draft(expected=2), self.execute("record", "--status=offer", expected=2)):
            self.assertIn("several tracker rows", result["error"])
        self.assertEqual(self.tracker.read_bytes(), before)
        self.assertFalse(self.archive.is_dir())

    def test_valid_receipt_archives_verbatim_body_and_counts_only(self):
        self.create_docs()
        receipt = self.make_receipt()
        result = self.draft(f"--posting-receipt={receipt}")
        posting = (self.archive / "job_posting.md").read_text(encoding="utf-8")
        self.assertTrue(result["posting_archived"])
        self.assertTrue(posting.startswith("Role: Data Engineer\nPrimary duties.\n\n## posting_guard\n"))
        self.assertIn("- hidden blocks: 2", posting)
        self.assertIn("- hidden URLs: 1", posting)
        self.assertNotIn("hidden excerpt must never be archived", posting)

    def test_receipt_bad_hash_and_metadata_refuse_before_writing(self):
        self.create_docs()
        for path in (self.make_receipt(digest="invalid"),):
            result = self.draft(f"--posting-receipt={path}", expected=2)
            self.assertIn("hash", result["error"])
            self.assertFalse(self.tracker.exists())
        path = self.make_receipt(verdict="posting_guard: ⚠ 1 arbitrary excerpt - review before continuing")
        self.assertIn("verdict", self.draft(f"--posting-receipt={path}", expected=2)["error"])
        self.assertFalse(self.tracker.exists())

    def test_expired_receipt_keeps_the_draft_without_fabricating_posting(self):
        self.create_docs()
        result = self.draft(f"--posting-receipt={self.temp / 'gone.json'}")
        self.assertTrue(result["posting_missing"])
        self.assertEqual(self.rows()[0]["status"], "drafted")

    def test_gates_file_and_rejects_unapproved_workspace_path(self):
        self.create_docs()
        self.save("CLAUDE.md", b"protected profile")
        self.assertIn("refusing to read", self.draft("--posting-in=CLAUDE.md", expected=2)["error"])
        self.assertFalse(self.tracker.exists())
        source = self.save("documents/postings/brief.html", b"<p>A posting</p><span hidden>raw excerpt</span>")
        self.assertTrue(self.draft(f"--posting-in={source}")["posting_archived"])
        content = (self.archive / "job_posting.md").read_text(encoding="utf-8")
        self.assertIn("A posting", content)
        self.assertNotIn("raw excerpt", content)
        self.assertIn("- hidden blocks: 1", content)

    def test_gate_refusal_leaves_tracker_and_archive_untouched(self):
        self.create_docs()
        empty = self.save("documents/postings/empty.txt", b"")
        result = self.draft(f"--posting-in={empty}", expected=2)
        self.assertIn("refused (no text to evaluate)", result["error"])
        self.assertFalse(self.tracker.exists())
        self.assertFalse(self.archive.exists())

    def test_non_latin_outcome_round_trips_through_ascii_safe_json(self):
        self.write_tracker(tracker_row(company="Acme 測試", status="applied"))
        result = self.execute("record", "--status=rejected", "--note=反馈", company="Acme 測試")
        self.assertEqual(result["status"], "rejected")
        self.assertIn("反馈", self.rows()[0]["notes"])
        self.assertIn("Acme 測試", (self.archive / "outcome.md").read_text(encoding="utf-8"))

    def test_commit_failure_restores_archive_replacements(self):
        original = self.save("documents/applications/acme_data_engineer/outcome.md", b"original")
        documents = {
            original: b"updated",
            self.archive / "job_posting.md": b"new",
            self.tracker: b"new tracker",
        }
        replace = os.replace

        def fail_tracker(source, target):
            if target == self.tracker:
                raise PermissionError("tracker is open in another app")
            return replace(source, target)

        with patch.object(outcome_state.os, "replace", side_effect=fail_tracker):
            with self.assertRaises(PermissionError):
                outcome_state._commit(self.root, documents)
        self.assertEqual(original.read_bytes(), b"original")
        self.assertFalse(self.tracker.exists())
        self.assertFalse((self.archive / "job_posting.md").exists())
        self.assertEqual(list(self.root.rglob(".outcome-*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
