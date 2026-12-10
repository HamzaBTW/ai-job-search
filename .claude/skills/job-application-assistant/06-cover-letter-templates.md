---
framework_version: 1.0.6
---

# Cover Letter Templates and Tailoring Guide

## Template: Custom cover.cls (XeLaTeX)

Cover letters use a custom LaTeX document class (`cover.cls`) with Lato/Raleway fonts.

**Output file:** `cover_letters/cover_<company>_<role>.tex`
**Compile with:** XeLaTeX (cover.cls requires fontspec)
**Font directory:** `cover_letters/OpenFonts/fonts/`

### Compile command

> **Windows:** run these tools as `python`, not `python3`.

```bash
python3 tools/build_doc.py --source cover_letters/cover_<company>_<role>.tex --pages 1
```

Runs `xelatex` inside `cover_letters/` without shell chaining, verifies the 1-page budget, text extraction, and layout geometry, and deletes intermediate build files. Any page count other than 1 is a failure that must be fixed before presenting to the user.

## Compile-and-Inspect Loop (MANDATORY)

After writing the cover letter and before presenting to the user, always compile and verify the PDF. Iterate until the layout is clean:

1. Run `python3 tools/build_doc.py --source cover_letters/cover_<company>_<role>.tex --pages 1` (a missing `.sty`/`.cls`: see **Missing LaTeX packages** in `05-cv-templates.md`)
2. Confirm `"ok": true` and `"pages": 1` in the JSON result
3. When your runtime supports reading PDFs or rendered page images (`--render-png`), visually check: signature fits at the bottom, no text cut off, bullet font matches body; in text-only runtimes, rely on `build_doc.py`'s clean `verify_pdf` and `verify_layout` report instead of reading raw PDF bytes

### Known template pitfall: itemize inside `\lettercontent{}`

The `\lettercontent{}` macro appends `\\` to its argument. This breaks when the argument ends in `\end{itemize}` because `\\` has no line to break after the environment closes, producing `! LaTeX Error: There's no line here to end.` and no PDF output.

**Wrong (breaks compile):**
```latex
\lettercontent{Here is how my experience maps:
\begin{itemize}
    \item ...
\end{itemize}}
```

**Correct — close `\lettercontent{}` before the list and wrap the list in the matching Raleway-Medium font so typography stays consistent:**
```latex
\lettercontent{Here is how my experience maps:}

{\raggedright\fontspec[Path = OpenFonts/fonts/raleway/, BoldFont = Raleway-Bold]{Raleway-Medium}\fontsize{11pt}{13pt}\selectfont
\begin{itemize}
    \item ...
\end{itemize}\par}
\vspace{6pt}

\lettercontent{[next paragraph]}
```

The font wrapper is mandatory — if you just move `\begin{itemize}` outside `\lettercontent{}` without the `\fontspec` block, bullets render in the default body font (Lato) and visually mismatch the rest of the letter.

## Document Structure

```latex
%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
% Cover Letter - [Company], [Role]
%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%

\documentclass[]{cover}
\usepackage{fancyhdr}

\pagestyle{fancy}
\fancyhf{}

\rfoot{Page \thepage \hspace{0pt}}
\thispagestyle{empty}
\renewcommand{\headrulewidth}{0pt}
\begin{document}

%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
%     TITLE NAME
%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
\namesection{}{\Huge{[YOUR_NAME]}}{  \href{mailto:[YOUR_EMAIL]}{[YOUR_EMAIL]} | [YOUR_PHONE] |  \urlstyle{same}\href{[YOUR_LINKEDIN_URL]}{\nolinkurl{[YOUR_LINKEDIN_URL]}}
}

%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%
%     MAIN COVER LETTER CONTENT
%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%

\currentdate{\today}
\lettercontent{Dear [Name/Team],}

\lettercontent{[Opening paragraph - role, connection to background, 2-3 sentences]}

\lettercontent{[Body paragraph - most relevant experience, introducing the bullet list]}

{\raggedright\fontspec[Path = OpenFonts/fonts/raleway/, BoldFont = Raleway-Bold]{Raleway-Medium}\fontsize{11pt}{13pt}\selectfont
\begin{itemize}
    \item {[Concrete achievement/skill 1]}
    \item {[Concrete achievement/skill 2]}
    \item {[Concrete achievement/skill 3]}
\end{itemize}\par}

\lettercontent{[Connection to company - why this role, why this company specifically]}

\lettercontent{[Personal fit paragraph - behavioral strengths, team contribution, 2-3 sentences]}

\lettercontent{I look forward to hearing from you.}

\begin{flushright}
% No trailing \\ inside \closing{} - cover.cls appends its own \\, and a
% doubled break triggers "! LaTeX Error: There's no line here to end."
\closing{Kind regards,}

\signature{[YOUR_NAME]}
\end{flushright}
\end{document}
```

## Key Commands Reference

| Command | Purpose |
|---------|---------|
| `\namesection{}{Name}{contact info}` | Header with name and contact |
| `\currentdate{date}` | Date field (use `\today` or explicit date) |
| `\lettercontent{text}` | Body paragraph (adds spacing after) |
| `\closing{text}` | Closing line |
| `\signature{name}` | Printed name below signature |

## Tailoring Guidelines

### Salutation
- If you know the hiring manager's name: "Dear [First Last],"
- If you know the team: "Dear [Company] hiring team,"
- Generic: "Dear [Company]," (avoid "To whom it may concern")

### Length - Hard 1-Page Limit
- Target: 1 page including signature block
- Maximum: **never exceed 1 page**
- **Word budget: 250-300 words** of body text (not counting LaTeX markup). This is the safe maximum. 350 words will overflow.
- **Always count**: opening paragraph + bullet list paragraph + closing paragraph = 3 blocks. Add a 4th only if the others are short.
- When adding company-specific content, trim other content to compensate rather than adding net length

### Line Spacing
- Add `\usepackage{setspace}` and `\setstretch{1.0}` if the letter is long and needs to fit on one page
- Use `\vspace{.5cm}` between major sections for readability (only if space permits)

### Bullet Lists
- Place `\begin{itemize}...\end{itemize}` **outside** a `\lettercontent{}` block (see "Known template pitfall" above), wrapped in the matching Raleway-Medium `\fontspec` so the bullet font matches the body
- 3-5 bullets is ideal
- Start each bullet with bold label or action verb
- Use `\textbf{Label:}` for category-style bullets
- A bullet whose text begins with a literal `[` must be braced: `\item {[text]}`. Unbraced, LaTeX parses `[text]` as `\item`'s optional label and renders it off the left page edge, missing from the PDF text layer entirely

### Gaps: Bridge, Don't Confess
A required skill the candidate lacks still gets addressed (see `/apply` "Requirement coverage"), but as a bridge from what they have, not as a confession. Honesty does not change: never imply a skill, tool or result the profile does not support.
- **One sentence inside a strength, never a separate paragraph.** Lead with the closest real evidence, then say where it extends to. No "gaps" heading, no "two gaps, stated plainly" opener, no list of shortcomings.
- **No sentence starts with "I have not" or "I don't yet".** Say what the candidate does, at its true size: "I use SQL to clean and join datasets for my analysis work" is honest and forward-looking. "I have not yet queried datasets at your scale" is honest and reads as a reason to reject.
- **Only must-haves get a bridge.** A nice-to-have the candidate lacks is simply left out of the letter (engage nice-to-haves only where there is real adjacency, per `/apply`).
- **A claim that needs a caveat becomes a narrower claim.** If "this is the same workflow as demand forecasting" overstates, do not append "which I have not done on real data"; write the claim that is true on its own: "the same steps, from features to evaluation, that demand forecasting uses".
- **The full answer belongs in the interview.** Prepare it in `07-interview-prep.md`'s gap question (acknowledge, bridge, show the plan), not in the letter.

Weak: "Two gaps, stated plainly. SQL is a must-have in your posting and I have not yet worked with SQL at scale."
Strong: "I query and clean data in SQL for [PROJECT], and I am ready to take that to [COMPANY]'s scale."

### LaTeX Special Characters
Escape these wherever they appear in body text:
- Ampersand: `\&` (company names: Brüel \& Kjær, H\&M) - unescaped, the compile fails loudly
- Percent: `\%` ("grew revenue 30\%") - unescaped, it does **not** fail: everything after the `%` on that line is silently eaten as a LaTeX comment
- Dollar: `\$`, hash: `\#`, underscore: `\_`
- Tilde: `\textasciitilde{}`, caret: `\textasciicircum{}`, backslash: `\textbackslash{}`

### Non-English Cover Letters
- Same template structure, just write content in the posting's language
- Adjust date format to local convention
- Adjust closing to local convention (e.g. "Med venlig hilsen," for Danish)

## Checklist Before Finalizing
- [ ] No em-dashes (use commas or periods instead)
- [ ] No cliches or empty filler
- [ ] Every claim backed by specific example
- [ ] Each must-have gap is a one-sentence bridge from real evidence, with no "I have not" sentence and no gaps paragraph (see "Gaps: Bridge, Don't Confess")
- [ ] Forward-looking framing: focuses on tasks you'll solve, not just past duties
- [ ] Motivation section references this specific company's mission/values
- [ ] Company name and role are correct throughout
- [ ] Date is current
- [ ] Fits on one page
- [ ] Language matches the job posting language
- [ ] Salutation is appropriate (named person if possible)
- [ ] Headline is engaging and specific, not generic

### UAE Applications
- **Residency and availability:** when the recruiter cannot tell from the CV, say it in one line: where the candidate is based, their visa situation, and when they can start (for example "based in [CITY] on a [VISA_STATUS], available from [DATE]"). State only what is true.
- **Salary:** do not state a figure unless the posting asks. If it does, give a monthly package range in AED and say whether it is basic plus allowances or all-in.
- **Emiratisation roles:** if the posting prefers UAE nationals and the candidate is not one, do not hide it. Cover the fit plainly in the letter rather than arguing the preference away.
- **Restrictive postings:** if the posting asks for a trait the candidate does not have or does not want to share (a gender, nationality, age, marital status or photo), do not apologise for it, explain it, or volunteer the trait in the letter. Write the letter on skills and fit. Whether to apply at all is the user's call, made from the flag in `04-job-evaluation.md`; the letter is not the place to argue with the posting.

## Submission Guidelines (Best Practice)
- Submit only the documents the employer requests
- Export as PDF to preserve formatting
- Name files clearly: "[Your Name] CV" and "[Your Name] Cover Letter"
- Follow all employer instructions regarding anonymity or specific materials
