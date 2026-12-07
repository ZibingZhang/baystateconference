#!/usr/bin/env python3
"""Ad hoc companion to local_run.py: instead of polling feeds.yaml, runs a
real web search for a query you type in, extracts any matching articles,
runs them through the same keyword-match + Haiku relevance check as the
real Lambda (see function/relevance.py), and - unlike local_run.py -
commits confirmed matches to the news-data branch by default. For digging
up coverage of a specific past event you already know about (a meet, a
game, a season) that the normal 30-minute poll never saw, rather than for
discovering new articles as they're published.

Deliberately self-contained, not wired through function/lambda_function.py's
run_pipeline: that pipeline is built around feedparser's RSS-entry shape
(title/link/pubDate already provided by the feed), which a web search
result doesn't have - this instead gets title/source/publish-date from
trafilatura's own metadata guess per article (extract_article(), in
function/extract.py).

Uses Bing's regular web search (bing.com/search), not its News vertical -
News only surfaces recent articles, useless for finding something old.
Google's equivalent was tried first and rejected: even with full browser
headers, a plain HTTP client gets served a JS-only shell (bot detection)
instead of real results, where Bing's doesn't.

No local "seen" tracking (unlike local_run.py): each run is a one-off
query, not a repeated poll of the same feed, so there's no steady-state
re-processing to guard against. github_publish.publish_articles() is still
strictly additive and checks the live branch before writing, so re-running
the same query twice just re-pays for the Haiku call rather than
duplicating anything published.

Reads ANTHROPIC_API_KEY and GITHUB_TOKEN from a .env file in this
directory if one exists (see .env.example) - same as local_run.py.

Usage:
    ./query_search.py                                  # interactive: type one query per line, Ctrl+D/Ctrl+C to quit
    ./query_search.py Needham girls swim sectionals     # one-shot: all words joined into a single query
    ./query_search.py --dry-run Dedham wrestling        # preview matches without committing to news-data
"""
from __future__ import annotations

import argparse
import base64
import html
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import requests
from dotenv import load_dotenv
from urllib.parse import urlparse

# See local_run.py's own comment on this - keeps the real Lambda source in
# function/ importable here without needing it on sys.path for `sam build`.
sys.path.insert(0, str(Path(__file__).resolve().parent / "function"))

import github_publish
from extract import USER_AGENT, extract_article
from relevance import assess_relevance, keyword_match, load_schools, load_sports

load_dotenv()

_H2_LINK_RE = re.compile(r'<h2><a[^>]*href="([^"]+)"')

# A general web search (unlike feeds.yaml's curated RSS/Bing-News sources)
# turns up plenty of non-news pages - town government sites, banks,
# Wikipedia, stats aggregators - that happen to mention a BSC school or
# town by name. Rather than spend a Haiku call filtering those out one by
# one, restrict to known news outlets up front. Seeded from feeds.yaml's
# own site list (the outlets already vetted for the RSS pipeline) but kept
# as an independent, hardcoded copy here rather than read from that file -
# this script intentionally doesn't touch or depend on the RSS/feeds.yaml
# machinery at all.
NEWS_SITE_DOMAINS = frozenset(
    {
        "patch.com",
        "hometownweekly.net",
        "brookline.news",
        "miltonscene.com",
        "natickreport.com",
        "newtonbeacon.org",
        "figcitynews.com",
        "masslive.com",
        "wickedlocal.com",
        "metrowestdailynews.com",
        "bostonherald.com",
        "bostonglobe.com",
        "needhamlocal.org",
        "needhamobserver.com",
    }
)


def _is_news_site(url: str) -> bool:
    hostname = urlparse(url).hostname or ""
    hostname = hostname.removeprefix("www.")
    return any(hostname == domain or hostname.endswith(f".{domain}") for domain in NEWS_SITE_DOMAINS)


def _resolve_bing_link(href: str) -> str | None:
    """Bing wraps each organic result's link in a bing.com/ck/a click-
    tracking redirect, with the real URL base64-encoded (behind a short
    "a1" version-marker prefix) in its `u` query param - decode it
    directly rather than following the redirect. Confirmed empirically:
    unlike Google News RSS's link wrapper (an opaque token that needs a
    follow-up POST to an internal Google endpoint to resolve - rejected
    elsewhere in this codebase, see feed_sources.py, for exactly that
    fragility), this is a plain base64 decode with no extra network
    round-trip, so there's less here for Bing to silently break later."""
    href = html.unescape(href)
    if href.startswith("https://www.bing.com/ck/a"):
        match = re.search(r"[?&]u=([^&]+)", href)
        if not match:
            return None
        payload = match.group(1)
        if payload.startswith("a1"):
            payload = payload[2:]
        padded = payload + "=" * (-len(payload) % 4)
        try:
            return base64.urlsafe_b64decode(padded).decode("utf-8")
        except Exception:
            return None
    return href if href.startswith("http") else None


def bing_web_search(query: str, count: int = 20) -> list[str]:
    """Scrapes Bing's regular web search for `query`, returning organic
    result URLs in rank order, deduplicated."""
    resp = requests.get(
        "https://www.bing.com/search",
        params={"q": query, "count": count},
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    resp.raise_for_status()

    urls: list[str] = []
    seen: set[str] = set()
    # Each organic result lives in its own <li class="b_algo"> block -
    # splitting on that literal also conveniently excludes the ck/a-
    # wrapped links in the page's own web/images/videos/... nav tabs,
    # which appear earlier in the markup, outside any b_algo block.
    for block in resp.text.split('<li class="b_algo"')[1:]:
        match = _H2_LINK_RE.search(block)
        if not match:
            continue
        url = _resolve_bing_link(match.group(1))
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def run_query(
    query: str,
    *,
    client: anthropic.Anthropic,
    github_token: str | None,
    rate_limit: float,
    confirm: bool = False,
) -> None:
    print(f"\nSearching: {query!r}")
    schools = load_schools()
    sports = load_sports()

    urls = bing_web_search(query)
    print(f"{len(urls)} web result(s) to check")

    min_interval = 1 / rate_limit if rate_limit else 0
    published: list[dict] = []
    for url in urls:
        if not _is_news_site(url):
            print(f"  Skipping (not a known news site): {url}")
            continue

        if min_interval:
            time.sleep(min_interval)

        article = extract_article(url)
        if article is None:
            continue

        matched_schools = keyword_match(article["text"], schools)
        if not matched_schools:
            continue

        print(f"  Checking relevance: {article['title']!r} (matched {matched_schools})")
        result = assess_relevance(client, article["text"], matched_schools, sports)
        if not result.relevant:
            continue

        # Prefer the model's date (read from the article's actual visible
        # text) over extract_article()'s trafilatura/htmldate guess (page
        # metadata, which can be missing or wrong - see extract.py).
        published_date = result.published or article["published"]
        if not published_date:
            print(f"  Skipping (no publish date found): {article['title']!r}")
            continue

        published.append(
            {
                "title": article["title"],
                "url": url,
                "source": article["source"],
                "published": published_date,
                "added": datetime.now(timezone.utc).isoformat(),
                "summary": result.summary,
                "schools": result.schools,
                "sports": result.sports,
            }
        )

    if not published:
        print("No relevant articles found.")
        return

    print(f"{len(published)} article(s) matched:")
    for article in published:
        print(f"  - {article['title']} ({article['url']})")

    if github_token is None:
        print("--dry-run: not publishing.")
        return

    if confirm:
        try:
            answer = input(f"Publish {len(published)} article(s) to news-data? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            answer = "n"
        if answer not in ("y", "yes"):
            print("Not publishing.")
            return

    committed = github_publish.publish_articles(github_token, published)
    skipped = len(published) - len(committed)
    message = f"Committed {len(committed)} article(s) to news-data."
    if skipped:
        message += f" Skipped {skipped} already present on GitHub (not duplicated)."
    print(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "query", nargs="*", help="Search query (all words joined). If omitted, prompts interactively, one query per line."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview matches without committing them to the news-data branch.",
    )
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=2.0,
        help="Max outbound requests/sec (article extraction). Pass 0 to disable. Default: 2.0.",
    )
    args = parser.parse_args()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit(
            "No ANTHROPIC_API_KEY found. Copy .env.example to .env and fill it in, or set the env var directly."
        )
    client = anthropic.Anthropic(api_key=api_key)

    github_token = None
    if not args.dry_run:
        github_token = os.environ.get("GITHUB_TOKEN")
        if not github_token:
            sys.exit(
                "No GITHUB_TOKEN found (needed to publish - see README.md for the fine-grained PAT this "
                "needs). Set it in .env or the environment, or pass --dry-run to just preview matches."
            )

    if args.query:
        run_query(" ".join(args.query), client=client, github_token=github_token, rate_limit=args.rate_limit)
        return

    print("Type a search query and press Enter (Ctrl+D or Ctrl+C to quit).")
    while True:
        try:
            query = input("query> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not query:
            continue
        run_query(query, client=client, github_token=github_token, rate_limit=args.rate_limit, confirm=True)


if __name__ == "__main__":
    main()
