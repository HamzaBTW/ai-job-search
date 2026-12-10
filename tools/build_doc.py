#!/usr/bin/env python3
"""Compile, verify, and clean a CV or cover letter in one deterministic command.

Encapsulates /apply Step 5 (compile -> verify_pdf -> verify_layout -> clean
intermediate artifacts) behind a single pre-approved CLI with no shell chaining,
no `cd &&`, no brace expansion, and no `rm -rf`.

Security properties (pinned by tests/test_build_doc.py):
  * Fixed compiler enum only (`auto`, `lualatex`, `xelatex`, `typst`). No flag
    accepts an arbitrary command string, so pre-approving `build_doc.py` cannot
    execute arbitrary programs.
  * Source path confinement: `--source` must resolve to a real non-symlink
    `.tex` or `.typ` file inside this workspace's `cv/` or `cover_letters/`.
  * Dump-text path confinement: `--dump-text`, when supplied, is validated by
    `verify_pdf.check_dump_target()` (`.txt` non-symlink inside `cv/` or
    `cover_letters/`).
  * Sandbox-safe TeX cache fallback: if a restricted sandbox blocks writes to
    the default user TeX/MiKTeX font cache, retries once with isolated cache
    environment variables in system temp (or an ephemeral gitignored `build/`
    subdirectory that is removed before exit).
  * Structured JSON stdout (UTF-8 regardless of host ANSI code page).

Exit codes:
  0  compiled, verified (`verify_pdf` passed; `verify_layout` clean or skipped
     when Poppler `pdftotext -bbox` is absent), and intermediate files cleaned.
  1  compile failure, `verify_pdf` failure, or `verify_layout` geometry problem.
  2  bad arguments, path confinement refusal, or missing compiler executable.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_layout  # noqa: E402
import verify_pdf  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DOC_DIRS = ("cv", "cover_letters")
ALLOWED_EXTENSIONS = (".tex", ".typ")
COMPILERS = ("auto", "lualatex", "xelatex", "typst")
COMPILE_TIMEOUT_SECONDS = 180
MAX_ERROR_LINES = 25
MAX_ERROR_CHARS = 4000

INTERMEDIATE_SUFFIXES = (
    ".aux",
    ".log",
    ".out",
    ".fls",
    ".fdb_latexmk",
    ".synctex.gz",
    ".synctex(busy)",
    ".xdv",
    ".nav",
    ".snm",
    ".toc",
    ".bbl",
    ".blg",
)

CACHE_DENIED_RE = re.compile(
    r"permission denied|access is denied|writable cache|luaotfload|"
    r"miktex.*(?:denied|error 5|appdata|directory)|cannot create directory|"
    r"winregistry\.cpp|fresh tex installation",
    re.IGNORECASE,
)
FILE_LINE_ERROR_RE = re.compile(r"^[^:\r\n]+:\d+:\s+.+")
MISSING_LATEX_FILE_RE = re.compile(r"! LaTeX Error: File `([^']+)' not found")


class RefusalError(Exception):
    """Input or environment refusal (exit 2)."""


def _force_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _has_symlink_component(path: Path, stop_at: Path) -> bool:
    current = Path(os.path.abspath(path))
    stop = Path(os.path.abspath(stop_at))
    while True:
        if current.is_symlink():
            return True
        if current == stop or current.parent == current:
            return stop.is_symlink()
        current = current.parent


def validate_source(source_arg: Path, root: Path = ROOT) -> tuple[Path, str]:
    """Return `(resolved_source, doc_dir_name)` or raise `RefusalError`."""
    root_resolved = root.resolve()
    candidate = source_arg if source_arg.is_absolute() else (root / source_arg)
    if _has_symlink_component(candidate, root):
        raise RefusalError(f"refusing symlinked source path: {source_arg}")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise RefusalError(f"source file not found: {source_arg}") from exc
    if not resolved.is_file():
        raise RefusalError(f"source is not a regular file: {source_arg}")
    suffix = resolved.suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise RefusalError(
            f"unsupported source extension {suffix!r}; expected one of {', '.join(ALLOWED_EXTENSIONS)}"
        )
    for doc_dir in DOC_DIRS:
        dir_path = root / doc_dir
        if dir_path.is_symlink():
            continue
        dir_resolved = dir_path.resolve()
        if resolved.parent == dir_resolved:
            return resolved, doc_dir
    raise RefusalError(
        f"--source must be a direct file inside {' or '.join(f'{d}/' for d in DOC_DIRS)}: {source_arg}"
    )


def resolve_compiler_choice(choice: str, doc_dir: str, suffix: str) -> str:
    if choice not in COMPILERS:
        raise RefusalError(f"unknown compiler {choice!r}")
    if choice == "auto":
        if suffix == ".typ":
            return "typst"
        return "lualatex" if doc_dir == "cv" else "xelatex"
    if choice == "typst" and suffix != ".typ":
        raise RefusalError("compiler 'typst' requires a .typ source file")
    if choice in ("lualatex", "xelatex") and suffix != ".tex":
        raise RefusalError(f"compiler {choice!r} requires a .tex source file")
    return choice


def find_compiler_binary(compiler: str) -> str:
    if os.name == "nt":
        found = shutil.which(f"{compiler}.exe") or shutil.which(compiler)
        if not found or Path(found).suffix.lower() != ".exe":
            raise RefusalError(f"required compiler '{compiler}.exe' was not found on PATH")
        return found
    found = shutil.which(compiler)
    if not found:
        raise RefusalError(f"required compiler '{compiler}' was not found on PATH")
    return found


def build_compiler_argv(compiler: str, binary: str, source: Path, pdf_path: Path) -> list[str]:
    if compiler in ("lualatex", "xelatex"):
        return [
            binary,
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-file-line-error",
            source.name,
        ]
    if compiler == "typst":
        return [binary, "compile", source.name, pdf_path.name]
    raise RefusalError(f"unsupported compiler {compiler!r}")


def extract_compile_errors(log_text: str, stream_text: str) -> tuple[list[str], str | None]:
    """Extract concise actionable error lines and an optional missing LaTeX filename."""
    combined = "\n".join(part for part in (log_text, stream_text) if part)
    missing_match = MISSING_LATEX_FILE_RE.search(combined)
    missing_file = missing_match.group(1) if missing_match else None

    lines = [line.rstrip() for line in combined.splitlines()]
    extracted: list[str] = []
    seen: set[str] = set()

    def add(line: str) -> None:
        cleaned = line.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        extracted.append(cleaned)

    i = 0
    while i < len(lines) and len(extracted) < MAX_ERROR_LINES:
        raw = lines[i].strip()
        if raw.startswith("!"):
            add(raw)
            for offset in (1, 2):
                if i + offset < len(lines):
                    nxt = lines[i + offset].strip()
                    if nxt and not nxt.startswith("Here is how much of"):
                        add(nxt)
            i += 1
            continue
        if FILE_LINE_ERROR_RE.match(raw) or raw.lower().startswith(("error:", "fatal:")):
            add(raw)
        i += 1

    if not extracted:
        tail = [line.strip() for line in lines if line.strip()][-10:]
        for item in tail:
            add(item)

    capped: list[str] = []
    total = 0
    for item in extracted[:MAX_ERROR_LINES]:
        if total + len(item) > MAX_ERROR_CHARS:
            break
        capped.append(item)
        total += len(item) + 1
    return capped, missing_file


def _probe_writable_dir(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".probe-", suffix=".tmp", dir=directory)
        os.close(fd)
        Path(probe).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _seed_miktex_portable_cache(cache_dir: Path, binary: str, env: dict[str, str]) -> None:
    """Configure registry-free MiKTeX startup and seed caches when Windows sandboxes block HKCU/AppData."""
    bin_path = Path(binary).resolve()
    # Standard MiKTeX layout: <install_root>/miktex/bin/<arch>/<engine>.exe
    install_root: Path | None = None
    for parent in bin_path.parents:
        if (parent / "miktex" / "config").is_dir():
            install_root = parent
            break
    if install_root is None:
        return

    miktex_cfg = cache_dir / "miktex-config"
    miktex_data = cache_dir / "miktex-data"
    miktex_cfg.mkdir(parents=True, exist_ok=True)
    miktex_data.mkdir(parents=True, exist_ok=True)

    # Seed prebuilt formats and font caches from %LOCALAPPDATA%\MiKTeX when readable.
    marker = cache_dir / ".miktex-seeded-v1"
    local_app = os.environ.get("LOCALAPPDATA")
    if not marker.exists() and local_app:
        src_root = Path(local_app) / "MiKTeX"
        for rel in ("miktex/data", "fontconfig", "luatex-cache"):
            src_dir = src_root / rel
            dst_dir = miktex_data / rel
            if src_dir.is_dir() and not dst_dir.exists():
                try:
                    shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)
                except OSError:
                    pass

    startup_ini = cache_dir / "miktexstartup.ini"
    startup_ini.write_text(
        "[Auto]\n"
        "Config=Portable\n\n"
        "[Paths]\n"
        f"UserConfig={miktex_cfg}\n"
        f"UserData={miktex_data}\n"
        f"UserInstall={install_root}\n",
        encoding="utf-8",
    )
    env["MIKTEX_USERSTARTUPFILE"] = str(startup_ini)
    env["MIKTEX_USERCONFIG"] = str(miktex_cfg)
    env["MIKTEX_USERDATA"] = str(miktex_data)
    # luaotfload on Windows MiKTeX requires POSIX forward slashes in TEXMFCACHE/TEXMFVAR
    # and benefits from the seeded luatex-cache inside miktex_data.
    env["TEXMFCACHE"] = miktex_data.as_posix()
    env["TEXMFVAR"] = miktex_data.as_posix()

    if not marker.exists():
        initexmf = bin_path.with_name("initexmf.exe" if os.name == "nt" else "initexmf")
        if initexmf.is_file():
            try:
                subprocess.run(
                    [str(initexmf), "--update-fndb"],
                    env=env,
                    shell=False,
                    capture_output=True,
                    timeout=60,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            marker.write_text("ok\n", encoding="utf-8")
        except OSError:
            pass


def _isolated_cache_env(
    source: Path, root: Path, binary: str | None = None
) -> tuple[dict[str, str], Path | None]:
    """Build an isolated TeX cache env; returns `(env, ephemeral_dir_to_delete)`."""
    env = dict(os.environ)
    temp_root = Path(tempfile.gettempdir())
    cache_dir: Path | None = None
    ephemeral_cleanup: Path | None = None

    try:
        resolved_temp = temp_root.resolve()
        in_repo = resolved_temp.is_relative_to(root.resolve())
    except OSError:
        in_repo = True

    if not in_repo:
        candidate = temp_root / "ai-job-search-texcache"
        if _probe_writable_dir(candidate):
            cache_dir = candidate.resolve()

    if cache_dir is None:
        build_dir = source.parent / "build"
        ephemeral = build_dir / f".texcache-{os.getpid()}"
        if _probe_writable_dir(ephemeral):
            cache_dir = ephemeral.resolve()
            ephemeral_cleanup = ephemeral

    if cache_dir is not None:
        texmf_var = cache_dir / "texmf-var"
        texmf_cache = cache_dir / "texmf-cache"
        miktex_data = cache_dir / "miktex-data"
        for sub in (texmf_var, texmf_cache, miktex_data):
            sub.mkdir(parents=True, exist_ok=True)
        env["TEXMFVAR"] = texmf_var.as_posix()
        env["TEXMFCACHE"] = texmf_cache.as_posix()
        env["MIKTEX_USERDATA"] = str(miktex_data)
        if os.name == "nt" and binary and "miktex" in binary.lower():
            _seed_miktex_portable_cache(cache_dir, binary, env)
    return env, ephemeral_cleanup


def _run_compiler_once(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=COMPILE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return 124, f"compiler timed out after {COMPILE_TIMEOUT_SECONDS}s"
    except OSError as exc:
        return 127, str(exc)
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    return proc.returncode, combined


def clean_intermediate_artifacts(
    source: Path, root: Path, remove_created_build_dir: bool
) -> list[str]:
    """Delete LaTeX/build intermediates beside `source`; never touch source or PDF."""
    cleaned: list[str] = []
    stem = source.stem
    parent = source.parent
    for suffix in INTERMEDIATE_SUFFIXES:
        candidate = parent / f"{stem}{suffix}"
        if candidate.is_symlink() or candidate.is_file():
            try:
                candidate.unlink()
                cleaned.append(_rel_posix(candidate, root))
            except OSError:
                pass
    build_dir = parent / "build"
    if remove_created_build_dir and build_dir.exists() and not build_dir.is_symlink():
        try:
            if build_dir.resolve().parent == parent.resolve():
                shutil.rmtree(build_dir)
                cleaned.append(_rel_posix(build_dir, root))
        except OSError:
            pass
    return sorted(cleaned)


def run_layout_check(pdf_path: Path) -> dict:
    try:
        pages = verify_layout.parse_pdf(pdf_path)
    except RuntimeError as exc:
        return {"status": "skipped", "reason": str(exc), "problems": []}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        problems = verify_layout.report(pdf_path, pages)
    return {
        "status": "problems" if problems else "clean",
        "problems": problems,
    }


def render_preview_pngs(pdf_path: Path, root: Path) -> dict:
    binary_name = "pdftoppm.exe" if os.name == "nt" else "pdftoppm"
    pdftoppm = shutil.which(binary_name) or shutil.which("pdftoppm")
    if not pdftoppm or (os.name == "nt" and Path(pdftoppm).suffix.lower() != ".exe"):
        return {"rendered_pngs": [], "render_skipped": "pdftoppm not found on PATH"}
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(root.resolve()):
        return {"rendered_pngs": [], "render_skipped": "system temp resolves inside repo"}
    try:
        out_dir = Path(tempfile.mkdtemp(prefix=f"doc-preview-{pdf_path.stem}-", dir=temp_root))
        prefix = out_dir / "page"
        subprocess.run(
            [pdftoppm, "-png", "-r", "144", str(pdf_path), str(prefix)],
            check=True,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"rendered_pngs": [], "render_skipped": str(exc)}
    pngs = [str(p) for p in sorted(out_dir.glob("page*.png"))]
    return {"rendered_pngs": pngs}


def build_document(
    source_arg: Path,
    root: Path = ROOT,
    compiler_choice: str = "auto",
    expected_pages: int | None = None,
    min_chars: int = 1,
    required_text: list[str] | tuple[str, ...] = (),
    dump_text_arg: Path | None = None,
    ascii_dates: bool = False,
    skip_layout: bool = False,
    render_png: bool = False,
) -> tuple[int, dict]:
    root = root.resolve()
    source, doc_dir = validate_source(source_arg, root=root)
    compiler = resolve_compiler_choice(compiler_choice, doc_dir, source.suffix.lower())

    dump_path: Path | None = None
    if dump_text_arg is not None:
        candidate_dump = dump_text_arg if dump_text_arg.is_absolute() else (root / dump_text_arg)
        reason = verify_pdf.check_dump_target(candidate_dump, root=root)
        if reason:
            raise RefusalError(f"--dump-text {dump_text_arg}: {reason}")
        dump_path = candidate_dump

    binary = find_compiler_binary(compiler)
    pdf_path = source.with_suffix(".pdf")
    log_path = source.with_suffix(".log")
    build_dir_existed = (source.parent / "build").exists()

    # Never leave a stale PDF behind if this compile fails.
    if pdf_path.is_symlink() or pdf_path.is_file():
        pdf_path.unlink(missing_ok=True)

    argv = build_compiler_argv(compiler, binary, source, pdf_path)
    used_isolated_cache = False
    ephemeral_cache: Path | None = None
    try:
        rc, stream_text = _run_compiler_once(argv, cwd=source.parent)
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        if (rc != 0 or not pdf_path.is_file()) and compiler in ("lualatex", "xelatex"):
            if CACHE_DENIED_RE.search(f"{log_text}\n{stream_text}"):
                pdf_path.unlink(missing_ok=True)
                iso_env, ephemeral_cache = _isolated_cache_env(source, root, binary=binary)
                used_isolated_cache = True
                rc, stream_text = _run_compiler_once(argv, cwd=source.parent, env=iso_env)
                log_text = (
                    log_path.read_text(encoding="utf-8", errors="replace")
                    if log_path.is_file()
                    else ""
                )
    finally:
        if ephemeral_cache is not None:
            shutil.rmtree(ephemeral_cache, ignore_errors=True)

    if rc != 0 or not pdf_path.is_file():
        errors, missing_pkg = extract_compile_errors(log_text, stream_text)
        pdf_path.unlink(missing_ok=True)
        cleaned = clean_intermediate_artifacts(source, root, not build_dir_existed)
        payload: dict = {
            "ok": False,
            "stage": "compile",
            "source": _rel_posix(source, root),
            "compiler": compiler,
            "isolated_cache": used_isolated_cache,
            "compile_errors": errors,
            "cleaned_artifacts": cleaned,
        }
        if missing_pkg:
            payload["missing_latex_file"] = missing_pkg
        return 1, payload

    cleaned = clean_intermediate_artifacts(source, root, not build_dir_existed)

    try:
        extractor, extracted_text, actual_pages = verify_pdf.verify_pdf(
            pdf_path,
            expected_pages=expected_pages,
            min_chars=min_chars,
            required_text=required_text,
            dump_text=dump_path,
            ascii_dates=ascii_dates,
        )
    except verify_pdf.VerificationError as exc:
        return 1, {
            "ok": False,
            "stage": "verify_pdf",
            "source": _rel_posix(source, root),
            "pdf": _rel_posix(pdf_path, root),
            "compiler": compiler,
            "isolated_cache": used_isolated_cache,
            "error": str(exc),
            "dump_text": _rel_posix(dump_path, root) if dump_path and dump_path.is_file() else None,
            "cleaned_artifacts": cleaned,
        }

    layout = (
        {"status": "skipped", "reason": "--skip-layout requested", "problems": []}
        if skip_layout
        else run_layout_check(pdf_path)
    )
    if layout["status"] == "problems":
        return 1, {
            "ok": False,
            "stage": "verify_layout",
            "source": _rel_posix(source, root),
            "pdf": _rel_posix(pdf_path, root),
            "compiler": compiler,
            "isolated_cache": used_isolated_cache,
            "extractor": extractor,
            "pages": actual_pages,
            "expected_pages": expected_pages,
            "layout": layout,
            "dump_text": _rel_posix(dump_path, root) if dump_path else None,
            "cleaned_artifacts": cleaned,
        }

    result: dict = {
        "ok": True,
        "source": _rel_posix(source, root),
        "pdf": _rel_posix(pdf_path, root),
        "compiler": compiler,
        "isolated_cache": used_isolated_cache,
        "extractor": extractor,
        "pages": actual_pages,
        "expected_pages": expected_pages,
        "ascii_dates_checked": ascii_dates,
        "text_chars": len(verify_pdf.normalize_text(extracted_text)),
        "layout": layout,
        "dump_text": _rel_posix(dump_path, root) if dump_path else None,
        "cleaned_artifacts": cleaned,
    }
    if render_png:
        result.update(render_preview_pngs(pdf_path, root))
    return 0, result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_doc.py",
        description="Compile, verify, and clean a CV or cover letter in one command.",
        allow_abbrev=False,
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--source",
        type=Path,
        help="path to the .tex or .typ source file inside cv/ or cover_letters/",
    )
    target.add_argument(
        "--clean-dump",
        type=Path,
        help="remove a previously dumped ATS .txt file inside cv/ or cover_letters/",
    )
    parser.add_argument(
        "--compiler",
        choices=COMPILERS,
        default="auto",
        help="fixed compiler choice (default: auto -> lualatex for cv/*.tex, xelatex for cover_letters/*.tex, typst for *.typ)",
    )
    parser.add_argument("--pages", type=int, default=None, help="required exact PDF page count")
    parser.add_argument(
        "--min-chars",
        type=int,
        default=1,
        help="minimum normalized text-layer characters (default: 1)",
    )
    parser.add_argument(
        "--contains",
        action="append",
        default=[],
        help="text that must appear in the extracted text layer (repeatable)",
    )
    parser.add_argument(
        "--dump-text",
        type=Path,
        default=None,
        help="write extracted ATS text layer to this .txt path inside cv/ or cover_letters/",
    )
    parser.add_argument(
        "--ascii-dates",
        action="store_true",
        help="fail if the raw text layer contains a year joined to a Unicode dash",
    )
    parser.add_argument(
        "--skip-layout",
        action="store_true",
        help="skip verify_layout geometry thresholds (for custom templates with non-stock margins)",
    )
    parser.add_argument(
        "--render-png",
        action="store_true",
        help="render preview PNG(s) into system temp via pdftoppm when available",
    )
    return parser


def main(argv: list[str] | None = None, *, root: Path = ROOT) -> int:
    _force_utf8_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    resolved_root = root.resolve()
    if args.clean_dump is not None:
        candidate = args.clean_dump if args.clean_dump.is_absolute() else (resolved_root / args.clean_dump)
        reason = verify_pdf.check_dump_target(candidate, root=resolved_root)
        if reason:
            print(
                json.dumps(
                    {"ok": False, "stage": "refused", "error": f"--clean-dump {args.clean_dump}: {reason}"},
                    ensure_ascii=False,
                )
            )
            return 2
        removed = False
        if candidate.is_file():
            candidate.unlink()
            removed = True
        print(
            json.dumps(
                {"ok": True, "cleaned_dump": _rel_posix(candidate, resolved_root), "removed": removed},
                ensure_ascii=False,
            )
        )
        return 0
    if args.pages is not None and args.pages < 1:
        print(json.dumps({"ok": False, "stage": "args", "error": "--pages must be >= 1"}, ensure_ascii=False))
        return 2
    if args.min_chars < 0:
        print(json.dumps({"ok": False, "stage": "args", "error": "--min-chars must be >= 0"}, ensure_ascii=False))
        return 2
    try:
        code, payload = build_document(
            source_arg=args.source,
            root=resolved_root,
            compiler_choice=args.compiler,
            expected_pages=args.pages,
            min_chars=args.min_chars,
            required_text=args.contains,
            dump_text_arg=args.dump_text,
            ascii_dates=args.ascii_dates,
            skip_layout=args.skip_layout,
            render_png=args.render_png,
        )
    except RefusalError as exc:
        print(json.dumps({"ok": False, "stage": "refused", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(payload, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
