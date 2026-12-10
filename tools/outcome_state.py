#!/usr/bin/env python3
"""Record application outcomes and archive approved drafts without an AI turn."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import posting_guard

ROOT = Path(__file__).resolve().parent.parent
COLUMNS = (
    "date", "company", "sector", "role", "role_type", "channel", "status",
    "contact_person", "fit_rating", "notes", "cv_file", "cover_letter_file", "source", "deadline",
)
STATUSES = (
    "drafted", "applied", "interview", "offer", "hired", "rejected",
    "no_response", "offer_declined", "withdrawn",
)
FINAL = {"hired", "rejected", "no_response", "offer_declined", "withdrawn"}
ARCHIVE_FINAL = FINAL - {"withdrawn"}
CHANNELS = ("portal", "online", "referral", "direct")
STAGES = {
    "phone": "Phone screen", "technical": "Technical interview", "case": "Case interview",
    "final": "Final round", "offer": "Offer received",
}
DOCUMENTS = (
    ("cv_file", "cv", "main_", "cv_draft"),
    ("cover_letter_file", "cover_letters", "cover_", "cover_letter"),
)
COUNT_KEYS = {
    "hidden_blocks": "hidden blocks", "instruction_lines": "instruction-like lines",
    "hidden_urls": "hidden URLs", "invisible_chars": "invisible characters",
    "invisible_text": "invisible text", "mixed_script_words": "mixed-script words",
}
MAX_TRACKER_BYTES = 5_000_000
MAX_POSTING_BYTES = 64 * 1024 * 1024


class Refusal(Exception):
    pass


def folder_name(company, role):
    # Keep the workspace's existing archive naming rule and ASCII slug.
    value = f"{company}_{role}".lower().replace(" ", "_")
    name = re.sub(r"_+", "_", re.sub(r"[^a-z0-9_]", "", value)).strip("_")
    if not name or not company.strip() or not role.strip():
        raise Refusal("company and role are required and must produce an archive name")
    if any(char in company + role for char in "\r\n"):
        raise Refusal("company and role must fit on one line")
    return name


def canonical(status):
    return re.sub(r"\s+", "_", status.strip().lower())


def iso_date(value, name):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise Refusal(f"{name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise Refusal(f"{name} must be a valid calendar date") from exc


def one_line(note):
    return " ".join(note.replace('"', "").replace(",", " -").split())


def local_path(root, path):
    """Require the requested path and its resolved location to remain in the workspace."""
    path = Path(os.path.abspath(root / path))
    if not path.is_relative_to(root) or path.resolve() != path:
        raise Refusal("workspace paths must stay within the workspace and cannot use symlinks")
    return path


@contextmanager
def workspace_lock(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = local_path(folder, Path(".outcome-state.lock"))
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        # Closing the handle releases either lock, including on exceptions.
        yield


class Tracker:
    """Retain the original encoded records and replace only the selected row."""

    def __init__(self, path, *, create=False):
        self.path = path
        if path.exists():
            if not path.is_file() or path.stat().st_size > MAX_TRACKER_BYTES:
                raise Refusal("tracker is not a regular file or exceeds the size limit")
            raw = path.read_bytes()
        elif create:
            raw = (",".join(COLUMNS) + "\n").encode("utf-8")
        else:
            raise Refusal("job_search_tracker.csv not found")

        self.encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        with io.StringIO(raw.decode(self.encoding), newline="") as stream:
            self.lines = stream.readlines()
            stream.seek(0)
            reader = csv.reader(stream, strict=True)
            self.records, self.ranges = [], []
            start = 0
            for row in reader:
                self.records.append(row)
                self.ranges.append((start, reader.line_num))
                start = reader.line_num
        if not self.records:
            raise Refusal("tracker is empty")
        self.header = [column.strip().lower() for column in self.records[0]]
        if len(self.header) != len(set(self.header)):
            raise Refusal("tracker has duplicate column names")
        ending = re.search(r"(?:\r\n|\r|\n)$", self.lines[0])
        self.newline = ending.group() if ending else "\n"

    def require(self, columns):
        for column in columns:
            if column not in self.header:
                raise Refusal(f"tracker has no '{column}' column")

    def add_deadline(self):
        if "deadline" not in self.header:
            if self.ranges[0] != (0, 1):
                raise Refusal("tracker header must be a single line")
            original = self.lines[0]
            header = original.rstrip("\r\n")
            self.lines[0] = header + ",deadline" + original[len(header):]
            self.header.append("deadline")

    def cell(self, row, column):
        if column not in self.header:
            return ""
        index = self.header.index(column)
        return row[index].strip() if index < len(row) else ""

    def select(self, company, role, *, draft):
        hits = [
            index for index, row in enumerate(self.records[1:], 1)
            if self.cell(row, "company").casefold() == company.casefold()
            and self.cell(row, "role").casefold() == role.casefold()
        ]
        opened = [index for index in hits if canonical(self.cell(self.records[index], "status")) not in FINAL]
        if len(opened) == 1:
            return opened[0], False
        if len(opened) > 1 or (not draft and len(hits) > 1):
            raise Refusal("several tracker rows match company and role; resolve duplicates first")
        if draft:
            return None, bool(hits)
        if hits:
            return hits[0], False
        raise Refusal(f"no tracker row for {company} / {role}")

    def payload(self, index, updates):
        row = list(self.records[index]) if index is not None else []
        row.extend([""] * (len(self.header) - len(row)))
        for key, value in updates.items():
            row[self.header.index(key)] = value

        stream = io.StringIO(newline="")
        if index is None:
            prefix, suffix = "".join(self.lines), ""
            if not prefix.endswith(("\r", "\n")):
                prefix += self.newline
            ending = self.newline
        else:
            start, end = self.ranges[index]
            prefix, suffix = "".join(self.lines[:start]), "".join(self.lines[end:])
            ending = self.lines[end - 1][-2:] if self.lines[end - 1].endswith("\r\n") else self.lines[end - 1][-1:]
            if ending not in ("\r\n", "\r", "\n"):
                ending = ""
        # Serialize with CRLF so that a pre-existing field containing either
        # newline character is quoted even when the tracker uses LF.
        csv.writer(stream, lineterminator="\r\n").writerow(row)
        return (prefix + stream.getvalue()[:-2] + ending + suffix).encode(self.encoding)


def _document_source(root, raw, directory):
    if not raw:
        return None
    source = local_path(root, Path(raw))
    home = root / directory
    if not source.is_relative_to(home):
        raise Refusal(f"document path must be under {directory}/")
    return source


def _record_sources(root, folder, stem, tracker, row):
    copies = {}
    for column, directory, prefix, name in DOCUMENTS:
        if any(path.suffix.lower() != ".pdf" for path in folder.glob(name + ".*")):
            continue
        source = _document_source(root, tracker.cell(row, column), directory)
        if source is not None and source.suffix.lower() == ".pdf":
            source = None
        if source is None:
            directory_path = local_path(root, Path(directory))
            choices = [
                local_path(root, path) for path in directory_path.glob(prefix + stem + ".*")
                if path.suffix.lower() in {".tex", ".typ", ".md", ".txt", ".docx"} and path.is_file()
            ]
            if len(choices) == 1:
                source = choices[0]
        if source is not None and source.is_file():
            copies[folder / (name + source.suffix)] = source
    return copies


def _draft_sources(root, folder, args):
    copies = {}
    for column, directory, _, name in DOCUMENTS:
        source = _document_source(root, getattr(args, column), directory)
        if source is None:
            continue
        pdf = local_path(root, source.with_suffix(".pdf"))
        dest = folder / (name + ".pdf")
        if not dest.exists():
            if not pdf.is_file():
                raise Refusal(f"compiled PDF is missing for {column}")
            copies[dest] = pdf
        if args.include_sources and not any(
            path.suffix.lower() != ".pdf" for path in folder.glob(name + ".*")
        ):
            candidates = (
                [local_path(root, source.with_suffix(ext)) for ext in (".tex", ".typ")]
                if source.suffix.lower() == ".pdf" else [source]
            )
            candidates = [
                path for path in candidates
                if path.suffix.lower() in {".tex", ".typ"} and path.is_file()
            ]
            if len(candidates) == 1:
                copies[folder / (name + candidates[0].suffix)] = candidates[0]
    return copies


def _guard_counts(findings):
    return {
        "hidden_blocks": len(findings["hidden_blocks"]),
        "instruction_lines": len(findings["instruction_like"]),
        "hidden_urls": len(findings["hidden_urls"]),
        "invisible_chars": sum(findings["invisible_chars"].values()),
        "invisible_text": len(findings["invisible_text"]),
        "mixed_script_words": len(findings["homoglyph_runs"]),
    }


def _posting_from_receipt(path):
    temp_root = Path(tempfile.gettempdir()).resolve()
    requested = Path(os.path.abspath(path.expanduser()))
    resolved = requested.resolve()
    if not requested.is_relative_to(temp_root) or not resolved.is_relative_to(temp_root):
        raise Refusal("posting receipt must be inside system temp")
    if not resolved.exists():
        return None
    if not resolved.is_file() or resolved.stat().st_nlink != 1 or resolved.stat().st_size > MAX_POSTING_BYTES:
        raise Refusal("posting receipt is not a supported regular file")
    receipt = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or receipt.get("schema") != "posting_receipt.v1":
        raise Refusal("unsupported posting receipt schema")
    cleaned, digest = receipt.get("cleaned_text"), receipt.get("sha256")
    verdict, counts = receipt.get("verdict"), receipt.get("counts")
    if (not isinstance(cleaned, str) or not cleaned.strip()
            or digest != hashlib.sha256(cleaned.encode("utf-8")).hexdigest()):
        raise Refusal("posting receipt hash does not match readable text")
    # Receipt metadata is data. Only accept the verdict grammar emitted by the
    # gate and the six integer fields that the archive reader expects.
    alarm = (
        r"[0-9]+ (?:instruction-like lines?|invisible characters? inside words|"
        r"tag characters? \(text hidden from the reader\)|"
        r"strings? spelled in invisible characters|mixed-script words?)"
    )
    removed = r"[0-9]+ (?:hidden blocks?|hidden URLs?)(?: and [0-9]+ hidden URLs?)? removed"
    if not isinstance(verdict, str) or not re.fullmatch(
        rf"posting_guard: (?:clean(?: \({removed}, none instruction-like\))?"
        rf"|⚠ {alarm}(?:, {alarm})* - review before continuing(?: \({removed}\))?)",
        verdict,
    ):
        raise Refusal("posting receipt has an invalid verdict")
    if not isinstance(counts, dict) or counts.keys() != COUNT_KEYS.keys() or any(
        type(value) is not int or value < 0 for value in counts.values()
    ):
        raise Refusal("posting receipt has invalid finding counts")
    return cleaned, verdict, counts


def _posting_from_file(root, path):
    path = (root / path.expanduser()).resolve(strict=True)
    # The installed CLI uses the posting guard's native path checks, including
    # the hard-link check. Translate relative input against the workspace root.
    refusal = posting_guard._path_refusal(path, None, root=root)
    if refusal:
        raise Refusal(refusal)
    if not path.is_file() or path.stat().st_size > MAX_POSTING_BYTES:
        raise Refusal("posting input is not a supported regular file")
    mode = "html" if path.suffix.lower() in {".html", ".htm"} else "auto"
    raw = posting_guard._read_input(path, mode)
    cleaned, findings = posting_guard.guard(raw, mode)
    if not cleaned:
        raise Refusal(findings["verdict"])
    return cleaned, findings["verdict"], _guard_counts(findings)


def _posting_update(root, folder, args):
    path = local_path(root, folder / "job_posting.md")
    if path.exists():
        if not path.is_file():
            raise Refusal("posting archive is not a regular file")
        return None
    if args.posting_receipt is not None:
        posting = _posting_from_receipt(args.posting_receipt)
    elif args.posting_in is not None:
        posting = _posting_from_file(root, args.posting_in)
    else:
        posting = None
    if posting is None:
        return None
    cleaned, verdict, counts = posting
    summary = "\n".join(f"- {label}: {counts[key]}" for key, label in COUNT_KEYS.items())
    return (cleaned + f"\n\n## posting_guard\n\n{verdict}\n\n{summary}\n").encode("utf-8")


def _append_note(original, entry):
    original = original.strip()
    if re.search(r"(?:^|; )" + re.escape(entry) + r"(?:$|; )", original):
        return original
    return f"{original}; {entry}" if original else entry


def _outcome_text(path, company, role, status, archive_status, when, note, stage):
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        text = f"# Outcome: {company} — {role}\n\n**Status:** in_progress\n\n## Interview stages reached\n"
        text += "".join(f"- [ ] {label}\n" for label in STAGES.values()) + "\n## Notes\n"

    final = archive_status or (status if status in ARCHIVE_FINAL else None)
    if final:
        status_line = re.search(r"(?m)^\*\*Status:\*\*.*$", text)
        prior = status_line.group() if status_line else ""
        text = re.sub(r"(?m)^\*\*Status:\*\*.*$", f"**Status:** {final}", text, count=1)
        if prior != f"**Status:** {final}" or "**Date resolved:**" not in text:
            text = re.sub(r"(?m)^\*\*Date resolved:\*\*.*\n?", "", text, count=1)
            text = text.replace(f"**Status:** {final}\n", f"**Status:** {final}\n\n**Date resolved:** {when}\n", 1)

    stage = stage or ("offer" if status in ("offer", "hired", "offer_declined") else None)
    stage_added = False
    if stage:
        before = f"- [ ] {STAGES[stage]}"
        updated, hits = re.subn(r"(?m)^" + re.escape(before) + "$",
                                f"- [x] {STAGES[stage]} ({when})", text, count=1)
        text, stage_added = updated, bool(hits)
    suffix = f" - {note}" if note else ""
    entry = f"- {when}: {status}{suffix}"
    if entry not in text.splitlines():
        text = text.rstrip("\n") + "\n" + entry + "\n"
    return text.encode("utf-8"), stage_added


def _stage(target, payload):
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".outcome-", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            if isinstance(payload, Path):
                with payload.open("rb") as source:
                    shutil.copyfileobj(source, stream)
            else:
                stream.write(payload)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _commit(root, writes):
    """Stage every payload first. Publish the tracker last and restore on an I/O failure."""
    staged, installed = [], []
    try:
        for requested, payload in writes.items():
            target = local_path(root, requested)
            target.parent.mkdir(parents=True, exist_ok=True)
            previous = target.read_bytes() if target.exists() else None
            staged.append((_stage(target, payload), target, previous))
        for temporary, target, previous in staged:
            os.replace(temporary, target)
            installed.append((target, previous))
    except OSError:
        for target, previous in reversed(installed):
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                rollback = _stage(target, previous)
                try:
                    os.replace(rollback, target)
                finally:
                    rollback.unlink(missing_ok=True)
        raise
    finally:
        for temporary, _, _ in staged:
            temporary.unlink(missing_ok=True)


def record(root, args, folder, tracker_path):
    tracker = Tracker(tracker_path)
    tracker.require(("company", "role", "status", "notes", "date"))
    index, _ = tracker.select(args.company, args.role, draft=False)
    row = tracker.records[index]
    company, role = tracker.cell(row, "company"), tracker.cell(row, "role")
    folder = local_path(root, folder.parent / folder_name(company, role))
    previous = canonical(tracker.cell(row, "status"))
    when = args.date
    note = one_line(args.note)
    entry = f"{args.status} {when}" + (f" - {note}" if note else "")
    updates = {"status": args.status, "notes": _append_note(tracker.cell(row, "notes"), entry)}
    submitted = args.submitted_on or (when if args.status == "applied" else None)
    date_set = previous == "drafted" and args.status != "drafted" and submitted is not None
    if date_set:
        updates["date"] = submitted

    posting = _posting_update(root, folder, args)
    outcome = local_path(root, folder / "outcome.md")
    outcome_body, stage_added = _outcome_text(
        outcome, company, role, args.status, args.archive_status, when, note, args.stage,
    )
    documents = _record_sources(root, folder, folder.name, tracker, row)
    writes = {**documents, outcome: outcome_body}
    if posting is not None:
        writes[folder / "job_posting.md"] = posting
    writes[tracker_path] = tracker.payload(index, updates)
    _commit(root, writes)
    return {
        "status": args.status, "final": args.status in FINAL, "date": when, "previous": previous,
        "date_set": date_set, "cv_file": tracker.cell(row, "cv_file"),
        "cover_letter_file": tracker.cell(row, "cover_letter_file"),
        "archive": folder.relative_to(root).as_posix(),
        "copied": [path.name for path in documents], "stage_added": stage_added,
        "posting_archived": posting is not None,
        "posting_missing": not (folder / "job_posting.md").is_file(),
    }


def draft(root, args, folder, tracker_path):
    tracker = Tracker(tracker_path, create=True)
    tracker.require(COLUMNS[:-1])
    tracker.add_deadline()
    index, alongside_final = tracker.select(args.company, args.role, draft=True)
    updates = {
        "cv_file": args.cv_file, "cover_letter_file": args.cover_letter_file,
        "fit_rating": str(args.fit_rating), "source": args.source,
    }
    status = "drafted"
    when = date.today().isoformat()
    if index is None:
        updates.update(
            company=args.company, role=args.role, date=when, status=status, channel=args.channel,
            sector=args.sector, role_type=args.role_type, contact_person=args.contact_person,
        )
    else:
        row = tracker.records[index]
        status = tracker.cell(row, "status")
        company, role = tracker.cell(row, "company"), tracker.cell(row, "role")
        folder = local_path(root, folder.parent / folder_name(company, role))
        notes = tracker.cell(row, "notes")
        updates["notes"] = f"{notes}; redrafted" if notes else "redrafted"
        if canonical(status) == "drafted":
            updates["date"] = when
    if args.deadline is not None:
        updates["deadline"] = args.deadline

    posting = _posting_update(root, folder, args)
    documents = _draft_sources(root, folder, args)
    writes = dict(documents)
    if posting is not None:
        writes[folder / "job_posting.md"] = posting
    writes[tracker_path] = tracker.payload(index, updates)
    _commit(root, writes)
    return {
        "status": status, "action": "appended" if index is None else "updated",
        "appended_alongside_final": alongside_final, "archive": folder.relative_to(root).as_posix(),
        "copied": [path.name for path in documents], "posting_archived": posting is not None,
        "posting_missing": not (folder / "job_posting.md").is_file(),
    }


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--root", type=Path, default=ROOT)
    shared.add_argument("--company", required=True)
    shared.add_argument("--role", required=True)
    posting = shared.add_mutually_exclusive_group()
    posting.add_argument("--posting-receipt", type=Path)
    posting.add_argument("--posting-in", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    outcome = commands.add_parser("record", parents=[shared], allow_abbrev=False)
    outcome.add_argument("--status", required=True)
    outcome.add_argument("--date")
    outcome.add_argument("--submitted-on")
    outcome.add_argument("--note", default="")
    outcome.add_argument("--stage", choices=tuple(STAGES))
    outcome.add_argument("--archive-status", choices=("interview_only",))
    application = commands.add_parser("draft", parents=[shared], allow_abbrev=False)
    application.add_argument("--fit-rating", required=True, type=int, choices=range(101), metavar="0..100")
    application.add_argument("--cv-file", required=True)
    application.add_argument("--cover-file", dest="cover_letter_file", default="")
    application.add_argument("--source", default="")
    application.add_argument("--channel", choices=CHANNELS, default="")
    application.add_argument("--sector", default="")
    application.add_argument("--role-type", default="")
    application.add_argument("--contact-person", default="")
    application.add_argument("--deadline")
    application.add_argument("--include-sources", action="store_true")
    return parser.parse_args(argv)


def run(args):
    root = args.root.resolve(strict=True)
    if root not in (ROOT, Path.cwd().resolve()):
        raise Refusal("--root must be this checkout or the current workspace directory")
    args.company, args.role = args.company.strip(), args.role.strip()
    slug = folder_name(args.company, args.role)
    if args.command == "record":
        args.status = canonical(args.status)
        if args.status not in STATUSES:
            raise Refusal(f"unknown status '{args.status}'")
        if args.archive_status and args.status != "withdrawn":
            raise Refusal("archive-only interview_only is paired with tracker status withdrawn")
        args.date = iso_date(args.date, "date") if args.date is not None else date.today().isoformat()
        if args.submitted_on is not None:
            args.submitted_on = iso_date(args.submitted_on, "submission date")
    elif args.deadline is not None:
        args.deadline = iso_date(args.deadline, "deadline")

    tracker = local_path(root, Path("job_search_tracker.csv"))
    archives = local_path(root, Path("documents/applications"))
    folder = local_path(root, archives / slug)
    operation = record if args.command == "record" else draft
    with workspace_lock(archives):
        return operation(root, args, folder, tracker)


def main(argv=None):
    args = parse_args(argv)
    try:
        result = run(args)
    except (Refusal, OSError, ValueError, csv.Error, RuntimeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
