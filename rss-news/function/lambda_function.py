"""Polls RSS feeds for Bay State Conference sports coverage every 15
minutes (see template.yaml's EventBridge schedule), filters candidates by
BSC school name, confirms relevance with a single Claude Haiku call per
candidate, and publishes confirmed matches to this repo's `news-data`
branch. See the repo's CLAUDE.md for how this fits into the site (a
client-side fetch, no Jekyll build involved) and the one-time bootstrap
steps this pipeline assumes already happened.
"""
from __future__ import annotations

import calendar
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import anthropic
import boto3
import feedparser
import requests
import yaml

from extract import extract_article_text, USER_AGENT
from github_publish import publish_articles
from relevance import RelevanceResult, assess_relevance, keyword_match, load_schools

FEEDS_PATH = Path(__file__).resolve().parent / "feeds.yaml"

# How long a processed article's URL stays in the dedup table - long
# enough to outlast any feed's own retention window, so a still-listed
# item is never re-extracted/re-classified on every 30-minute run.
SEEN_TTL_SECONDS = 30 * 24 * 60 * 60

# Query-based feeds (the Bing News search feeds in feeds.yaml, used for
# outlets with no RSS feed of their own) can keep surfacing the same old
# articles indefinitely, since they're search results rather than a
# publisher's own reverse-chronological feed. Skipping anything older than
# this avoids re-running extraction/relevance on those every run until
# they happen to age out of the dedup table's own TTL above.
RECENCY_WINDOW = timedelta(days=3)

def _get_secret(ssm_client, parameter_name: str) -> str:
    return ssm_client.get_parameter(Name=parameter_name, WithDecryption=True)["Parameter"]["Value"]


def _load_feed_urls() -> list[str]:
    with open(FEEDS_PATH) as f:
        return yaml.safe_load(f)["feeds"]


def _already_seen(table, url: str) -> bool:
    return "Item" in table.get_item(Key={"article_url": url})


def _mark_seen(table, url: str, status: str) -> None:
    table.put_item(
        Item={
            "article_url": url,
            "status": status,
            "ttl": int(time.time()) + SEEN_TTL_SECONDS,
        }
    )


def _published_date(entry) -> str:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        return time.strftime("%Y-%m-%d", parsed)
    return entry.get("published", "")[:10]


def _entry_too_old(entry) -> bool:
    """True if `entry` has a parseable publish/update date older than
    RECENCY_WINDOW. Entries with no parseable date are never skipped this
    way - only used to filter the query-based (Bing News search) feeds,
    where old matches can resurface indefinitely."""
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return False
    published_at = datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
    return datetime.now(timezone.utc) - published_at > RECENCY_WINDOW


def _resolve_link(entry) -> str | None:
    """Bing News RSS search (used in feeds.yaml for outlets with no RSS
    feed of their own) wraps each item's link in a bing.com/news/apiclick
    tracking redirect, with the real article URL as a plain `url` query
    param - unwrap it rather than following redirects. (Google News's own
    RSS search was considered instead, but its links encode the real URL
    in an opaque token that only resolves through reverse-engineered,
    unofficial decoding - not worth the fragility here, since Bing's
    wrapper hands over the real URL directly.)"""
    link = entry.get("link")
    if not link:
        return None
    parsed = urlparse(link)
    if parsed.netloc.endswith("bing.com") and "apiclick" in parsed.path:
        real_url = parse_qs(parsed.query).get("url")
        return real_url[0] if real_url else None
    return link


def _fetch_feed(feed_url: str) -> feedparser.FeedParserDict:
    """Fetches `feed_url` via requests (not feedparser's own urllib-based
    fetch) so every feed gets the same browser User-Agent - some outlets
    behave inconsistently, or block default library UAs outright,
    otherwise."""
    response = requests.get(feed_url, headers={"User-Agent": USER_AGENT}, timeout=15)
    response.raise_for_status()
    return feedparser.parse(response.content)


def run_pipeline(
    *,
    is_seen: Callable[[str], bool],
    mark_seen: Callable[[str, str], None],
    check_relevance: Callable[[str, list[str]], RelevanceResult],
    max_relevance_calls: int | None = None,
) -> list[dict]:
    """The core pipeline, with every side effect that differs between a
    real Lambda run and a local dry run passed in: how "already seen" is
    checked/recorded, and how relevance is actually assessed. `handler()`
    below wires this to DynamoDB + the real Anthropic API; local_run.py
    wires it to an in-memory dict and (optionally) a stub, so the whole
    thing can run locally without AWS or GitHub credentials. Returns the
    list of confirmed matches - callers decide what to do with them
    (`handler()` publishes to GitHub; local_run.py just prints them).

    `max_relevance_calls` stops early once that many articles have reached
    `check_relevance` - a cap on LLM spend while testing against feeds.yaml's
    full, unfiltered feed list. Ignored (no cap) when left as None.
    """
    schools = load_schools()
    published: list[dict] = []
    relevance_calls = 0

    for feed_url in _load_feed_urls():
        try:
            feed = _fetch_feed(feed_url)
        except requests.RequestException as exc:
            print(f"Skipping feed (fetch failed): {feed_url} ({exc})")
            continue

        feed_title = feed.feed.get("title", feed_url)
        print(f"Polling {feed_title!r} ({len(feed.entries)} entries)")

        for entry in feed.entries:
            url = _resolve_link(entry)
            if not url or _entry_too_old(entry) or is_seen(url):
                continue

            # Bing News search feeds (see _resolve_link) carry the real
            # outlet name per-item via News:Source - a publisher's own
            # feed doesn't, so fall back to the feed's own title there.
            source = entry.get("news_source") or feed_title

            article_text = extract_article_text(url)
            if not article_text:
                mark_seen(url, "extract_failed")
                continue

            matched_schools = keyword_match(article_text, schools)
            if not matched_schools:
                mark_seen(url, "no_keyword_match")
                continue

            if max_relevance_calls is not None and relevance_calls >= max_relevance_calls:
                print(f"Reached --limit ({max_relevance_calls}) relevance calls, stopping early.")
                return published
            relevance_calls += 1

            print(f"  Checking relevance: {entry.get('title', '')!r} (matched {matched_schools})")
            result = check_relevance(article_text, matched_schools)
            if not result.relevant:
                mark_seen(url, "rejected")
                continue

            published.append(
                {
                    "title": entry.get("title", "").strip(),
                    "url": url,
                    "source": source,
                    "published": _published_date(entry),
                    "added": datetime.now(timezone.utc).isoformat(),
                    "summary": result.summary,
                    "schools": result.schools,
                    "sports": result.sports,
                }
            )
            mark_seen(url, "published")

    return published


def handler(event, context):
    # Constructed here, not at module level, so just importing this module
    # (as local_run.py does, to reuse run_pipeline) never needs AWS
    # credentials or region config - only an actual Lambda invocation does.
    table = boto3.resource("dynamodb").Table(os.environ["SEEN_TABLE_NAME"])
    ssm = boto3.client("ssm")
    github_token = _get_secret(ssm, os.environ["GITHUB_TOKEN_PARAM"])
    anthropic_api_key = _get_secret(ssm, os.environ["ANTHROPIC_API_KEY_PARAM"])
    client = anthropic.Anthropic(api_key=anthropic_api_key)

    published = run_pipeline(
        is_seen=lambda url: _already_seen(table, url),
        mark_seen=lambda url, status: _mark_seen(table, url, status),
        check_relevance=lambda text, schools: assess_relevance(client, text, schools),
    )

    publish_articles(github_token, published)
    return {"published": len(published)}
