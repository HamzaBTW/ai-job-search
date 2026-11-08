#!/usr/bin/env python3
"""Record a status change without an AI turn: the mechanical half of /outcome.

Moving an application from one status to another (applied, interview, offer,
hired, rejected, ...) is a lookup and a two-column edit. It needs no model, so a
UI (or you, in a terminal) can run it directly:

    python tools/outcome_state.py record --company "Acme" --role "BI Analyst" \
        --status interview --date 2026-11-08 --note "phone screen booked"

What it does, following /outcome Steps 3 and 4:
- finds the one tracker row for company + role (case-insensitive); none or several
  is an error and nothing is written
- sets `status` (canonical spelling) and appends a dated note (no commas, quotes
  or line breaks, so the CSV never shifts a column); every other column and every
  other row stays byte-for-byte as it was
- moving `drafted` -> `applied` sets `date` to the submission date
- creates or updates documents/applications/<company>_<role>/outcome.md in the
  format documents/README.md documents (dated notes are appended, never rewritten)
  and copies the tracker's CV / cover letter sources there when the archive does
  not have them yet

What it does NOT do: fetch the posting (that needs the network and the posting
guard, so it stays in /outcome), draft follow-up notes, or collect feedback. The
JSON result says `posting_missing` so the caller can offer that part.

Exit codes: 0 recorded, 2 nothing written (bad input, no row, several rows).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import date as _date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STATUSES = (
    "drafted", "applied", "interview", "offer", "hired",
    "rejected", "no_response", "offer_declined", "withdrawn",
)
FINAL = {"hired", "rejected", "no_response", "offer_declined", "withdrawn"}
# Tracker status -> the archive `Status:` enum in documents/README.md.
# `withdrawn` has no archive value, so the archive stays in_progress with a dated note.
ARCHIVE_STATUS = {"hired": "hired", "offer_declined": "offer_declined", "rejected": "rejected", "no_response": "no_response"}
MAX_TRACKER_BYTES = 5_000_000


class Refusal(Exception):
    """Nothing was written."""


def folder_name(company: str, role: str) -> str:
    """The Subfolder naming rule in documents/README.md."""
    raw = f"{company}_{role}".lower().replace(" ", "_")
    name = re.sub(r"_+", "_", re.sub(r"[^a-z0-9_]", "", raw)).strip("_")
    if not name:
        raise Refusal("company and role need at least one letter or digit")
    return name


def one_line(text: str) -> str:
    """A note that cannot shift a CSV column: no commas, double quotes or line breaks."""
    text = re.sub(r"[\r\n\t]+", " ", text or "").replace('"', "").replace(",", " -")
    return re.sub(r"\s+", " ", text).strip()


def canonical(status: str) -> str:
    return re.sub(r"\s+", "_", status.strip().lower())


def _split_records(text: str) -> list[tuple[int, int]]:
    """Line ranges [start, end) of each CSV record, so untouched rows are not re-serialised."""
    lines = text.splitlines(keepends=True)
    reader = csv.reader(io.StringIO(text))
    ranges, prev = [], 0
    for _ in reader:
        ranges.append((prev, reader.line_num))
        prev = reader.line_num
    if prev > len(lines):
        raise Refusal("tracker could not be read")
    return ranges


def update_tracker(root: Path, company: str, role: str, status: str, when: str, note: str) -> dict:
    path = root / "job_search_tracker.csv"
    if not path.is_file():
        raise Refusal("job_search_tracker.csv not found")
    if path.stat().st_size > MAX_TRACKER_BYTES:
        raise Refusal("tracker is too large")
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refusal("tracker is not UTF-8 text - re-save it as CSV UTF-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    records = list(csv.reader(io.StringIO(text)))
    ranges = _split_records(text)
    if not records:
        raise Refusal("tracker is empty")
    header = [h.strip().lower() for h in records[0]]
    for col in ("company", "role", "status", "notes", "date"):
        if col not in header:
            raise Refusal(f"tracker has no '{col}' column")
    ix = {c: header.index(c) for c in ("company", "role", "status", "notes", "date")}

    def cell(row: list[str], c: str) -> str:
        return row[ix[c]].strip() if ix[c] < len(row) else ""

    want_c, want_r = company.strip().lower(), role.strip().lower()
    hits = [i for i in range(1, len(records)) if cell(records[i], "company").lower() == want_c and cell(records[i], "role").lower() == want_r]
    if not hits:
        raise Refusal(f"no tracker row for {company} / {role}")
    if len(hits) > 1:
        raise Refusal(f"{len(hits)} tracker rows match {company} / {role}; fix the duplicates first")
    i = hits[0]
    row = list(records[i])
    row += [""] * (len(header) - len(row))
    previous = canonical(row[ix["status"]])
    row[ix["status"]] = status
    entry = f"{status} {when}" + (f" - {one_line(note)}" if one_line(note) else "")
    old = row[ix["notes"]].strip()
    row[ix["notes"]] = f"{old}; {entry}" if old else entry
    date_set = False
    if previous == "drafted" and status == "applied":
        row[ix["date"]] = when
        date_set = True
    out = io.StringIO()
    csv.writer(out, lineterminator=newline).writerow(row)
    start, end = ranges[i]
    new_text = "".join(lines[:start]) + out.getvalue() + "".join(lines[end:])
    data = (b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".tracker-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    get = lambda c: row[header.index(c)].strip() if c in header and header.index(c) < len(row) else ""
    return {"previous": previous, "date_set": date_set, "cv_file": get("cv_file"), "cover_letter_file": get("cover_letter_file")}


def _inside(root: Path, rel: str) -> Path | None:
    if not rel:
        return None
    p = (root / rel).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        return None
    return p if p.is_file() else None


def update_archive(root: Path, company: str, role: str, status: str, when: str, note: str, files: dict) -> dict:
    folder = root / "documents" / "applications" / folder_name(company, role)
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "outcome.md"
    entry = f"- {when}: {status}" + (f" - {one_line(note)}" if one_line(note) else "")
    if out.is_file():
        text = out.read_text(encoding="utf-8")
    else:
        text = (
            f"# Outcome: {company} — {role}\n\n**Status:** in_progress\n\n"
            "## Interview stages reached\n- [ ] Phone screen\n- [ ] Technical interview\n"
            "- [ ] Case interview\n- [ ] Final round\n- [ ] Offer received\n\n## Notes\n"
        )
    final = ARCHIVE_STATUS.get(status)
    if final:
        text = re.sub(r"(?m)^\*\*Status:\*\*.*$", f"**Status:** {final}", text, count=1)
        if re.search(r"(?m)^\*\*Date resolved:\*\*", text):
            text = re.sub(r"(?m)^\*\*Date resolved:\*\*.*$", f"**Date resolved:** {when}", text, count=1)
        else:
            text = re.sub(r"(?m)^(\*\*Status:\*\*.*)$", rf"\1\n\n**Date resolved:** {when}", text, count=1)
    if status == "offer":
        text = text.replace("- [ ] Offer received", f"- [x] Offer received ({when})", 1)
    text = text.rstrip("\n") + "\n" + entry + "\n"
    out.write_text(text, encoding="utf-8")
    copied = []
    for key, name in (("cv_file", "cv_draft.tex"), ("cover_letter_file", "cover_letter.tex")):
        dest = folder / name
        src = _inside(root, files.get(key, ""))
        if src and not dest.exists():
            shutil.copyfile(src, dest)
            copied.append(name)
    return {
        "archive": str(folder.relative_to(root)).replace("\\", "/"),
        "copied": copied,
        "posting_missing": not (folder / "job_posting.md").is_file(),
    }


def record(root: Path, company: str, role: str, status: str, when: str | None, note: str) -> dict:
    status = canonical(status)
    if status not in STATUSES:
        raise Refusal(f"unknown status '{status}'; use one of: {', '.join(STATUSES)}")
    when = when or _date.today().isoformat()
    try:
        _date.fromisoformat(when)
    except ValueError:
        raise Refusal("date must be YYYY-MM-DD")
    if not company.strip() or not role.strip():
        raise Refusal("company and role are required")
    folder_name(company, role)  # refuse before writing anything
    tracker = update_tracker(root, company, role, status, when, note)
    archive = update_archive(root, company, role, status, when, note, tracker)
    return {"ok": True, "status": status, "final": status in FINAL, "date": when, **tracker, **archive}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="record one status change")
    r.add_argument("--company", required=True)
    r.add_argument("--role", required=True)
    r.add_argument("--status", required=True)
    r.add_argument("--date", help="YYYY-MM-DD (default: today)")
    r.add_argument("--note", default="")
    r.add_argument("--root", type=Path, default=ROOT, help="the workspace folder (default: this checkout)")
    args = ap.parse_args(argv)
    try:
        result = record(args.root.resolve(), args.company, args.role, args.status, args.date, args.note)
    except Refusal as err:
        print(json.dumps({"ok": False, "error": str(err)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
