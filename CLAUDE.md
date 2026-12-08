# Bay State Conference

A website for the Bay State Conference (Massachusetts high school athletic conference), plus a couple of standalone tools used alongside it.
See `README.md` for the canonical project description — this file is Claude-specific operating notes.

## Repo layout

- `jekyll/` — the public website.
  Jekyll static site, deployed to GitHub Pages by `.github/workflows/jekyll.yaml`.
  Local dev: `cd jekyll && bundle exec jekyll serve`.
  The swimming/diving archive's file-browser index (`assets/data/file-browser/sports/swimming-diving/archive/index.json`, fetched at runtime by `assets/js/file-browser.js`) is generated at build time by `jekyll/_plugins/swimming_archive_index_generator.rb` — not checked in itself — from the hand-tagged `jekyll/_data/file-browser/sports/swimming-diving/archive/files.json` (entries needing multi-view indexing) plus the hand-maintained base tree in `jekyll/_data/file-browser/sports/swimming-diving/archive/index.json` (currently just "Other Sites").
  `jekyll/_data/high-schools.csv` is the canonical MIAA member-school list (code/name/town/county) — the source of truth for school-abbreviation lookups, read directly by the Jekyll build (e.g. `meet_sheets_page_utils.rb`'s team-scores rendering) and fetched at runtime via `raw.githubusercontent.com` by `championshipentries`.
- `arbiterlive/` — `arbiter_schedule.py` fetches each team's schedule from ArbiterLive into `jekyll/_data/schedule/games.csv`, which the Jekyll build consumes.
  Not committed; fetched daily in CI (`fetch-schedule.yaml`) and cached for the Jekyll build.
  `fetch-schedule.yaml` has no `schedule:` cron of its own (GitHub Actions cron drifts unpredictably by hours under load) — it's dispatched externally once a day by `schedule-trigger/`'s AWS EventBridge rule, via the GitHub REST API's `workflow_dispatch` endpoint.
- `championshipentries/` — a React/Vite/MUI web app for coaches entering swim meet rosters and exporting them to Hytek EV3/HY3 formats.
  All state lives in `localStorage` (see `src/storage.ts`) — there is no backend.
  See the dedicated section below.
- `resources/miaa/` — MIAA data consumed by `championshipentries` (fetched at runtime via `raw.githubusercontent.com`, never read from the local filesystem): imported EV3 event files, one per meet, under `swimming-diving/<school-year>/<season>/<meet>/`.
  Raw per-meet result CSVs live separately, under `jekyll/_data/swimming-diving/<governing-body>/<school-year>/<season>/` for a governing body with only one meet per season (e.g. `bsc/2026-2027/fall/`) or `.../<season>/<meet>/` when there's more than one concurrent meet (e.g. `miaa/sectional/2026-2027/fall/north/`) — where Jekyll's `_data` mechanism loads them directly; `jekyll/_plugins/meet_sheets_page_generator.rb` normalizes them in memory at site-generation time.
  MIAA State nests the same way for a year scored across two divisions (`.../state/2026-2027/fall/division-1/`), but unlike Sectional both divisions still share one hub page rather than getting their own — see `team_scores_for` in that same plugin.
- `resources/news/` — the Bay State Conference news feed's data store: `index.json` (shard keys newest-first) plus one `<YYYY-MM>.json` shard per month of published articles.
  Lives only on the `news-data` branch (never merged into `master`, same reasoning as `arbiterlive/`'s `schedule-data` branch below) and is fetched at runtime via `raw.githubusercontent.com` by `jekyll/assets/js/news-feed.js` — nothing here is read at Jekyll build time, so new articles appear without a site rebuild.
- `rss-news/` — `function/lambda_function.py` polls the RSS feeds in `function/feeds.yaml` every 30 minutes (via AWS EventBridge + Lambda — GitHub Actions cron can't reliably run that often), looks for articles about Bay State Conference school sports (keyword pre-filter against `jekyll/_data/high-schools.csv`, then one Claude Haiku call per candidate to confirm relevance and write a one-line summary), and publishes confirmed matches to `resources/news/` on the `news-data` branch via the GitHub API.
  `function/` holds only what `template.yaml`'s `CodeUri` ships to Lambda; dev-only tooling (`local_run.py`, `README.md`, `.env`) stays one level up in `rss-news/` itself, since `sam build`'s Python packager has a fixed, non-configurable exclude list (no `.gitignore`/`.samignore` support) and would otherwise bundle it all into the deployed zip.
  Not wired into CI; deployed once via `sam deploy` from `rss-news/` (see `template.yaml`). GitHub PAT and Anthropic API key live in AWS SSM Parameter Store, not in this repo.
- `schedule-trigger/` — a small CloudFormation stack (plain CloudFormation, not SAM — no Lambda, just a single HTTP call) that dispatches `fetch-schedule.yaml` once a day via a classic EventBridge rule → API Destination hitting the GitHub REST API directly, because GitHub Actions' own `schedule:` cron is best-effort and drifts.
  Classic EventBridge rules, not EventBridge Scheduler — Scheduler has no API Destination target type.
  Same AWS account/region as `rss-news/` but its own stack and its own least-privilege GitHub PAT (Actions read/write only, vs. `rss-news`'s Contents-only PAT), stored separately in Secrets Manager (not SSM — `AWS::Events::Connection`'s `ApiKeyValue` doesn't support SSM's secure dynamic reference).
  Not wired into CI; deployed once via `aws cloudformation deploy` from `schedule-trigger/` (see `template.yaml` and `README.md`).
- `scripts/` — standalone Python utilities for MIAA data housekeeping (qualifying-standards sanity checks, rankings CSV sorting, score-column padding).
  Not wired into CI; run manually.
- `docs/hytek/` — reference docs for the Hytek EV3/HY3 file formats (`ev3-spec.md`, `hy3-spec.md`) that `championshipentries` reads/writes.
  Consult these before touching `src/hytek/`.

## championshipentries app

Commands (run from `championshipentries/`):
- `npm run dev` — Vite dev server (runs `generate:palette-tokens` first via `predev`)
- `npm run build` — `tsc -b && vite build`
- `npx tsc --noEmit` — type-check only
- `npm run lint` — `oxlint`
- `npm run format` / `npm run format:check` — `oxfmt`

Architecture notes:
- Single `AppData` blob (`meets`, `athletes`, `individualEntries`, `relayEntries`) persisted wholesale to `localStorage` — see `src/types.ts` and `src/storage.ts`.
- Undo/redo is in-memory only (`src/hooks/useHistory.ts`), wrapping every mutation.
- Business logic for a feature typically lives in a `src/hooks/use*.ts` hook (e.g. `useMeetActions`, `useMeetBackup`, `useHy3Export`) that takes `history` + callbacks (`showConfirm`/`showInfo`) and is wired into `App.tsx`; pure parsing/formatting logic lives in `src/domain/*.ts`; low-level file format parsing lives in `src/hytek/`.
- When adding a meet-level action (export, copy, etc.), follow the existing ID-remapping pattern in `useMeetActions.copyMeet` — new meet/athlete/entry IDs via `newId()`, athlete IDs remapped through a `Map` before being referenced by entries.
- No automated test suite yet — verify UI changes by running the dev server and driving it in a browser (see the `run` skill), not just `tsc`/`oxlint`.

## General

- Don't run destructive git operations, push, or commit unless explicitly asked.
- Commit messages: a concise, descriptive summary line and nothing else — leave the commit body empty.
- This is a solo/small-team hobby project — keep changes scoped and avoid introducing process (CI steps, test frameworks, etc.) the user hasn't asked for.
- When writing or editing Markdown files, put each sentence of prose on its own line (semantic linefeeds) instead of wrapping paragraphs to a fixed width.
  This keeps diffs localized to the sentence that actually changed, rather than reflowing an entire paragraph.
  Applies to prose paragraphs and list-item text; table cells and code blocks are exempt, since splitting those would break their syntax.
- Code comments (including Liquid `{%- comment -%}` doc blocks on `_includes`/`_layouts`) should explain the non-obvious *why* — hidden constraints, invariants, cross-file wiring, rejected alternatives — not restate what the code already says.
  Keep them tight: say a thing once, don't cross-reference another file's comment that says the same thing, and don't pad an explanation with redundant examples once the point is made.
