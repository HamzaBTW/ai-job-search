#!/usr/bin/env python3
"""Keep /scrape's growing history out of the agent context.

Pass a JSON array of search hits to `candidates` before fetching details, then
pass the enriched entries to `store`. Both commands deduplicate against the
current history and tracker; `store` writes the history atomically.

A connector entry (Indeed) cannot be fetched later, so it carries the posting
text as `description`. `store` runs it through posting_guard before writing,
keeps only the cleaned text, and records the verdict as `description_guard`.

`store` also records which of the four details a reader needs (company,
location, description, apply link) the posting lacks, as `missing_details`
(see source_mix.py). `drop` closes postings the user removed for lacking them:
the entry stays in the history, marked skipped, so the posting never returns
as new.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Python -I omits the script directory from the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from job_key import make_key
from posting_guard import guard
from source_mix import missing_details
from rank_state import (
    STATE, TRACKER, _force_utf8_output, load_state, norm, results_input, save_state, tracker_pairs,
)

# Cleaned connector text kept per entry. A full posting is a few thousand
# characters; the cap only stops a runaway payload from bloating the history.
DESCRIPTION_MAX = 20000


def read_jobs(path: Path) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("results")
    if not isinstance(data, list):
        raise ValueError("results must be a JSON array of jobs")
    return data


def identity(job: dict) -> tuple[str, tuple[str, str]]:
    for field in ("title", "url"):
        if not isinstance(job.get(field), str) or not job[field].strip():
            raise ValueError(f"job needs a non-empty {field}")
    # The portal contract (add-portal.md) says a missing value is null, never
    # omitted, and freehire, linkedin and jobindex all emit `company: null`
    # for a posting whose employer the board does not name. That is a real
    # posting, not a portal data error: identity is the URL plus the
    # (company, title) pair with an empty company half, and job_key's own
    # fallback ("unknown-company") keys it on store.
    company = job.get("company")
    if company is not None and not isinstance(company, str):
        raise ValueError("job has a non-string company")
    url = job["url"].strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"job has an invalid posting URL: {url}")
    return url.rstrip("/"), (norm(company), norm(job["title"]))


def select(jobs: list, seen: dict, tracker: set, *, strict: bool = False) -> tuple[list[dict], dict]:
    urls, pairs = set(), set()
    for entry in seen.values():
        if not isinstance(entry, dict):
            raise ValueError("job_scraper/seen_jobs.json contains a non-object entry")
        if isinstance(entry.get("url"), str):
            urls.add(entry["url"].rstrip("/"))
        pairs.add((norm(entry.get("company")), norm(entry.get("title"))))

    # The third identity is the key `store` will write under. The pair check
    # keeps accents (`norm` is NFC + casefold) while `make_key` folds them to
    # ASCII, so "Développeur Python" and "Developpeur Python" at one company
    # are two pairs but one key. Deduplicating on the key here means `store`
    # can never meet a collision it did not select around - which used to
    # raise mid-loop and lose the whole batch, the unrelated jobs included.
    selected = []
    counts = {"already_seen": 0, "already_applied": 0, "repeated_in_batch": 0, "invalid": []}
    batch_urls, batch_pairs, batch_keys = set(), set(), set()
    for index, job in enumerate(jobs):
        try:
            if not isinstance(job, dict):
                raise ValueError("job is not an object")
            url, pair = identity(job)
        except ValueError as exc:
            if strict:
                raise ValueError(f"job {index + 1}: {exc}") from exc
            counts["invalid"].append({"index": index, "error": str(exc)})
            continue
        key = make_key(job["company"], job["title"], job["url"])
        if url in urls or pair in pairs or key in seen:
            counts["already_seen"] += 1
        elif pair in tracker:
            counts["already_applied"] += 1
        elif url in batch_urls or pair in batch_pairs or key in batch_keys:
            counts["repeated_in_batch"] += 1
        else:
            selected.append(job)
            batch_urls.add(url)
            batch_pairs.add(pair)
            batch_keys.add(key)
    return selected, counts


def store_description(job: dict) -> None:
    """Gate a connector entry's posting text in place; reject a new one without it.

    /rank and /apply never fetch a connector URL (its site prohibits scraping),
    so a `new` connector entry with no text could never be scored.
    """
    text = job.get("description")
    if text is None:
        job.pop("description", None)
        job.pop("description_guard", None)
        if job["source"] == "connector" and job["status"] == "new":
            raise ValueError("a new connector job needs its posting text as description")
        return
    if not isinstance(text, str) or not text.strip():
        raise ValueError("job description must be non-empty text")
    cleaned, findings = guard(text, "auto")
    cleaned = cleaned.strip()
    if not cleaned:
        raise ValueError("job description is empty once hidden content is removed")
    job["description"] = cleaned[:DESCRIPTION_MAX]
    job["description_guard"] = findings["verdict"]


def drop_entries(seen: dict, keys: list[str]) -> dict:
    """Mark entries skipped in place. Only `new` entries are closed.

    A ranked, applied or otherwise advanced entry carries work the user did not
    ask to discard, so it is reported and left alone.
    """
    dropped, unknown, kept = [], [], []
    for key in keys:
        entry = seen.get(key)
        if not isinstance(entry, dict):
            unknown.append(key)
        elif entry.get("status") == "skipped":
            dropped.append(key)
        elif entry.get("status") != "new":
            kept.append({"key": key, "status": entry.get("status")})
        else:
            entry["status"] = "skipped"
            entry["dropped"] = True
            gaps = entry.get("missing_details")
            entry["dropped_reason"] = (
                "missing details: " + ", ".join(gaps) if gaps else "closed by the user"
            )
            dropped.append(key)
    return {"dropped": dropped, "unknown": unknown, "not_dropped": kept}


def run(args) -> int:
    if args.state.exists():
        doc, seen = load_state(args.state)
    else:
        doc = {"seen": {}}
        seen = doc["seen"]
    if args.command == "history":
        domain = (args.domain or "").lower().strip(".")
        if not args.portal or not domain:
            raise ValueError("history needs --portal and --domain")
        count = 0
        for entry in seen.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("portal") == args.portal:
                count += 1
            elif not entry.get("portal"):
                url = entry.get("url")
                try:
                    host = (urlsplit(url if isinstance(url, str) else "").hostname or "").lower()
                except ValueError:
                    continue
                if host == domain or host.endswith("." + domain):
                    count += 1
        print(json.dumps({"portal": args.portal, "prior_entries": count}))
        return 0

    if args.command == "drop":
        keys = [k.strip() for k in (args.keys or "").split(",") if k.strip()]
        if not keys:
            raise ValueError("drop needs --keys")
        result = drop_entries(seen, keys)
        if result["dropped"]:
            save_state(args.state, doc)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    jobs = read_jobs(args.results)
    selected, counts = select(jobs, seen, tracker_pairs(args.tracker), strict=args.command == "store")
    if args.command == "candidates":
        print(json.dumps({"selected": selected, **counts}, ensure_ascii=False))
        return 0

    added = []
    for job in selected:
        for field in ("first_seen", "posted_date", "deadline", "fit", "status", "portal", "source"):
            if field not in job:
                raise ValueError(f"job needs {field} before storage")
        if job["fit"] not in ("high", "medium", "low") or job["status"] not in ("new", "skipped", "expired"):
            raise ValueError("job has an invalid fit or status")
        if job["source"] not in ("cli", "websearch", "connector") or not isinstance(job["portal"], str):
            raise ValueError("job has an invalid portal or source")
        words = job.pop("description_words", None)
        if words is not None and (not isinstance(words, int) or isinstance(words, bool) or words < 0):
            raise ValueError("description_words must be a whole number")
        judged = words is not None or "description" in job
        gaps = missing_details({**job, "description_words": words} if words is not None else job, judge_description=judged)
        store_description(job)
        if gaps:
            job["missing_details"] = gaps
        key = make_key(job["company"], job["title"], job["url"])
        if key in seen:
            # select() deduplicates on the key too, so this is a job the
            # caller added after calling candidates; keep it out rather than
            # abandon the batch.
            counts["already_seen"] += 1
            continue
        seen[key] = job
        added.append(key)
    if added:
        args.state.parent.mkdir(parents=True, exist_ok=True)
        save_state(args.state, doc)
    guards = {key: seen[key]["description_guard"] for key in added if "description_guard" in seen[key]}
    print(json.dumps({"added": added,
                      "description_guard": guards, **counts}, ensure_ascii=False))
    return 0


def main() -> int:
    _force_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("candidates", "store", "history", "drop"))
    parser.add_argument("--results", type=Path)
    parser.add_argument("--consume", action="store_true", help="delete a confined results file after processing")
    parser.add_argument("--portal")
    parser.add_argument("--domain")
    parser.add_argument("--keys", help="drop: comma-separated canonical keys of the entries to close")
    args = parser.parse_args()
    args.state, args.tracker = STATE, TRACKER
    try:
        if args.command in ("history", "drop"):
            if args.consume:
                parser.error("--consume is only available for candidates and store")
            return run(args)
        if args.results is None:
            parser.error("candidates and store need --results")
        with results_input(args.results, args.consume, args.state, args.tracker) as results:
            args.results = results
            return run(args)
    except (OSError, ValueError) as exc:
        print(f"scrape_state: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
