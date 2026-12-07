"""Keyword pre-filter plus a single Claude Haiku call to confirm an
article is actually about Bay State Conference high school sports (not
just an incidental school-name mention) and to write a one-line summary.
Haiku was chosen deliberately for this - it's a cheap, high-volume
classification+summarization task, not one that needs Opus-tier
reasoning.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

import anthropic
import requests
import yaml

# schools.yaml (not high-schools.csv!) is the actual 10-school Bay State
# Conference member list - high-schools.csv is the statewide MIAA
# directory used elsewhere on the site for abbreviation lookups, and
# matching against it here would flag every Massachusetts high school as
# "BSC", not just the ten that actually are.
SCHOOLS_YAML_URL = "https://raw.githubusercontent.com/ZibingZhang/baystateconference/master/jekyll/_data/schools.yaml"

# The site's own sport list (/sports/) - sport names reported here are
# constrained (via _relevance_schema's enum, below) to exactly these titles,
# genderless (e.g. "Soccer", never "Boys Soccer"/"Girls Soccer") since
# that's how the site itself categorizes a sport.
SPORTS_YAML_URL = "https://raw.githubusercontent.com/ZibingZhang/baystateconference/master/jekyll/_data/sports.yaml"

# Phrases that indicate conference-wide coverage (e.g. a BSC standings
# roundup) even when no single school is named.
LEAGUE_KEYWORDS = ["Bay State Conference", "Bay State League"]

MODEL = "claude-haiku-4-5"


def _relevance_schema(matched_schools: list[str], sports: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "relevant": {
                "type": "boolean",
                "description": (
                    "True only if the article is substantively about one of the named "
                    "schools' sports teams or athletes (a game, a season, a player) - "
                    "not an incidental mention (e.g. a school named only as a town "
                    "landmark, or in an unrelated context)."
                ),
            },
            "schools": {
                "type": "array",
                "items": {"type": "string", "enum": matched_schools},
                "description": "Which of the named Bay State Conference school(s) the article is actually about - a subset of the schools named in the prompt.",
            },
            "sports": {
                "type": "array",
                "items": {"type": "string", "enum": sports},
                "description": "Every sport the article covers - a single article can cover more than one (e.g. a multi-sport roundup). Empty if not sports-specific.",
            },
            "summary": {
                "type": "string",
                "description": "One sentence summarizing the article, for a conference news feed.",
            },
            # Page-metadata date guessing (trafilatura/htmldate, see
            # extract.py) is unreliable - it can grab an unrelated on-page
            # timestamp, or truncate a UTC timestamp to the wrong local
            # day. The model is reading the actual visible text, which
            # usually states the date directly (a byline/dateline), so
            # query_search.py prefers this over extract.py's guess.
            "published": {
                "type": ["string", "null"],
                "description": (
                    "The article's publish date, exactly as stated in the text (e.g. a byline "
                    "or dateline like 'November 14, 2023'), converted to YYYY-MM-DD. Null if no "
                    "publish date is stated anywhere in the text - do not infer one from context "
                    "(an event date mentioned in the body is not the same as when the article "
                    "was published)."
                ),
            },
        },
        "required": ["relevant", "schools", "sports", "summary", "published"],
        "additionalProperties": False,
    }


@dataclass
class RelevanceResult:
    relevant: bool
    schools: list[str]
    sports: list[str]
    summary: str
    published: str | None


def load_schools() -> list[dict]:
    resp = requests.get(SCHOOLS_YAML_URL, timeout=15)
    resp.raise_for_status()
    schools = yaml.safe_load(resp.text)
    return [school for school in schools if school.get("school-name")]


def load_sports() -> list[str]:
    resp = requests.get(SPORTS_YAML_URL, timeout=15)
    resp.raise_for_status()
    return [sport["title"] for sport in yaml.safe_load(resp.text)]


def keyword_match(text: str, schools: list[dict]) -> list[str]:
    """Case-insensitive substring match against each BSC school's full
    name ("Needham High School") OR its bare town name ("Needham"),
    falling back to conference-wide keywords if neither matches anything.
    Matching on the bare town name too catches far more real coverage -
    team nicknames, headlines that only say the town, etc. - at the cost
    of more false positives, which is fine: this pass only needs to be
    high-recall, since the Haiku call downstream is what actually filters
    for precision. Cheap enough to run on every extracted article before
    spending that model call."""
    lowered = text.lower()
    matches = [
        school["school-name"]
        for school in schools
        if school["school-name"].lower() in lowered or school.get("town", "").lower() in lowered
    ]
    if not matches and any(keyword.lower() in lowered for keyword in LEAGUE_KEYWORDS):
        matches = ["Bay State Conference"]
    return matches


def assess_relevance(
    client: anthropic.Anthropic, article_text: str, matched_schools: list[str], sports: list[str]
) -> RelevanceResult:
    response = client.messages.create(
        model=MODEL,
        max_tokens=512,
        output_config={"format": {"type": "json_schema", "schema": _relevance_schema(matched_schools, sports)}},
        messages=[
            {
                "role": "user",
                "content": (
                    "The following news article mentions one or more of these Bay State "
                    "Conference (a Massachusetts high school athletic conference) schools: "
                    f"{', '.join(matched_schools)}.\n\n"
                    "Decide whether the article is substantively about that school's/those "
                    "schools' sports, identify every sport it covers if applicable, and write "
                    "a one-sentence summary.\n\n"
                    f"Article text:\n{article_text[:8000]}"
                ),
            }
        ],
    )
    text = next(block.text for block in response.content if block.type == "text")
    data = json.loads(text)
    return RelevanceResult(
        relevant=data["relevant"],
        schools=data["schools"],
        sports=data["sports"],
        summary=data["summary"],
        published=data["published"],
    )
