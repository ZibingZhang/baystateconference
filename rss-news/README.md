# rss-news

Polls RSS feeds (`function/feeds.yaml`) for coverage of Bay State Conference school sports, filters candidates by school name, confirms relevance with a single Claude Haiku call per candidate, and publishes confirmed matches to this repo's `news-data` branch.
In production this runs as an AWS Lambda on a 30-minute schedule (see `template.yaml`) - see the repo's `CLAUDE.md` for the full pipeline and how the site consumes the result.

## Running locally

```sh
cd rss-news
python3 -m venv .venv
.venv/bin/pip install -r function/requirements.txt
.venv/bin/python3 local_run.py
```

`local_run.py` runs the exact same pipeline as the real Lambda, minus AWS: by default it doesn't publish anywhere, it just prints the articles that would have been published, and nothing requires AWS credentials.
Pass `--publish` to also commit confirmed matches to the `news-data` branch on GitHub - a full end-to-end local test of what the real Lambda does, minus AWS itself (see Publishing for real below).

"Seen" state (which articles were already classified, and as what) persists across runs in `.local_run_seen.json` (gitignored) - the same article isn't re-extracted or re-sent to Haiku just because you ran this again. Delete that file to reprocess everything from scratch.

By default it calls the real Anthropic API for the relevance check, so it needs an API key.
Copy `.env.example` to `.env` and fill in a real key - `local_run.py` loads it automatically (via `python-dotenv`), so you don't have to pass `ANTHROPIC_API_KEY=...` on the command line every time:

```sh
cp .env.example .env   # then edit .env with a real key
.venv/bin/python3 local_run.py
```

`.env` is gitignored - it's never committed. `ANTHROPIC_API_KEY=sk-ant-... .venv/bin/python3 local_run.py` still works too, and overrides whatever's in `.env`.

## Flags

- `--no-llm` - skip the Haiku call entirely. Every article that passes the keyword filter is treated as relevant (with an empty sport/summary) - no `ANTHROPIC_API_KEY` needed, nothing billed. Useful for sanity-checking `feeds.yaml`/`extract.py`/the keyword matching in `relevance.py` for free before spending anything on the LLM step. Incompatible with `--publish` - that would commit every keyword match, unfiltered.
- `--limit N` - stop after `N` articles reach the relevance call, regardless of how many feeds/entries are left. Bounds API spend while testing against the full, unfiltered feed list in `feeds.yaml` - without it, a single run can rack up a lot more Haiku calls than you'd expect (see the note on keyword-match recall in `relevance.py`).
- `--seen-file PATH` - use a different "seen" file instead of the default `.local_run_seen.json`. Handy for keeping separate seen-state between, say, testing against the full feed list vs. one feed in isolation.
- `--publish` - actually commit confirmed matches to the `news-data` branch on GitHub, instead of just printing them. See Publishing for real below.
- `--historical-range {day,week,month}` - backfill older articles instead of relying on each outlet's own feed (which is just "latest N items" and can't reach back further than that). Forces every outlet in `feeds.yaml` onto a date-bounded Bing News search instead - see `function/feed_sources.py`. `month` is the largest option, since articles older than that outlive the production DynamoDB dedup table's own TTL anyway (see `lambda_function.py`'s `SEEN_TTL_SECONDS`). Issues one query per BSC town/keyword per outlet rather than one combined query, since testing found Bing's own ranking buries genuine matches as soon as an OR appears in the query - so this fires far more requests than a normal run.
- `--rate-limit N` - cap outbound requests/sec (feed fetches + article extraction) to this float. Defaults to `2.0` - a polite pace against the free, unauthenticated sites and Bing searches this hits, especially relevant for `--historical-range`'s much higher request volume. Pass `0` to disable.

Re-run with different flags as often as you want - nothing it does is destructive, and the "seen" file just means you're not re-paying for articles you already classified in an earlier run.

## Publishing for real

`--publish` makes this a full end-to-end local test of the real Lambda's behavior, minus AWS itself: it calls the same `github_publish.publish_articles()` the Lambda does, committing to the real `news-data` branch.

It needs `GITHUB_TOKEN` - a fine-grained PAT scoped to **only** this repo, with the **Contents** permission set to **Read and write** and nothing else (create one at github.com/settings/personal-access-tokens/new). Add it to `.env` alongside `ANTHROPIC_API_KEY`, or pass it on the command line:

```sh
./local_run.py --publish --limit 3
```

`publish_articles()` is strictly additive, on purpose: before appending, it checks the current month's shard on GitHub and skips any article whose URL is already there, rather than ever overwriting or duplicating it. That's what makes `--publish` safe to run against the same live branch the production Lambda writes to - a local test run can add something production hasn't seen yet, but it can never remove or clobber anything production already published.

One gap worth knowing: the local `--seen-file` doesn't distinguish "classified" from "actually committed." If you preview a batch first (without `--publish`) and then want to commit that exact batch, re-running with `--publish` will skip those URLs as already-seen and publish nothing. If you want to actually publish what you find, pass `--publish` from the start rather than previewing first.

## Deploying

`./deploy.sh` from this directory, after completing the one-time bootstrap (creating the `news-data` branch, and storing a GitHub PAT + Anthropic API key in SSM Parameter Store - see `template.yaml`'s `Parameters` section for the expected parameter names).
It clears out any `__pycache__`/`*.pyc` under `function/` (stray bytecode compiled for local dev under a different Python version than the Lambda runtime would otherwise get bundled into the deployed zip) and then runs `sam build && sam deploy` - `--guided` the first time, so it can prompt for and save deploy config to `samconfig.toml`, and plain `sam deploy` on subsequent runs.

## AWS console links

Everything's deployed to `us-east-2`.

- [Lambda](https://us-east-2.console.aws.amazon.com/lambda/home?region=us-east-2#/functions) - the `NewsFetcherFunction`, its config, and invocation logs.
- [DynamoDB](https://us-east-2.console.aws.amazon.com/dynamodbv2/home?region=us-east-2#tables) - the `SeenArticlesTable` that dedupes articles across runs.
- [Systems Manager Parameter Store](https://us-east-2.console.aws.amazon.com/systems-manager/parameters?region=us-east-2) - where the GitHub PAT and Anthropic API key live, as SecureStrings.
- [EventBridge Scheduler](https://us-east-2.console.aws.amazon.com/scheduler/home?region=us-east-2#/schedules) - the 30-minute schedule that triggers the Lambda.
- [CloudWatch Logs](https://us-east-2.console.aws.amazon.com/cloudwatch/home?region=us-east-2#logsV2:log-groups) - for debugging a failed or misbehaving run.
- [CloudFormation](https://us-east-2.console.aws.amazon.com/cloudformation/home?region=us-east-2#/stacks) - the `bsc-news` stack `sam deploy` manages.
