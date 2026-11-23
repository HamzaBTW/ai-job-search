#!/usr/bin/env python3
"""Build the LinkedIn people-search link that /outreach hands to the user.

/outreach suggests who to write to by job title. It never fetches LinkedIn,
Google or any people-search page: it builds one search address, from the
company name and a job title, for the user to open in their own browser. The
address is built here, not by the model, so its host is fixed and its text is
cleaned and tested.

    python tools/outreach_links.py people --company "Acme Corp" --title "Engineering Manager"

Prints one JSON line: {"ok": true, "url": "https://www.linkedin.com/search/..."}
or {"ok": false, "error": "..."} with exit code 1.
"""

import argparse
import json
import re
import sys
from urllib.parse import quote

HOST = "www.linkedin.com"
MAX_PART = 100
# Control characters and the bidirectional overrides/isolates that can make text
# read differently from how it is stored.
_HIDDEN = re.compile("[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁦-⁩﻿]")


def clean(value: object) -> str:
    """One line of plain text, at most MAX_PART characters; '' if nothing is left."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", _HIDDEN.sub(" ", value)).strip()[:MAX_PART].strip()


def people_search(company: object, title: object) -> str:
    """The search address for `title` people at `company`. ValueError if either is empty after cleaning."""
    company_text, title_text = clean(company), clean(title)
    if not company_text:
        raise ValueError("company is empty")
    if not title_text:
        raise ValueError("title is empty")
    keywords = quote(f"{title_text} {company_text}", safe="")
    return f"https://{HOST}/search/results/people/?keywords={keywords}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    people = sub.add_parser("people", help="build a people-search link")
    people.add_argument("--company", required=True)
    people.add_argument("--title", required=True)
    args = parser.parse_args(argv)
    try:
        url = people_search(args.company, args.title)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, "url": url}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
