// Powers both the home-page "In the News" widget and the /news/ archive
// page. Both fetch resources/news/index.json + shard files straight from
// the news-data branch via raw.githubusercontent.com - nothing here is
// baked in at Jekyll build time (see rss-news/ and the repo's CLAUDE.md),
// so new articles show up without a site rebuild.
//
// Article objects come from rss-news/lambda_function.py and look like:
// { title, url, source, published, added, summary, schools: [...], sports: [...] }

function newsFeedRawUrl(root, path) {
  return `${root.replace(/\/+$/, "")}/${path}`;
}

async function fetchNewsFeedJson(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) throw new Error(`Request failed with status ${response.status}`);
  return response.json();
}

// Sorts newest-first by the article's own `published` date, not by
// `added` (when our pipeline happened to pick it up). Feeds are polled in
// a fixed order within each run, so an older article from a feed
// processed later could otherwise sort above a newer one from a feed
// processed earlier - real-world recency has to come from `published`.
// `added` only breaks ties between same-day articles, so same-day entries
// still land in discovery order rather than an arbitrary one.
function sortArticlesDesc(articles) {
  return [...articles].sort((a, b) => {
    const publishedCompare = (b.published || "").localeCompare(a.published || "");
    return publishedCompare !== 0 ? publishedCompare : (b.added || "").localeCompare(a.added || "");
  });
}

// Schools come through as full MIAA names ("Needham High School"); the
// "High School" suffix is redundant in a sports news feed, so it's
// stripped everywhere a school name is displayed.
function stripHighSchoolSuffix(name) {
  return name.replace(/\s+High School$/, "");
}

// Filter selections are mirrored to ?school=&sport=&source= via
// replaceState (see schedule-filter.js for the same pattern elsewhere on
// the site), so a filtered view can be bookmarked or shared.
function parseNewsFeedFiltersFromLocation() {
  const params = new URLSearchParams(window.location.search);
  return {
    school: params.get("school") || "",
    sport: params.get("sport") || "",
    source: params.get("source") || "",
  };
}

function syncNewsFeedFiltersToUrl(school, sport, source) {
  const params = new URLSearchParams(window.location.search);
  if (school) params.set("school", school);
  else params.delete("school");
  if (sport) params.set("sport", sport);
  else params.delete("sport");
  if (source) params.set("source", source);
  else params.delete("source");
  const query = params.toString();
  const url = window.location.pathname + (query ? `?${query}` : "") + window.location.hash;
  window.history.replaceState(null, "", url);
}

function formatArticleDate(isoDate) {
  if (!isoDate) return "";
  // `published` is a bare YYYY-MM-DD (no time), which Date() parses as UTC
  // midnight; toLocaleDateString() then renders it in the viewer's local
  // timezone, which can roll it back a day west of UTC. Parsing the
  // components directly keeps it anchored to the intended calendar date.
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  const date = match
    ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
    : new Date(isoDate);
  if (Number.isNaN(date.getTime())) return isoDate;
  return date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

// Built with createElement/textContent rather than innerHTML - article
// title/summary/source ultimately come from third-party RSS feeds (and an
// LLM relevance pass), so they're untrusted text, not markup.
function renderNewsFeedItem(article) {
  const li = document.createElement("li");
  li.className = "news-feed-item directory-file";

  const a = document.createElement("a");
  a.href = article.url;
  a.target = "_blank";
  a.rel = "noopener";

  const icon = document.createElement("span");
  icon.className = "material-symbols-outlined";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = "open_in_new";

  const body = document.createElement("span");
  body.className = "news-feed-item-body";

  const title = document.createElement("span");
  title.className = "news-feed-item-title";
  title.textContent = article.title || article.url;

  const meta = document.createElement("span");
  meta.className = "news-feed-item-meta";
  meta.textContent = [
    article.source,
    formatArticleDate(article.published),
    (article.sports || []).join(", "),
    (article.schools || []).map(stripHighSchoolSuffix).join(", "),
  ]
    .filter(Boolean)
    .join(" · ");

  body.append(title, meta);

  if (article.summary) {
    const summary = document.createElement("span");
    summary.className = "news-feed-item-summary";
    summary.textContent = article.summary;
    body.append(summary);
  }

  a.append(icon, body);
  li.append(a);
  return li;
}

function initNewsFeed(container) {
  const mode = container.dataset.mode || "home";
  const rawRoot = container.dataset.repoRawRoot;
  const limit = parseInt(container.dataset.limit, 10) || 6;

  const list = container.querySelector(".news-feed-list");
  const loading = container.querySelector(".news-feed-loading");
  const empty = container.querySelector(".news-feed-empty");
  const error = container.querySelector(".news-feed-error");
  const loadMoreBtn = container.querySelector(".news-feed-load-more");
  const schoolSelect = container.querySelector(".news-feed-filter-school");
  const sportSelect = container.querySelector(".news-feed-filter-sport");
  const sourceSelect = container.querySelector(".news-feed-filter-source");

  if (!rawRoot || !list) return;

  // Shard keys from index.json, newest first. loadedShardIndex tracks how
  // far into that list "Load more" has gotten; loadedArticles accumulates
  // every article from every shard fetched so far.
  let shardKeys = [];
  let loadedShardIndex = -1;
  let loadedArticles = [];

  // Shards are monthly but sparse (a dead month can hold zero articles,
  // a lively one 40+), so sizing the initial load - and each "Load more" -
  // by shard count would make the first screen wildly inconsistent.
  // Instead both pull in shards (always at least one) until they've added
  // 25+ articles or there's nothing left to load.
  const minArticlesPerLoadMore = 25;

  async function loadShardsUntilEnough() {
    const articlesBefore = loadedArticles.length;
    do {
      await loadNextShard();
    } while (
      loadedShardIndex < shardKeys.length - 1 &&
      loadedArticles.length - articlesBefore < minArticlesPerLoadMore
    );
  }

  // Rebuilds the filter dropdowns from whatever's loaded so far, since
  // older shards can introduce schools/sports not present in the newest
  // one. Preserves the current selection where it still applies.
  function populateFilterOptions() {
    if (!schoolSelect || !sportSelect || !sourceSelect) return;

    const schools = new Set();
    const sports = new Set();
    const sources = new Set();
    loadedArticles.forEach((article) => {
      (article.schools || []).forEach((school) => schools.add(school));
      (article.sports || []).forEach((sport) => sports.add(sport));
      if (article.source) sources.add(article.source);
    });

    function fillSelect(select, values, allLabel, formatLabel) {
      const currentValue = select.value;
      select.innerHTML = "";
      const allOption = document.createElement("option");
      allOption.value = "";
      allOption.textContent = allLabel;
      select.append(allOption);
      [...values].sort().forEach((value) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = formatLabel ? formatLabel(value) : value;
        select.append(option);
      });
      select.value = currentValue;
    }

    fillSelect(schoolSelect, schools, "All schools", stripHighSchoolSuffix);
    fillSelect(sportSelect, sports, "All sports");
    fillSelect(sourceSelect, sources, "All sources");
  }

  // Applies ?school=&sport=&source= from the URL once the dropdowns have
  // real options to match against - setting select.value before then has
  // no effect, since only the "All" option exists yet. A value with no
  // matching option (stale link, not yet loaded) is left as "All".
  function applyFiltersFromLocation() {
    const { school, sport, source } = parseNewsFeedFiltersFromLocation();
    if (schoolSelect && school) schoolSelect.value = school;
    if (sportSelect && sport) sportSelect.value = sport;
    if (sourceSelect && source) sourceSelect.value = source;
  }

  function syncFiltersToUrl() {
    syncNewsFeedFiltersToUrl(
      schoolSelect ? schoolSelect.value : "",
      sportSelect ? sportSelect.value : "",
      sourceSelect ? sourceSelect.value : "",
    );
  }

  function getFilteredArticles() {
    const school = schoolSelect ? schoolSelect.value : "";
    const sport = sportSelect ? sportSelect.value : "";
    const source = sourceSelect ? sourceSelect.value : "";

    let articles = sortArticlesDesc(loadedArticles);
    if (school) articles = articles.filter((article) => (article.schools || []).includes(school));
    if (sport) articles = articles.filter((article) => (article.sports || []).includes(sport));
    if (source) articles = articles.filter((article) => article.source === source);
    if (mode === "home") articles = articles.slice(0, limit);
    return articles;
  }

  function render() {
    const articles = getFilteredArticles();

    list.innerHTML = "";
    articles.forEach((article) => list.append(renderNewsFeedItem(article)));
    list.hidden = articles.length === 0;

    if (empty) empty.hidden = articles.length > 0;
    if (loadMoreBtn) loadMoreBtn.hidden = loadedShardIndex >= shardKeys.length - 1;
  }

  // A filter combination can match far fewer of the articles loaded so
  // far than it would if older, not-yet-fetched shards were pulled in too
  // - schools and sports aren't evenly distributed across months. Rather
  // than leaving the visitor looking at a sparse (or empty) list next to
  // an unclicked "Load more" button, keep pulling shards on their behalf
  // until the filtered result reaches the same minArticlesPerLoadMore bar
  // loadShardsUntilEnough uses, or index.json is exhausted.
  async function fetchMoreWhileFilteredBelowMinimum() {
    if (!loadMoreBtn) return;
    let fetchedMore = false;
    while (
      getFilteredArticles().length < minArticlesPerLoadMore &&
      loadedShardIndex < shardKeys.length - 1
    ) {
      fetchedMore = true;
      setLoadMoreBtnLoading(true);
      await loadShardsUntilEnough();
      populateFilterOptions();
      render();
    }
    if (fetchedMore) setLoadMoreBtnLoading(false);
  }

  // Fetches the next not-yet-loaded shard and merges it in. A shard that's
  // listed in index.json but 404s (e.g. a race with the Lambda's own
  // two-file commit) is skipped rather than blocking everything already
  // loaded.
  //
  // Shard keys are newest-first, so index 0 is the current month's shard -
  // the one the Lambda is still appending to every 30 minutes. That one
  // bypasses the HTTP cache so new articles show up without a reload;
  // every older shard is done being written to, so the browser's normal
  // caching is fine (and saves a request on repeat visits).
  async function loadNextShard() {
    if (loadedShardIndex >= shardKeys.length - 1) return;
    loadedShardIndex += 1;
    const shardKey = shardKeys[loadedShardIndex];
    const options = loadedShardIndex === 0 ? { cache: "no-store" } : undefined;
    try {
      const shardArticles = await fetchNewsFeedJson(
        newsFeedRawUrl(rawRoot, `resources/news/${shardKey}.json`),
        options,
      );
      loadedArticles = loadedArticles.concat(shardArticles);
    } catch {
      // leave loadedShardIndex advanced so "Load more" doesn't retry it forever
    }
  }

  async function init() {
    try {
      // index.json itself must never be cached - it's how the client
      // learns a new monthly shard exists.
      const index = await fetchNewsFeedJson(newsFeedRawUrl(rawRoot, "resources/news/index.json"), {
        cache: "no-store",
      });
      shardKeys = Array.isArray(index.shards) ? index.shards : [];
      await loadShardsUntilEnough();

      if (loading) loading.hidden = true;
      populateFilterOptions();
      applyFiltersFromLocation();
      render();
      await fetchMoreWhileFilteredBelowMinimum();
    } catch {
      if (loading) loading.hidden = true;
      if (error) error.hidden = false;
    }
  }

  // Swaps the button's label for the same spinner+text pattern as the
  // page-level loading indicator, so a slow shard fetch doesn't look like
  // the click did nothing.
  function setLoadMoreBtnLoading(isLoading) {
    loadMoreBtn.disabled = isLoading;
    loadMoreBtn.innerHTML = "";
    if (!isLoading) {
      loadMoreBtn.textContent = "Load more";
      return;
    }
    const icon = document.createElement("span");
    icon.className = "material-symbols-outlined icon-spin";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "progress_activity";
    const label = document.createElement("span");
    label.textContent = "Loading…";
    loadMoreBtn.append(icon, label);
  }

  if (loadMoreBtn) {
    loadMoreBtn.addEventListener("click", async () => {
      setLoadMoreBtnLoading(true);
      await loadShardsUntilEnough();
      populateFilterOptions();
      render();
      setLoadMoreBtnLoading(false);
    });
  }

  async function onFilterChange() {
    render();
    syncFiltersToUrl();
    await fetchMoreWhileFilteredBelowMinimum();
  }

  if (schoolSelect) schoolSelect.addEventListener("change", onFilterChange);
  if (sportSelect) sportSelect.addEventListener("change", onFilterChange);
  if (sourceSelect) sourceSelect.addEventListener("change", onFilterChange);

  init();
}

function initNewsFeeds() {
  document.querySelectorAll(".news-feed").forEach(initNewsFeed);
}

initNewsFeeds();
