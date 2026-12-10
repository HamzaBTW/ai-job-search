"""Unit and contract tests for tools/build_doc.py."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
import build_doc  # noqa: E402
import verify_layout  # noqa: E402


class BuildDocSecurityAndContractTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "cv").mkdir()
        (self.root / "cover_letters").mkdir()

    def test_isolated_python_mode_imports_and_runs_help(self):
        proc = subprocess.run(
            [sys.executable, "-I", str(TOOLS / "build_doc.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--source", proc.stdout)

    def test_cp1252_piped_stdout_writes_utf8_json(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        proc = subprocess.run(
            [
                sys.executable,
                str(TOOLS / "build_doc.py"),
                "--source",
                "cv/main_Яндекс_腾讯_Żabka.tex",
            ],
            env=env,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn(b"UnicodeEncodeError", proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertIn("Яндекс", payload["error"])

    def test_refuses_paths_outside_cv_or_cover_letters_and_bad_extensions(self):
        outside = self.root / "outside.tex"
        outside.write_text("\\documentclass{article}", encoding="utf-8")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.validate_source(outside, root=self.root)

        bad_ext = self.root / "cv" / "script.py"
        bad_ext.write_text("print(1)", encoding="utf-8")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.validate_source(bad_ext, root=self.root)

        nested = self.root / "cv" / "sub" / "main_acme.tex"
        nested.parent.mkdir()
        nested.write_text("\\documentclass{article}", encoding="utf-8")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.validate_source(nested, root=self.root)

    def test_auto_compiler_selection_and_fixed_enum_mismatches(self):
        self.assertEqual(build_doc.resolve_compiler_choice("auto", "cv", ".tex"), "lualatex")
        self.assertEqual(
            build_doc.resolve_compiler_choice("auto", "cover_letters", ".tex"), "xelatex"
        )
        self.assertEqual(build_doc.resolve_compiler_choice("auto", "cv", ".typ"), "typst")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.resolve_compiler_choice("typst", "cv", ".tex")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.resolve_compiler_choice("lualatex", "cv", ".typ")
        with self.assertRaises(build_doc.RefusalError):
            build_doc.resolve_compiler_choice("sh -c evil", "cv", ".tex")

    def test_no_arbitrary_command_flag_exists_on_cli(self):
        for flag, value in (("--cmd", "whoami"), ("--root", str(self.root))):
            with self.subTest(flag=flag):
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(TOOLS / "build_doc.py"),
                        "--source",
                        "cv/main_example.tex",
                        flag,
                        value,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertNotEqual(proc.returncode, 0)

    def test_render_preview_pngs_handles_mkdtemp_permission_error(self):
        pdf = self.root / "cv" / "main_acme_role.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        fake_bin = "C:\\tools\\pdftoppm.exe" if os.name == "nt" else "/usr/bin/pdftoppm"
        with (
            mock.patch.object(build_doc.shutil, "which", return_value=fake_bin),
            mock.patch.object(
                build_doc.tempfile, "mkdtemp", side_effect=PermissionError("temp blocked")
            ),
        ):
            result = build_doc.render_preview_pngs(pdf, self.root)
        self.assertEqual(result["rendered_pngs"], [])
        self.assertIn("temp blocked", result["render_skipped"])

    def test_compile_verify_and_clean_happy_path_with_mocked_compiler(self):
        tex = self.root / "cv" / "main_acme_role.tex"
        tex.write_text("\\documentclass{moderncv}", encoding="utf-8")
        # Plant a stale PDF and intermediate artifacts to ensure fresh build + cleanup.
        stale_pdf = tex.with_suffix(".pdf")
        stale_pdf.write_bytes(b"stale")
        dump_txt = self.root / "cv" / "main_acme_role.txt"

        def fake_compile(argv, cwd, env=None):
            self.assertEqual(cwd, self.root / "cv")
            self.assertEqual(argv[-1], "main_acme_role.tex")
            for ext in (".aux", ".log", ".out", ".synctex.gz"):
                (cwd / f"main_acme_role{ext}").write_text("temp", encoding="utf-8")
            (cwd / "build").mkdir(exist_ok=True)
            (cwd / "build" / "junk.tmp").write_text("junk", encoding="utf-8")
            (cwd / "main_acme_role.pdf").write_bytes(b"%PDF-1.4 fake")
            return 0, "Output written on main_acme_role.pdf (2 pages)."

        fake_pages = [
            verify_layout.Page(
                height=842.0,
                lines=[
                    verify_layout.Line(
                        top=float(y),
                        bottom=float(y + 12),
                        left=60.0,
                        height=12.0,
                        text=f"Line {y}",
                    )
                    for y in range(70, 720, 40)
                ],
            ),
            verify_layout.Page(
                height=842.0,
                lines=[
                    verify_layout.Line(
                        top=float(y),
                        bottom=float(y + 12),
                        left=60.0,
                        height=12.0,
                        text=f"Page 2 line {y}",
                    )
                    for y in range(70, 640, 40)
                ],
            ),
        ]

        with (
            mock.patch.object(build_doc, "find_compiler_binary", return_value="/usr/bin/lualatex"),
            mock.patch.object(build_doc, "_run_compiler_once", side_effect=fake_compile),
            mock.patch.object(
                build_doc.verify_pdf,
                "extract_text_layer",
                return_value=("Jane Doe\n2021-2024\njane@example.com\n", 2, "pypdf"),
            ),
            mock.patch.object(build_doc.verify_layout, "parse_pdf", return_value=fake_pages),
        ):
            code, payload = build_doc.build_document(
                source_arg=Path("cv/main_acme_role.tex"),
                root=self.root,
                expected_pages=2,
                dump_text_arg=Path("cv/main_acme_role.txt"),
                ascii_dates=True,
            )

        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["pages"], 2)
        self.assertEqual(payload["layout"]["status"], "clean")
        self.assertTrue(stale_pdf.is_file())
        self.assertTrue(dump_txt.is_file())
        for ext in (".aux", ".log", ".out", ".synctex.gz"):
            self.assertFalse((self.root / "cv" / f"main_acme_role{ext}").exists())
        self.assertFalse((self.root / "cv" / "build").exists())

        # Verify --clean-dump removes the dumped .txt file cleanly and refuses non-.txt paths.
        rc = build_doc.main(["--clean-dump", "cv/main_acme_role.txt"], root=self.root)
        self.assertEqual(rc, 0)
        self.assertFalse(dump_txt.exists())
        rc_refused = build_doc.main(["--clean-dump", "cv/main_acme_role.tex"], root=self.root)
        self.assertEqual(rc_refused, 2)
        self.assertTrue(tex.is_file())

    def test_sandbox_cache_denial_retries_with_isolated_cache_env(self):
        tex = self.root / "cv" / "main_sandbox_role.tex"
        tex.write_text("\\documentclass{moderncv}", encoding="utf-8")
        calls: list[dict[str, str] | None] = []

        def fake_compile(argv, cwd, env=None):
            calls.append(env)
            if len(calls) == 1:
                (cwd / "main_sandbox_role.log").write_text(
                    "luaotfload | db : Writable cache path could not be created: Permission denied\n"
                    "! LuaTeX error: font load failed.\n",
                    encoding="utf-8",
                )
                return 1, "Access is denied"
            self.assertIsNotNone(env)
            assert env is not None
            self.assertIn("TEXMFCACHE", env)
            self.assertIn("TEXMFVAR", env)
            self.assertIn("MIKTEX_USERDATA", env)
            (cwd / "main_sandbox_role.pdf").write_bytes(b"%PDF-1.4 ok")
            return 0, "ok"

        with (
            mock.patch.object(build_doc, "find_compiler_binary", return_value="/usr/bin/lualatex"),
            mock.patch.object(build_doc, "_run_compiler_once", side_effect=fake_compile),
            mock.patch.object(
                build_doc.verify_pdf,
                "extract_text_layer",
                return_value=("Clean text 2022-2024", 1, "pypdf"),
            ),
            mock.patch.object(
                build_doc.verify_layout,
                "parse_pdf",
                side_effect=RuntimeError("pdftotext -bbox unavailable"),
            ),
        ):
            code, payload = build_doc.build_document(
                source_arg=tex,
                root=self.root,
                expected_pages=1,
                ascii_dates=True,
            )

        self.assertEqual(code, 0, payload)
        self.assertEqual(len(calls), 2)
        self.assertTrue(payload["isolated_cache"])
        self.assertEqual(payload["layout"]["status"], "skipped")

    def test_failed_compile_removes_stale_pdf_and_extracts_compact_errors(self):
        tex = self.root / "cover_letters" / "cover_acme_role.tex"
        tex.write_text("\\documentclass{cover}", encoding="utf-8")
        pdf = tex.with_suffix(".pdf")
        pdf.write_bytes(b"stale-pdf")

        def failing_compile(argv, cwd, env=None):
            noise = "\n".join(f"Package info line {i}" for i in range(400))
            (cwd / "cover_acme_role.log").write_text(
                noise
                + "\n! LaTeX Error: File `needspace.sty' not found.\n"
                + "Type X to quit or <RETURN> to proceed,\n"
                + "cover_acme_role.tex:14: Emergency stop.\n",
                encoding="utf-8",
            )
            (cwd / "cover_acme_role.aux").write_text("aux", encoding="utf-8")
            return 1, ""

        with (
            mock.patch.object(build_doc, "find_compiler_binary", return_value="/usr/bin/xelatex"),
            mock.patch.object(build_doc, "_run_compiler_once", side_effect=failing_compile),
        ):
            code, payload = build_doc.build_document(source_arg=tex, root=self.root)

        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["stage"], "compile")
        self.assertEqual(payload["missing_latex_file"], "needspace.sty")
        self.assertTrue(
            any("needspace.sty" in line for line in payload["compile_errors"]),
            payload["compile_errors"],
        )
        self.assertLessEqual(len(payload["compile_errors"]), build_doc.MAX_ERROR_LINES)
        self.assertFalse(pdf.exists(), "stale PDF must never survive a failed compile")
        self.assertFalse((self.root / "cover_letters" / "cover_acme_role.aux").exists())
        self.assertFalse((self.root / "cover_letters" / "cover_acme_role.log").exists())

    @unittest.skipUnless(
        shutil.which("xelatex.exe" if os.name == "nt" else "xelatex"),
        "requires local xelatex installation",
    )
    def test_live_xelatex_compile_on_cover_letter_copy(self):
        # Copy real cover_letters assets into temp workspace and compile end-to-end.
        shutil.copytree(REPO / "cover_letters", self.root / "cover_letters", dirs_exist_ok=True)
        src = self.root / "cover_letters" / "cover_test_engineer.tex"
        shutil.copyfile(self.root / "cover_letters" / "cover_example.tex", src)
        code, payload = build_doc.build_document(
            source_arg=Path("cover_letters/cover_test_engineer.tex"),
            root=self.root,
            expected_pages=1,
        )
        self.assertEqual(code, 0, payload)
        self.assertTrue((self.root / "cover_letters" / "cover_test_engineer.pdf").is_file())
        self.assertFalse((self.root / "cover_letters" / "cover_test_engineer.aux").exists())
        self.assertFalse((self.root / "cover_letters" / "cover_test_engineer.log").exists())


if __name__ == "__main__":
    unittest.main()
