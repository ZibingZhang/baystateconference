"""Thin wrapper around trafilatura for extracting clean article body text
from a URL. Kept separate from lambda_function.py so the extraction
library can be swapped later without touching the rest of the pipeline.
"""
from __future__ import annotations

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
