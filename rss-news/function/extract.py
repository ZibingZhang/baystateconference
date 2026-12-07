"""Thin wrapper around trafilatura for extracting clean article body text
from a URL. Kept separate from lambda_function.py so the extraction
library can be swapped later without touching the rest of the pipeline.
"""
from __future__ import annotations

import json

import trafilatura
from trafilatura.settings import use_config

# Some news sites serve a stripped-down page to requests with no
# recognizable browser UA - matches the UA arbiterlive/arbiter_schedule.py
# already uses for the same reason.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)

# trafilatura.fetch_url() takes a ConfigParser, not a user_agent kwarg -
# USER_AGENTS (plural; it accepts a newline-separated list to rotate
# through) is the config key it reads the UA from.
_CONFIG = use_config()
_CONFIG.set("DEFAULT", "USER_AGENTS", USER_AGENT)


def extract_article_text(url: str) -> str | None:
    """Fetches `url` and returns its extracted body text, or None if the
    page couldn't be fetched or no article content was found."""
    downloaded = trafilatura.fetch_url(url, config=_CONFIG)
    if downloaded is None:
        return None
    return trafilatura.extract(downloaded, config=_CONFIG)


def extract_article(url: str) -> dict | None:
    """query_search.py-only: like extract_article_text(), but also pulls
    trafilatura's metadata guess for title/byline-site/publish date -
    needed there because a Bing web search result (unlike an RSS feed
    entry) carries none of that itself. Returns None under the same
    conditions as extract_article_text().

    "published" is trafilatura/htmldate's metadata-date guess and can be
    None, or simply wrong - seen in practice grabbing an unrelated on-page
    timestamp when no real date metadata exists, and truncating a UTC
    timestamp to the wrong local day when it does. query_search.py treats
    this as a fallback behind assess_relevance()'s own `published`, which
    is read from the article's actual visible text."""
    downloaded = trafilatura.fetch_url(url, config=_CONFIG)
    if downloaded is None:
        return None
    result = trafilatura.extract(downloaded, config=_CONFIG, output_format="json", with_metadata=True)
    if result is None:
        return None
    data = json.loads(result)
    if not data.get("text"):
        return None
    return {
        "text": data["text"],
        "title": data.get("title") or url,
        "source": data.get("sitename") or data.get("hostname") or url,
        "published": data.get("date"),
    }
