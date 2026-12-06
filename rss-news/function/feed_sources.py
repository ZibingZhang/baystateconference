"""Resolves feeds.yaml's per-outlet entries to actual feed URLs to poll."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from urllib.parse import quote_plus

import yaml

from relevance import LEAGUE_KEYWORDS

FEEDS_PATH = Path(__file__).resolve().parent / "feeds.yaml"

# Bing's documented freshness presets (qft=interval=N) are the only
# reverse-engineered Bing News param confirmed (via curl against the real
# RSS endpoint) to actually filter results - an arbitrary custom date
# range (filters=ex1:"ez5_<start>_<end>", the pattern Bing's own web UI
# uses for a custom range) was tried and silently ignored, so isn't worth
# the fragility. The paired timedelta is the matching max article age for
# lambda_function.py's _entry_too_old. "month" is the largest offered
# since the DynamoDB dedup table's own TTL only holds 30 days anyway (see
# lambda_function.py's SEEN_TTL_SECONDS) - there's no point backfilling
# further than that.
HISTORICAL_RANGES: dict[str, tuple[str, timedelta]] = {
    "day": ("7", timedelta(days=1)),
    "week": ("8", timedelta(days=7)),
    "month": ("9", timedelta(days=30)),
}

# Bing's per-item News:Source field (lambda_function.py's `news_source`)
# reports some outlets as a bare lowercased slug rather than their actual
# display name - normalize the ones we've seen. Only matters for outlets
# that go through Bing at all (see feeds.yaml): the historical-range
# backfill forces every outlet onto Bing, including these, which
# otherwise poll their own RSS feed and never hit this path.
BING_SOURCE_NAME_OVERRIDES: dict[str, str] = {
    "brookline": "Brookline.News",
    "figcitynews": "Fig City News",
    "hometownweekly": "Hometown Weekly",
    "needhamobserver": "Needham Observer",
}


def normalize_source_name(name: str) -> str:
    return BING_SOURCE_NAME_OVERRIDES.get(name, name)


def _bing_url(site: str, schools: list[dict]) -> str:
    """The regular-polling query: all BSC towns/keywords OR'd into a
    single request. Cheap (one request per outlet), and good enough for
    day-to-day polling - the DynamoDB dedup table is what actually keeps
    this safe to re-run every 30 minutes, not this query's precision."""
    towns = sorted({school["town"] for school in schools if school.get("town")})
    terms = " OR ".join([*towns, *(f'"{keyword}"' for keyword in LEAGUE_KEYWORDS)])
    return f"https://www.bing.com/news/search?q={quote_plus(f'site:{site} ({terms})')}&format=RSS"


def _historical_bing_urls(site: str, schools: list[dict], historical_range: str) -> list[str]:
    """One single-term query per town/keyword, not a combined OR query.
    Confirmed empirically (via curl against the real endpoint): a single
    bare/quoted term reliably puts a genuine match first, but Bing's
    ranking degrades badly as soon as an OR appears in the query - even 2
    OR'd terms bury real matches beneath generic "trending on this site"
    content. That precision loss is tolerable for the regular 30-minute
    poll (see _bing_url), but not for a backfill, where there's no later
    poll to eventually catch what this run missed. The tradeoff is far
    more requests (one per term, not per outlet) - acceptable for an
    occasional manual backfill, not for continuous production polling,
    which is why this path is historical-range-only."""
    towns = sorted({school["town"] for school in schools if school.get("town")})
    interval, _ = HISTORICAL_RANGES[historical_range]
    return [
        f"https://www.bing.com/news/search?q={quote_plus(f'site:{site} \"{term}\"')}&format=RSS&qft=interval%3d%22{interval}%22"
        for term in [*towns, *LEAGUE_KEYWORDS]
    ]


def load_feed_urls(schools: list[dict], historical_range: str | None = None) -> list[str]:
    """Normally, an outlet with its own RSS feed(s) (feeds.yaml's `rss`
    key) uses those, falling back to a single combined Bing News search
    query only when it has none. Pass `historical_range` (a key of
    HISTORICAL_RANGES) to force every outlet onto the Bing path instead,
    bounded to that freshness window and split into one query per
    term (see _historical_bing_urls) - see feeds.yaml's top comment for
    why."""
    with open(FEEDS_PATH) as f:
        sources = yaml.safe_load(f)["feeds"]

    urls = []
    for source in sources:
        if historical_range:
            urls.extend(_historical_bing_urls(source["site"], schools, historical_range))
        elif not source.get("rss"):
            urls.append(_bing_url(source["site"], schools))
        else:
            urls.extend(source["rss"])
    return urls
