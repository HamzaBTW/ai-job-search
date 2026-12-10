---
framework_version: 1.1.0
---

# Agent Guidelines: AI Job Search

This workspace is structured to manage job search activities, scraper tools, CVs, cover letters, and interview preparation.

## Thin-Pointer Design (Single Source of Truth)

To prevent duplication and configuration drift across different AI agent frameworks (Claude Code, Google Antigravity, Codex, Cursor, Gemini CLI, etc.), this workspace uses a unified thin-pointer design. All agent runtimes should load the canonical specifications and candidate profiles from the files and directories below:

1. **Personal Candidate Profile:**
   - The candidate profile, contact details, education, and target preferences are defined in [CLAUDE.md](CLAUDE.md) and the individual profile methodology files under [.claude/skills/job-application-assistant/](.claude/skills/job-application-assistant/) (specifically `01-*.md` etc.).
2. **Canonical Workflow Specifications:**
   - The step-by-step instructions and triggers for tasks (setup, scrape, rank, apply, upskill, interview) are defined in the [.claude/](.claude/) directory (specifically under `.claude/skills/` and `.claude/commands/`).
   - Do not duplicate these rules or specifications. Treat `.claude/` files as the single source of truth.
3. **Portal Search Skills:**
   - Job-portal search CLIs are installed under `.agents/skills/` in the portable Agent Skills format (with a `SKILL.md` per portal). None ship with this repo: copy them in from [community-portals](https://github.com/ai-job-search-dev/community-portals). Codex and Antigravity discover these automatically; the `/scrape` workflow in [.claude/skills/job-scraper/](.claude/skills/job-scraper/) orchestrates them.

## Cross-Runtime Compatibility & Capability Contract

- Use `python` on Windows and `python3` on macOS and Linux. Run one command per shell call, with the working directory set in the tool. Use file tools for input and cleanup. Avoid pipelines, command chaining, heredocs, brace expansion, and recursive shell deletion.
- When the Agent tool is unavailable, follow the shipped agent's task inline with the same inputs, trust boundary, and output contract. For `/rank`, cover every selected job. Agent batch sizes do not cap inline scoring.
- Use WebSearch when available. Without it, use installed portal CLIs, fetched official pages, existing sourced research, and user-provided evidence as applicable. Mark unsupported external company claims `[unverified - no web search]` in working notes or reports. Use only grounded facts in application copy and interview answers.
- When AskUserQuestion is unavailable, ask the same numbered questions in plain text and wait for required answers.
- Run the workflow's mechanical PDF checks. When visual PDF inspection is available, inspect the rendered pages too. Report any unavailable checks in the handoff.
