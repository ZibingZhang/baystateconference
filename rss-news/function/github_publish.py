"""Publishes confirmed news-feed matches to the `news-data` branch via the
GitHub Contents API, sharded by month (resources/news/<YYYY-MM>.json) plus
a resources/news/index.json manifest listing shard keys newest-first. This
keeps both this Lambda's per-run read/write and the site's runtime fetch
bounded forever, instead of ever touching one ever-growing file.

The branch is never merged into master, so these commits never trigger a
Jekyll rebuild - see the repo's CLAUDE.md for the one-time bootstrap steps
that create it.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

import requests

OWNER = "ZibingZhang"
REPO = "baystateconference"
BRANCH = "news-data"
API_ROOT = f"https://api.github.com/repos/{OWNER}/{REPO}/contents"

INDEX_PATH = "resources/news/index.json"


def _headers(github_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _get_file(github_token: str, path: str) -> tuple[Any, str | None]:
    """Returns (parsed_json, sha) for `path` on the news-data branch, or
    (None, None) if the file doesn't exist yet (first run, or the first
    article of a new month)."""
    resp = requests.get(
        f"{API_ROOT}/{path}",
        headers=_headers(github_token),
        params={"ref": BRANCH},
        timeout=15,
    )
    if resp.status_code == 404:
        return None, None
    resp.raise_for_status()
    data = resp.json()
    content = base64.b64decode(data["content"]).decode("utf-8")
    return json.loads(content), data["sha"]


def _put_file(github_token: str, path: str, data: Any, sha: str | None, message: str) -> None:
    body: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode((json.dumps(data, indent=2) + "\n").encode("utf-8")).decode("ascii"),
        "branch": BRANCH,
    }
    if sha is not None:
        body["sha"] = sha
    resp = requests.put(f"{API_ROOT}/{path}", headers=_headers(github_token), json=body, timeout=15)
    resp.raise_for_status()


def _sorted_shard(shard: list[dict]) -> list[dict]:
    """Newest `published` date first, then alphabetically (A-Z) by
    `title` within a given date - keeps the shard readable as a
    changelog instead of ordered by whatever order the pipeline happened
    to process feeds in.

    Two stable passes rather than one `reverse=True` sort on a combined
    key: `reverse=True` would flip title to Z-A along with the date,
    since both ends of a single key tuple get reversed together. Sorting
    ascending by title first, then stably re-sorting descending by date,
    keeps the title order Python's sort already guarantees stable."""
    by_title = sorted(shard, key=lambda article: article.get("title", "").casefold())
    return sorted(by_title, key=lambda article: article.get("published", ""), reverse=True)


def publish_articles(github_token: str, articles: list[dict]) -> list[dict]:
    """Appends `articles` to the shard for each article's own `published`
    month (not when the pipeline happened to pick it up - a `--historical-
    range` backfill or a slow news cycle can easily land articles from
    several different months in one run), creating a shard - and adding
    its key to index.json - the first time a given month is seen. Returns
    the subset actually appended.

    The merged shard is re-sorted (newest `published` first, then
    alphabetically by `title` within a date) before writing, so the file
    itself reads in a sensible order rather than in pipeline-processing
    order - `news-feed.js` re-sorts at render time anyway, but keeping the
    source file ordered too makes it legible when browsed directly on
    GitHub.

    Strictly additive: an incoming article whose `url` already exists in
    its shard is skipped, never used to overwrite or remove anything
    already there. This is what makes it safe to call from local_run.py's
    --publish as well as the real Lambda - the two have separate "seen"
    tracking (DynamoDB vs. a local file), so without this check a local
    test run could re-add something production already published. It can
    only ever add a duplicate-free article; it can never take one away.

    No-ops (returns []) if `articles` is empty, so a run with nothing new
    skips the commit entirely - same convention as fetch-schedule.yaml's
    "No schedule changes; skipping commit."."""
    if not articles:
        return []

    by_shard_key: dict[str, list[dict]] = {}
    for article in articles:
        by_shard_key.setdefault(article["published"][:7], []).append(article)

    index, index_sha = _get_file(github_token, INDEX_PATH)
    index = index or {"shards": []}
    index_dirty = False

    new_articles: list[dict] = []
    for shard_key, candidates in by_shard_key.items():
        shard_path = f"resources/news/{shard_key}.json"

        shard, shard_sha = _get_file(github_token, shard_path)
        shard = shard or []
        existing_urls = {entry["url"] for entry in shard}
        shard_new_articles = [article for article in candidates if article["url"] not in existing_urls]

        if not shard_new_articles:
            continue

        shard = _sorted_shard(shard + shard_new_articles)
        _put_file(
            github_token, shard_path, shard, shard_sha, f"Add {len(shard_new_articles)} article(s) to {shard_key}"
        )
        new_articles.extend(shard_new_articles)

        if shard_key not in index["shards"]:
            index["shards"].append(shard_key)
            index_dirty = True

    if index_dirty:
        index["shards"].sort(reverse=True)
        index["updated"] = datetime.now(timezone.utc).isoformat()
        _put_file(github_token, INDEX_PATH, index, index_sha, "Update news index")

    return new_articles
