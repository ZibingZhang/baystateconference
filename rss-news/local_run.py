#!/usr/bin/env python3
"""Runs the news pipeline locally against the real RSS feeds (and, unless
--no-llm is passed, the real Anthropic API) without touching AWS - for
trying out changes to feeds.yaml/extract.py/relevance.py before deploying.
By default nothing gets published anywhere; the would-be-published
articles are just printed at the end. Pass --publish to actually commit
them to the news-data branch on GitHub too, for a full end-to-end local
test of the real Lambda's behavior.

"Seen" state persists across runs in --seen-file (default
.local_run_seen.json, gitignored) - the same article isn't re-extracted or
re-sent to Haiku on your next run just because you're iterating. Delete
that file (or pass --seen-file elsewhere) to start fresh. Note this means
a URL already classified in an earlier run (even without --publish) is
skipped on a later --publish run too - if you want to preview a batch
first and then actually publish that exact batch, do it in one run
(--publish from the start), not two.

Reads ANTHROPIC_API_KEY (and, with --publish, GITHUB_TOKEN) from a .env
file in this directory if one exists (see .env.example), so you don't have
to pass them on the command line every time.

Pass --historical-range {day,week,month} to backfill older articles than
a 30-minute poll would ever see: it forces every feed in feeds.yaml onto
a date-bounded Bing News search (see function/feed_sources.py), even
outlets that normally use their own RSS feed - a publisher's own feed is
just "latest N items" and can't reach back further than that. This fires
far more requests than a normal run (one per BSC town/keyword per
outlet, not one combined query - see feed_sources.py's
_historical_bing_urls for why), so --rate-limit's default matters more
here than for a normal run.

Usage:
    ./local_run.py                     # reads ANTHROPIC_API_KEY from .env
    ANTHROPIC_API_KEY=sk-... ./local_run.py --limit 5   # or pass it directly; stops after 5 articles reach the Haiku call, to bound API spend
    ./local_run.py --no-llm                             # skip the Haiku call entirely; treats every keyword match as "relevant" so you can sanity-check feed fetching/extraction/keyword-matching for free
    ./local_run.py --publish --limit 3                  # also commits confirmed matches to news-data on GitHub (needs GITHUB_TOKEN); incompatible with --no-llm
    ./local_run.py --historical-range week --publish     # backfill the past week via Bing search, publishing confirmed matches
    rm .local_run_seen.json                             # start over - re-process everything on the next run
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import anthropic
from dotenv import load_dotenv

# The real Lambda-deployed source lives in function/ (kept separate from this
# script, .env, README.md, etc. so `sam build`'s CodeUri only ever bundles
# what actually ships - see template.yaml's CodeUri).
sys.path.insert(0, str(Path(__file__).resolve().parent / "function"))

import github_publish
from feed_sources import HISTORICAL_RANGES
from lambda_function import run_pipeline
from relevance import RelevanceResult

load_dotenv()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--limit", type=int, default=None, help="Stop after this many articles reach the Haiku relevance call"
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Skip the Haiku call entirely - every keyword match is treated as relevant, with an empty sport/summary",
    )
    parser.add_argument(
        "--seen-file",
        default=".local_run_seen.json",
        help="Where to persist 'seen' URLs across runs (default: .local_run_seen.json). Delete it to reprocess everything.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Actually commit confirmed matches to the news-data branch on GitHub (needs GITHUB_TOKEN). Off by default.",
    )
    parser.add_argument(
        "--historical-range",
        choices=list(HISTORICAL_RANGES),
        default=None,
        help="Backfill older articles via a date-bounded Bing News search instead of each outlet's own feed. Off by default.",
    )
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=2.0,
        help="Max outbound requests/sec (feed fetches + article extraction) - polite default for the free, "
        "unauthenticated sites and Bing searches this hits. Pass 0 to disable.",
    )
    args = parser.parse_args()

    if args.publish and args.no_llm:
        sys.exit("--publish requires a real relevance check - drop --no-llm (it would publish every keyword match, unfiltered).")

    client = None
    if not args.no_llm:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            sys.exit(
                "No ANTHROPIC_API_KEY found. Copy .env.example to .env and fill it in, set the "
                "env var directly, or pass --no-llm to skip relevance checks entirely."
            )
        client = anthropic.Anthropic(api_key=api_key)

    github_token = None
    if args.publish:
        github_token = os.environ.get("GITHUB_TOKEN")
        if not github_token:
            sys.exit(
                "--publish requires GITHUB_TOKEN (a fine-grained PAT with Contents: read & write on this repo "
                "only - see README.md). Set it in .env or the environment."
            )

    seen_path = Path(args.seen_file)
    seen: dict[str, str] = json.loads(seen_path.read_text()) if seen_path.exists() else {}

    def mark_seen(url: str, status: str) -> None:
        seen[url] = status
        # Written on every call, not just at exit, so a run you Ctrl+C
        # partway through still keeps whatever it already paid Haiku for.
        seen_path.write_text(json.dumps(seen, indent=2))

    def check_relevance(article_text: str, matched_schools: list[str], sports: list[str]) -> RelevanceResult:
        if client is None:
            return RelevanceResult(
                relevant=True, schools=matched_schools, sports=[], summary="(skipped - --no-llm)", published=None
            )
        from relevance import assess_relevance

        return assess_relevance(client, article_text, matched_schools, sports)

    published = run_pipeline(
        is_seen=lambda url: url in seen,
        mark_seen=mark_seen,
        check_relevance=check_relevance,
        max_relevance_calls=args.limit,
        historical_range=args.historical_range,
        rate_limit=args.rate_limit,
    )

    print(f"\n{len(published)} article(s) would be published:\n")
    print(json.dumps(published, indent=2))

    if args.publish and published:
        print(f"\n--publish: committing {len(published)} article(s) to the news-data branch on GitHub...")
        committed = github_publish.publish_articles(github_token, published)
        skipped = len(published) - len(committed)
        message = f"Committed {len(committed)} article(s)."
        if skipped:
            message += f" Skipped {skipped} already present on GitHub (not duplicated)."
        print(message)
    elif args.publish:
        print("\n--publish: nothing to commit.")


if __name__ == "__main__":
    main()
