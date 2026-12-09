#!/usr/bin/env python3
"""Acquire a posting and run the integrity gate in one command.

URL and file intake are pre-approved. Portal intake runs installed workspace
code and requires its own approval. Only the gate's output is rendered.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_page
from page_decode import decode_page
import posting_guard

PORTAL_MAX_BYTES = 2 * 1024 * 1024
PORTAL_TIMEOUT = 60
DEFAULT_MAX_CHARS = 20_000
PORTAL_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class IntakeError(Exception):
    pass


class AcquisitionRefused(IntakeError):
    pass


def _check_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise IntakeError("expected an HTTP(S) URL with a host")


def _temp_root():
    root = Path(tempfile.gettempdir()).resolve()
    if fetch_page._inside_repo(root):
        raise IntakeError("system temp directory resolves inside the repository")
    return root


def _read_url(url):
    _check_url(url)
    fd, name = tempfile.mkstemp(prefix=".fetch_gate_raw.", suffix=".html", dir=_temp_root())
    path = Path(name)
    try:
        os.close(fd)
        result = fetch_page.fetch_url(url, path)
        if result.http_code >= 400:
            raise AcquisitionRefused(f"HTTP {result.http_code}")
        return decode_page(path.read_bytes())
    finally:
        path.unlink(missing_ok=True)


def _read_file(path, mode, consume):
    path = path.expanduser()
    refusal = posting_guard._path_refusal(path, None)
    if refusal:
        raise IntakeError(refusal)
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise IntakeError("posting input must be a regular file")
    if not consume:
        return posting_guard._read_input(resolved, mode)

    root = posting_guard.ROOT.resolve()
    postings = root / "documents" / "postings"
    # The posting-drop directory itself must not resolve through a symlink or
    # junction. A repo under system temp still protects its application files.
    requested = Path(os.path.abspath(path))
    if path.is_symlink() or requested.is_relative_to(root / "documents" / "applications"):
        raise IntakeError("--consume cannot remove a symlink or application archive")
    in_drop = postings.resolve() == postings and resolved.is_relative_to(postings)
    if not in_drop and (
        not resolved.is_relative_to(_temp_root()) or fetch_page._inside_repo(resolved)
    ):
        raise IntakeError("--consume requires a file under documents/postings/ or system temp")
    try:
        return posting_guard._read_input(resolved, mode)
    finally:
        resolved.unlink(missing_ok=True)


def _portal_output(argv, cwd):
    deadline = time.monotonic() + PORTAL_TIMEOUT
    process = subprocess.Popen(argv, cwd=cwd, shell=False, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    stream = process.stdout
    result = Queue(maxsize=1)

    def read():
        # The reader owns the pipe so a child that inherited it cannot block
        # the main thread while the timed-out portal process is reaped.
        with stream:
            try:
                result.put(stream.read(PORTAL_MAX_BYTES + 1))
            except OSError as exc:
                result.put(exc)

    try:
        Thread(target=read, daemon=True).start()
        output = result.get(timeout=max(0, deadline - time.monotonic()))
        if isinstance(output, OSError):
            raise output
        if len(output) > PORTAL_MAX_BYTES:
            raise IntakeError("portal output exceeds 2 MB")
        status = process.wait(timeout=max(0, deadline - time.monotonic()))
    except (Empty, subprocess.TimeoutExpired) as exc:
        raise IntakeError("portal detail timed out") from exc
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if status != 0:
        raise IntakeError(f"portal detail exited {status}")
    return output


def _read_portal(slug, url):
    _check_url(url)
    if not PORTAL_SLUG.fullmatch(slug):
        raise IntakeError("invalid portal skill slug")
    skills = fetch_page.ROOT.resolve() / ".agents" / "skills"
    portal = skills / slug
    manifest = (portal / "SKILL.md").resolve()
    entry = (portal / "cli" / "src" / "cli.ts").resolve()
    cli_dir = (portal / "cli").resolve()
    if (skills.resolve() != skills or portal.resolve() != portal
            or not manifest.is_relative_to(portal) or not manifest.is_file()
            or not cli_dir.is_relative_to(portal)
            or not entry.is_relative_to(cli_dir) or not entry.is_file()):
        raise IntakeError("portal skill or CLI is missing or resolves outside its skill directory")

    # A Windows batch shim can invoke the system shell even with shell=False.
    bun = shutil.which("bun.exe" if os.name == "nt" else "bun")
    if bun is None or (os.name == "nt" and Path(bun).suffix.lower() != ".exe"):
        raise IntakeError("the Bun executable is required for portal detail")
    return _portal_output(
        [bun, "run", str(entry), "detail", url, "--format", "plain"], cli_dir
    ).decode("utf-8", errors="replace")


def _receipt(cleaned, findings, kind, url):
    data = {
        "schema": "posting_receipt.v1",
        "sha256": hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
        "verdict": findings["verdict"],
        "counts": {
            "hidden_blocks": len(findings["hidden_blocks"]),
            "instruction_lines": len(findings["instruction_like"]),
            "hidden_urls": len(findings["hidden_urls"]),
            "invisible_chars": sum(findings["invisible_chars"].values()),
            "invisible_text": len(findings["invisible_text"]),
            "mixed_script_words": len(findings["homoglyph_runs"]),
        },
        "source_kind": kind,
        "source_url": url,
        "cleaned_text": cleaned,
    }
    directory = _temp_root() / "ai-job-search-receipts"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.resolve() != directory:
        raise IntakeError("receipt directory resolves outside its expected location")
    fd, name = tempfile.mkstemp(prefix=".posting-", suffix=".tmp", dir=directory)
    temporary = Path(name)
    receipt = directory / (temporary.stem.lstrip(".") + ".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, receipt)
    finally:
        temporary.unlink(missing_ok=True)
    return receipt


def _parse_args(argv):
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    common.add_argument("--json", action="store_true", help="render findings as JSON")
    common.add_argument("--no-receipt", action="store_true")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="kind", required=True)
    url = commands.add_parser("url", parents=[common], allow_abbrev=False)
    url.add_argument("url")
    file = commands.add_parser("file", parents=[common], allow_abbrev=False)
    file.add_argument("--in", dest="path", type=Path, required=True)
    mode = file.add_mutually_exclusive_group()
    mode.add_argument("--text", action="store_const", const="text", dest="mode")
    mode.add_argument("--html", action="store_const", const="html", dest="mode")
    file.set_defaults(mode="auto")
    file.add_argument("--consume", action="store_true")
    portal = commands.add_parser("portal", parents=[common], allow_abbrev=False)
    portal.add_argument("slug")
    portal.add_argument("--url", required=True)
    args = parser.parse_args(argv)
    if args.max_chars < 1:
        parser.error("--max-chars must be positive")
    return args


def main(argv=None):
    posting_guard._force_utf8_output()
    args = _parse_args(argv)
    try:
        if args.kind == "url":
            raw, mode = _read_url(args.url), "html"
        elif args.kind == "portal":
            raw, mode = _read_portal(args.slug, args.url), "text"
        else:
            raw, mode = _read_file(args.path, args.mode, args.consume), args.mode
        cleaned, findings = posting_guard.guard(raw, mode)
        receipt = None
        if cleaned and not args.no_receipt:
            receipt = _receipt(cleaned, findings, args.kind, getattr(args, "url", None))
    except (AcquisitionRefused, fetch_page.RobotsRefused) as exc:
        print(f"fetch_and_gate: acquisition_refused: {exc}", file=sys.stderr)
        return 1
    except (IntakeError, fetch_page.TransportError, OSError, ValueError, RuntimeError) as exc:
        print(f"fetch_and_gate: {exc}", file=sys.stderr)
        return 2

    print(findings["verdict"])
    print("--- findings ---")
    print(json.dumps(findings, ensure_ascii=False, indent=2) if args.json
          else posting_guard._plain_findings(findings))
    if receipt:
        print(f"receipt={receipt}")
    print("--- text ---")
    print(cleaned[:args.max_chars])
    if len(cleaned) > args.max_chars:
        suffix = "; full cleaned text in receipt" if receipt else ""
        print(f"... [truncated at {args.max_chars} chars{suffix}]")
    return 0 if cleaned else 1


if __name__ == "__main__":
    sys.exit(main())
