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


def current_shard_key(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


def publish_articles(github_token: str, articles: list[dict]) -> list[dict]:
    """Appends `articles` to the current month's shard, creating it (and
    prepending its key to index.json) if this is the first article of a
    new month. Returns the subset actually appended.

    Strictly additive: an incoming article whose `url` already exists in
    the current shard is skipped, never used to overwrite or remove
    anything already there. This is what makes it safe to call from
    local_run.py's --publish as well as the real Lambda - the two have
    separate "seen" tracking (DynamoDB vs. a local file), so without this
    check a local test run could re-add something production already
    published. It can only ever add a duplicate-free article; it can never
    take one away.

    No-ops (returns []) if `articles` is empty, so a run with nothing new
    skips the commit entirely - same convention as fetch-schedule.yaml's
    "No schedule changes; skipping commit."."""
    if not articles:
        return []

    shard_key = current_shard_key()
    shard_path = f"resources/news/{shard_key}.json"

    shard, shard_sha = _get_file(github_token, shard_path)
    shard = shard or []
    existing_urls = {entry["url"] for entry in shard}
    new_articles = [article for article in articles if article["url"] not in existing_urls]

    if not new_articles:
        return []

    shard = shard + new_articles
    _put_file(github_token, shard_path, shard, shard_sha, f"Add {len(new_articles)} article(s) to {shard_key}")

    index, index_sha = _get_file(github_token, INDEX_PATH)
    index = index or {"shards": []}
    if shard_key not in index["shards"]:
        index["shards"].insert(0, shard_key)
        index["updated"] = datetime.now(timezone.utc).isoformat()
        _put_file(github_token, INDEX_PATH, index, index_sha, f"Add {shard_key} shard to news index")

    return new_articles
