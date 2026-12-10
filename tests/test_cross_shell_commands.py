"""Exercise workflow commands and private handoffs across shells."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TOOLS = (
    "rank_state.py", "scrape_state.py", "job_key.py", "fetch_page.py",
    "posting_guard.py", "verify_pdf.py", "verify_layout.py",
)
WORKFLOWS = (
    ".claude/commands/apply.md",
    ".claude/commands/rank.md",
    ".claude/commands/outcome.md",
    ".claude/commands/interview.md",
    ".claude/skills/job-scraper/SKILL.md",
    ".claude/skills/upskill/SKILL.md",
)
COMMAND = re.compile(r"^(?:python3? |bun |lualatex |xelatex |pdftotext |typst |cd |rm )")
SHELL_SYNTAX = re.compile(r"\$\{SCRATCHPAD|<<|\||&&|\{[^{}]*,[^{}]*\}|\brm\s+-[a-zA-Z]*r")
FENCE = chr(96) * 3
INLINE = re.compile(chr(96) + r"([^" + chr(96) + r"\n]+)" + chr(96))


def invoke(argv, cwd=ROOT, env=None):
    return subprocess.run(
        argv, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=15,
    )


class CrossShellCommands(unittest.TestCase):
    def check_help(self, argv):
        result = invoke(argv)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage:", result.stdout.lower())

    def test_help_in_isolated_python(self):
        for tool in TOOLS:
            with self.subTest(tool=tool):
                self.check_help([sys.executable, "-I", f"tools/{tool}", "--help"])

    def test_help_in_powershell_or_posix_sh(self):
        if os.name == "nt":
            shell = shutil.which("powershell") or shutil.which("pwsh")
            self.assertIsNotNone(shell, "Windows needs PowerShell for this check")
            python = "'" + sys.executable.replace("'", "''") + "'"
            for tool in TOOLS:
                with self.subTest(tool=tool):
                    command = f"& {python} -I 'tools/{tool}' --help; exit $LASTEXITCODE"
                    self.check_help([shell, "-NoProfile", "-NonInteractive", "-Command", command])
        else:
            for tool in TOOLS:
                with self.subTest(tool=tool):
                    command = shlex.join([sys.executable, "-I", f"tools/{tool}", "--help"])
                    self.check_help(["sh", "-c", command])

    def test_workflow_commands_avoid_shell_specific_syntax(self):
        for workflow in WORKFLOWS:
            fenced = False
            shell_block = False
            for line_no, line in enumerate((ROOT / workflow).read_text(encoding="utf-8").splitlines(), 1):
                line = line.strip()
                if line.startswith(FENCE):
                    if fenced:
                        fenced = shell_block = False
                    else:
                        fenced = True
                        shell_block = line[len(FENCE):] in {"bash", "sh", "shell", "powershell", "ps1"}
                    continue
                commands = [line] if shell_block or (fenced and COMMAND.match(line)) else []
                if not fenced:
                    commands = [span for span in INLINE.findall(line) if COMMAND.match(span)]
                for command in commands:
                    with self.subTest(workflow=workflow, line=line_no):
                        self.assertNotRegex(command, SHELL_SYNTAX)

    def test_agents_documents_capability_fallbacks(self):
        contract = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for rule in (
            "Cross-Runtime Compatibility & Capability Contract",
            "python\x60 on Windows",
            "python3\x60 on macOS and Linux",
            "one command per shell call",
            "Agent tool is unavailable",
            "cover every selected job",
            "[unverified - no web search]",
            "AskUserQuestion is unavailable",
            "numbered questions in plain text",
            "When visual PDF inspection is available",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, contract)


class ConsumedResults(unittest.TestCase):
    COMMANDS = (
        ("rank_state.py", "apply"), ("scrape_state.py", "candidates"), ("scrape_state.py", "store"),
    )

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cross shell ")
        self.addCleanup(temp.cleanup)
        fixture = Path(temp.name).resolve()
        self.root = fixture / "workspace"
        self.temp = fixture / "temp"
        self.postings = self.root / "documents" / "postings"
        for directory in (self.temp, self.postings, self.root / "tools"):
            directory.mkdir(parents=True)
        for name in ("rank_state.py", "scrape_state.py", "job_key.py", "posting_guard.py", "page_decode.py", "source_mix.py"):
            shutil.copyfile(ROOT / "tools" / name, self.root / "tools" / name)
        history = self.root / "job_scraper" / "seen_jobs.json"
        history.parent.mkdir()
        history.write_text('{"seen": {}}', encoding="utf-8")
        self.env = dict(os.environ, TEMP=str(self.temp), TMP=str(self.temp), TMPDIR=str(self.temp))

    def consume(self, tool, action, target, *, delete=True):
        argv = [sys.executable, "-I", f"tools/{tool}", action, "--results", str(target)]
        if delete:
            argv.append("--consume")
        return invoke(argv, self.root, self.env)

    def test_removes_postings_and_system_temp_inputs(self):
        for tool, action in self.COMMANDS:
            for directory in (self.postings, self.temp):
                with self.subTest(action=action, directory=directory):
                    target = directory / "results.json"
                    target.write_text("[]", encoding="utf-8")
                    result = self.consume(tool, action, target)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(target.exists())

    def test_removes_confined_input_after_invalid_json(self):
        for tool, action in self.COMMANDS:
            with self.subTest(action=action):
                target = self.postings / "results.json"
                target.write_text("{", encoding="utf-8")
                result = self.consume(tool, action, target)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot read", result.stderr)
                self.assertFalse(target.exists())

    def test_refuses_workspace_files_and_files_outside_both_roots(self):
        for target in (
            self.root / "results.json", self.root.parent / "results.json", self.postings / ".gitkeep",
        ):
            target.write_text("[]", encoding="utf-8")
            for tool, action in self.COMMANDS:
                with self.subTest(action=action, target=target):
                    result = self.consume(tool, action, target)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("--consume requires", result.stderr)
                    self.assertEqual(target.read_text(encoding="utf-8"), "[]")

    def test_read_without_consume_leaves_original(self):
        target = self.root / "results.json"
        target.write_text("[]", encoding="utf-8")
        for tool, action in self.COMMANDS:
            with self.subTest(action=action):
                result = self.consume(tool, action, target, delete=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(target.read_text(encoding="utf-8"), "[]")

    def test_refuses_hardlinked_inputs(self):
        original = self.root / "results.json"
        original.write_text("[]", encoding="utf-8")
        linked = self.postings / "results.json"
        try:
            os.link(original, linked)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"hardlinks are unavailable: {exc}")
        for tool, action in self.COMMANDS:
            with self.subTest(action=action):
                result = self.consume(tool, action, linked)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--consume requires", result.stderr)
                self.assertTrue(linked.samefile(original))

    def test_refuses_symlink_escape(self):
        outside = self.root / "results.json"
        outside.write_text("[]", encoding="utf-8")
        linked = self.postings / "results.json"
        try:
            linked.symlink_to(outside)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"symlinks are unavailable: {exc}")
        for tool, action in self.COMMANDS:
            with self.subTest(action=action):
                result = self.consume(tool, action, linked)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(linked.is_symlink())
                self.assertTrue(outside.is_file())


if __name__ == "__main__":
    unittest.main()
