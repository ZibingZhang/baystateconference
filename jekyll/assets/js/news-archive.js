// Powers the /news/archive/ page: browse resources/news/ (on the news-data
// branch, fetched client-side - see rss-news/ and the repo's CLAUDE.md) by
// year, then by month, since shards are already one per month ("2026-12").
// Only the shard for whichever month is actually opened gets fetched.
//
// Deliberately self-contained rather than sharing code with
// assets/js/news-feed.js (the home-widget + flat "Load more" list at
// /news/) - duplicating these small helpers keeps the two features from
// being able to regress each other.
//
// Article objects come from rss-news/lambda_function.py and look like:
// { title, url, source, published, added, summary, schools: [...], sports: [...] }

function newsArchiveRawUrl(root, path) {
  return `${root.replace(/\/+$/, "")}/${path}`;
}

async function fetchNewsArchiveJson(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`Request failed with status ${response.status}`);
  return response.json();
}

// Sorts newest-first by the article's own `published` date - see
// news-feed.js's sortArticlesDesc for why `published` (not `added`) drives
// the ordering, and why `added` only breaks same-day ties.
function sortNewsArchiveArticlesDesc(articles) {
  return [...articles].sort((a, b) => {
    const publishedCompare = (b.published || "").localeCompare(a.published || "");
    return publishedCompare !== 0 ? publishedCompare : (b.added || "").localeCompare(a.added || "");
  });
}

function stripNewsArchiveHighSchoolSuffix(name) {
  return name.replace(/\s+High School$/, "");
}

function formatNewsArchiveDate(isoDate) {
  if (!isoDate) return "";
  // `published` is a bare YYYY-MM-DD (no time) - parse the components
  // directly rather than via Date() + toLocaleDateString(), which can roll
  // the date back a day west of UTC. See news-feed.js's formatArticleDate.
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
function renderNewsArchiveArticle(article) {
  const li = document.createElement("li");
  li.className = "news-archive-item directory-file";

  const a = document.createElement("a");
  a.href = article.url;
  a.target = "_blank";
  a.rel = "noopener";

  const icon = document.createElement("span");
  icon.className = "material-symbols-outlined";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = "open_in_new";

  const body = document.createElement("span");
  body.className = "news-archive-item-body";

  const title = document.createElement("span");
  title.className = "news-archive-item-title";
  title.textContent = article.title || article.url;

  const meta = document.createElement("span");
  meta.className = "news-archive-item-meta";
  meta.textContent = [
    article.source,
    formatNewsArchiveDate(article.published),
    (article.sports || []).join(", "),
    (article.schools || []).map(stripNewsArchiveHighSchoolSuffix).join(", "),
  ]
    .filter(Boolean)
    .join(" · ");

  body.append(title, meta);

  if (article.summary) {
    const summary = document.createElement("span");
    summary.className = "news-archive-item-summary";
    summary.textContent = article.summary;
    body.append(summary);
  }

  a.append(icon, body);
  li.append(a);
  return li;
}

const NEWS_ARCHIVE_MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

function parseNewsArchiveShardKey(shardKey) {
  const [year, month] = shardKey.split("-");
  return { year, month: Number(month) };
}

// Groups shard keys ("2026-12") by year, each year's months sorted
// chronologically (January first) - independent of index.json's own
// ordering. Years themselves still list newest first, see `years` below.
function groupNewsArchiveShardsByYear(shardKeys) {
  const years = new Map();
  shardKeys.forEach((key) => {
    const { year, month } = parseNewsArchiveShardKey(key);
    if (!years.has(year)) years.set(year, []);
    years.get(year).push({ key, month });
  });
  years.forEach((months) => months.sort((a, b) => a.month - b.month));
  return years;
}

function isPlainNewsArchiveClick(event) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
}

function initNewsArchive(browser) {
  const rawRoot = browser.dataset.repoRawRoot;
  const list = browser.querySelector(".news-archive-list");
  const loading = browser.querySelector(".news-archive-loading");
  const empty = browser.querySelector(".news-archive-empty");
  const error = browser.querySelector(".news-archive-error");
  const filters = browser.querySelector(".news-archive-filters");
  const schoolSelect = browser.querySelector(".news-archive-filter-school");
  const sportSelect = browser.querySelector(".news-archive-filter-sport");
  const sourceSelect = browser.querySelector(".news-archive-filter-source");

  if (!rawRoot || !list) return;

  let yearsByKey = new Map(); // year -> [{ key, month }], months newest first
  let years = []; // sorted newest first
  const shardCache = new Map(); // shardKey -> articles[], fetched on demand

  let currentYear = null;
  let currentShardKey = null;
  // Backs the filter <select> change handlers, which are wired once below
  // rather than re-bound on every month visited.
  let currentArticles = [];
  // Filters from a URL a visitor landed on, applied once the open month's
  // dropdowns have real options to match against (see showMonth) - unlike
  // currentArticles, this is only ever set from parseLocationState() and
  // consumed immediately after, never read back out.
  let pendingFilterState = null;

  // Reads live from the selects rather than being passed in, so every
  // caller (breadcrumbs, year/month nav links, popstate) carries forward
  // whatever's currently chosen without having to thread it through.
  function currentFilterValues() {
    return {
      school: schoolSelect ? schoolSelect.value : "",
      sport: sportSelect ? sportSelect.value : "",
      source: sourceSelect ? sourceSelect.value : "",
    };
  }

  function pageHrefFor(year, shardKey) {
    const params = new URLSearchParams();
    if (year) params.set("year", year);
    if (shardKey) params.set("month", String(parseNewsArchiveShardKey(shardKey).month));
    const { school, sport, source } = currentFilterValues();
    if (school) params.set("school", school);
    if (sport) params.set("sport", sport);
    if (source) params.set("source", source);
    const query = params.toString();
    return query ? `${window.location.pathname}?${query}` : window.location.pathname;
  }

  // Filter selections are mirrored to ?school=&sport=&source= via
  // replaceState (see schedule-filter.js for the same pattern elsewhere on
  // the site), merged onto whatever ?year=&month= is already there.
  function syncFiltersToUrl() {
    const params = new URLSearchParams(window.location.search);
    const { school, sport, source } = currentFilterValues();
    if (school) params.set("school", school);
    else params.delete("school");
    if (sport) params.set("sport", sport);
    else params.delete("sport");
    if (source) params.set("source", source);
    else params.delete("source");
    const query = params.toString();
    window.history.replaceState(null, "", query ? `${window.location.pathname}?${query}` : window.location.pathname);
  }

  // Reads ?year=&month=&school=&sport=&source= from the URL, falling back
  // to the top level when year/month is missing or doesn't match a real
  // shard (e.g. hand-edited).
  function parseLocationState() {
    const params = new URLSearchParams(window.location.search);
    const filters = {
      school: params.get("school") || "",
      sport: params.get("sport") || "",
      source: params.get("source") || "",
    };
    const year = params.get("year");
    if (!year || !yearsByKey.has(year)) return { year: null, shardKey: null, filters };

    const monthParam = params.get("month");
    if (!monthParam) return { year, shardKey: null, filters };

    const shardKey = `${year}-${String(Number(monthParam)).padStart(2, "0")}`;
    const monthExists = yearsByKey.get(year).some((m) => m.key === shardKey);
    return { year, shardKey: monthExists ? shardKey : null, filters };
  }

  // Mirrors file-browser.js's updateBreadcrumbs (same #breadcrumb-list/
  // #breadcrumb-current DOM convention, read-only here) so the archive's
  // year/month drill-down reads like every other dynamic-path page on the
  // site, without this page needing to load file-browser.js itself.
  function updateBreadcrumbs() {
    const breadcrumbList = document.getElementById("breadcrumb-list");
    const currentCrumb = document.getElementById("breadcrumb-current");
    if (!breadcrumbList || !currentCrumb) return;

    breadcrumbList.querySelectorAll(".breadcrumb-dynamic").forEach((el) => el.remove());

    if (!currentYear) {
      currentCrumb.hidden = false;
      return;
    }

    const pageTitle = currentCrumb.textContent;
    const pageHref = currentCrumb.dataset.href || pageHrefFor(null, null);

    function addCrumb(label, href, onClick) {
      const li = document.createElement("li");
      li.className = "breadcrumb-dynamic";
      const a = document.createElement("a");
      a.href = href;
      a.textContent = label;
      a.addEventListener("click", (event) => {
        if (!isPlainNewsArchiveClick(event)) return;
        event.preventDefault();
        onClick();
      });
      li.appendChild(a);
      currentCrumb.before(li);
    }

    function addCurrentCrumb(label) {
      const li = document.createElement("li");
      li.className = "breadcrumb-dynamic";
      li.textContent = label;
      li.setAttribute("aria-current", "page");
      currentCrumb.before(li);
    }

    addCrumb(pageTitle, pageHref, () => navigateTo(null, null));

    if (currentShardKey) {
      addCrumb(currentYear, pageHrefFor(currentYear, null), () => navigateTo(currentYear, null));
      addCurrentCrumb(NEWS_ARCHIVE_MONTH_NAMES[parseNewsArchiveShardKey(currentShardKey).month - 1]);
    } else {
      addCurrentCrumb(currentYear);
    }

    currentCrumb.hidden = true;
  }

  function renderNavRow(label, meta, href, onClick, iconName) {
    const li = document.createElement("li");
    li.className = "directory-file";

    const a = document.createElement("a");
    a.href = href;
    a.addEventListener("click", (event) => {
      if (!isPlainNewsArchiveClick(event)) return;
      event.preventDefault();
      onClick();
    });

    const icon = document.createElement("span");
    icon.className = "material-symbols-outlined";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = iconName;

    const name = document.createElement("span");
    name.className = "file-browser-name";
    name.textContent = label;

    a.append(icon, name);

    if (meta) {
      const count = document.createElement("span");
      count.className = "file-browser-item-count";
      count.textContent = meta;
      a.append(count);
    }

    li.append(a);
    return li;
  }

  function showEmptyOrList(hasRows, message) {
    list.hidden = !hasRows;
    if (empty) {
      empty.textContent = message;
      empty.hidden = hasRows;
    }
  }

  function renderYearList() {
    if (filters) filters.hidden = true;
    if (error) error.hidden = true;
    list.innerHTML = "";
    years.forEach((year) => {
      const months = yearsByKey.get(year);
      list.append(
        renderNavRow(
          year,
          `${months.length} month${months.length === 1 ? "" : "s"}`,
          pageHrefFor(year, null),
          () => navigateTo(year, null),
          "calendar_month"
        )
      );
    });
    showEmptyOrList(years.length > 0, "No articles yet.");
  }

  function renderMonthList(year) {
    if (filters) filters.hidden = true;
    if (error) error.hidden = true;
    list.innerHTML = "";
    const months = yearsByKey.get(year) || [];
    months.forEach(({ key, month }) => {
      list.append(
        renderNavRow(
          NEWS_ARCHIVE_MONTH_NAMES[month - 1],
          "",
          pageHrefFor(year, key),
          () => navigateTo(year, key),
          "newspaper"
        )
      );
    });
    showEmptyOrList(months.length > 0, "No articles for this year.");
  }

  // Rebuilds the filter dropdowns from the open month's articles.
  // Preserves the current selection where it still applies.
  function populateFilterOptions(articles) {
    if (!schoolSelect || !sportSelect || !sourceSelect) return;

    const schools = new Set();
    const sports = new Set();
    const sources = new Set();
    articles.forEach((article) => {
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

    fillSelect(schoolSelect, schools, "All schools", stripNewsArchiveHighSchoolSuffix);
    fillSelect(sportSelect, sports, "All sports");
    fillSelect(sourceSelect, sources, "All sources");
  }

  function renderArticles(articles) {
    const school = schoolSelect ? schoolSelect.value : "";
    const sport = sportSelect ? sportSelect.value : "";
    const source = sourceSelect ? sourceSelect.value : "";

    let filtered = sortNewsArchiveArticlesDesc(articles);
    if (school) filtered = filtered.filter((article) => (article.schools || []).includes(school));
    if (sport) filtered = filtered.filter((article) => (article.sports || []).includes(sport));
    if (source) filtered = filtered.filter((article) => article.source === source);

    list.innerHTML = "";
    filtered.forEach((article) => list.append(renderNewsArchiveArticle(article)));
    showEmptyOrList(
      filtered.length > 0,
      articles.length > 0 ? "No articles match these filters." : "No articles for this month."
    );
  }

  async function showMonth(shardKey) {
    if (error) error.hidden = true;
    if (filters) filters.hidden = true;
    if (loading) loading.hidden = false;
    list.hidden = true;

    let articles = shardCache.get(shardKey);
    if (!articles) {
      try {
        articles = await fetchNewsArchiveJson(newsArchiveRawUrl(rawRoot, `resources/news/${shardKey}.json`));
        shardCache.set(shardKey, articles);
      } catch {
        if (loading) loading.hidden = true;
        if (error) {
          error.textContent = "Unable to load this month's articles. Please try again later.";
          error.hidden = false;
        }
        return;
      }
    }

    currentArticles = articles;
    if (loading) loading.hidden = true;
    if (filters) filters.hidden = false;
    populateFilterOptions(currentArticles);
    if (pendingFilterState) {
      if (schoolSelect && pendingFilterState.school) schoolSelect.value = pendingFilterState.school;
      if (sportSelect && pendingFilterState.sport) sportSelect.value = pendingFilterState.sport;
      if (sourceSelect && pendingFilterState.source) sourceSelect.value = pendingFilterState.source;
      pendingFilterState = null;
    }
    renderArticles(currentArticles);
  }

  function render() {
    if (currentShardKey) {
      showMonth(currentShardKey);
    } else if (currentYear) {
      renderMonthList(currentYear);
    } else {
      renderYearList();
    }
    updateBreadcrumbs();
  }

  function navigateTo(year, shardKey) {
    currentYear = year;
    currentShardKey = shardKey;
    window.history.pushState(null, "", pageHrefFor(year, shardKey));
    render();
  }

  function onFilterChange() {
    renderArticles(currentArticles);
    syncFiltersToUrl();
  }

  if (schoolSelect) schoolSelect.addEventListener("change", onFilterChange);
  if (sportSelect) sportSelect.addEventListener("change", onFilterChange);
  if (sourceSelect) sourceSelect.addEventListener("change", onFilterChange);

  window.addEventListener("popstate", () => {
    const state = parseLocationState();
    currentYear = state.year;
    currentShardKey = state.shardKey;
    pendingFilterState = state.filters;
    render();
  });

  async function init() {
    try {
      const index = await fetchNewsArchiveJson(newsArchiveRawUrl(rawRoot, "resources/news/index.json"));
      const shardKeys = Array.isArray(index.shards) ? index.shards : [];
      yearsByKey = groupNewsArchiveShardsByYear(shardKeys);
      years = [...yearsByKey.keys()].sort((a, b) => b.localeCompare(a));

      const state = parseLocationState();
      currentYear = state.year;
      currentShardKey = state.shardKey;
      pendingFilterState = state.filters;

      if (loading) loading.hidden = true;
      render();
    } catch {
      if (loading) loading.hidden = true;
      if (error) {
        error.textContent = "Unable to load the news archive. Please try again later.";
        error.hidden = false;
      }
    }
  }

  init();
}

function initNewsArchives() {
  document.querySelectorAll(".news-archive").forEach(initNewsArchive);
}

initNewsArchives();
