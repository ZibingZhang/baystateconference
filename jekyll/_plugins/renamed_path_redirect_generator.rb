# Redirects for swimming/diving URL prefixes renamed at various points in the
# site's history - some as recently as 2026-11-15/16/17 (bsc -> conference,
# twice, and sectionals -> sectional), others predating that from an even
# older nav scheme (bare "bsc"/"sectionals"/"states" dirs, before they moved
# under "meets/"; bare "<sport>/miaa"/"<sport>/nfhs", before
# sport_governing_body_page_generator.rb nested them under
# "organizations/") - with no redirect at the time, every page Google had
# already indexed under an old prefix just started 404ing instead. For each
# (old, new) pair below, mirrors every already-generated page under the new
# prefix into an old-prefix stub pointing at it, reusing the same
# redirect_to/exclude_from_directory mechanism _includes/head.html and the
# other page generators already use for current-season/latest shortcuts -
# just scoped here to a renamed subtree instead of a single page.
#
# Entries don't need to cover every historical rename exhaustively - this is
# for Google Search Console cleanup, not an audit trail, so only add pairs
# once a real indexed-404 shows up for that prefix.
#
# TTL: entries can be deleted individually, roughly six months after Google's
# had time to drop the old path and pick up the new one - check Search
# Console before removing one, since older prefixes (indexed for years) may
# take longer to fall off than the six months the original 2026-11 trio used.
#
# Must run at :low priority so every new-prefix page already exists in
# site.pages to redirect to by the time this scans for them - see
# page_tree_generator.rb's identical note on generator ordering.
module RenamedPathRedirect
  class Generator < Jekyll::Generator
    safe true
    priority :low

    REDIRECTS = {
      "sports/swimming-diving/meets/bsc" => "sports/swimming-diving/meets/conference",
      "sports/swimming-diving/meets/sectionals" => "sports/swimming-diving/meets/sectional",
      "sports/swimming-diving/awards/bsc" => "sports/swimming-diving/awards/conference",
      "sports/swimming-diving/bsc" => "sports/swimming-diving/meets/conference",
      "sports/swimming-diving/bsc/awards" => "sports/swimming-diving/awards/conference",
      "sports/swimming-diving/bsc/records" => "sports/swimming-diving/records/conference",
      "sports/swimming-diving/sectionals" => "sports/swimming-diving/meets/sectional",
      "sports/swimming-diving/states" => "sports/swimming-diving/meets/state",
      "sports/swimming-diving/dual-meets/results" => "sports/swimming-diving/meets/dual-meets",
      "sports/swimming-diving/emisca/awards" => "sports/swimming-diving/awards/emisca",
      "sports/swimming-diving/miaa/qualifying-standards" => "sports/swimming-diving/resources/miaa-qualifying-standards",
      "sports/swimming-diving/resources/archive" => "sports/swimming-diving/archive",
      "sports/swimming-diving/directory" => "sports/swimming-diving/schools",
    }.freeze

    # "<sport>/miaa" and "<sport>/nfhs" predate the "organizations/" nesting
    # for every sport, not just swimming-diving - found generically by
    # scanning for that segment instead of listing each sport slug by hand,
    # so a sport added later is covered automatically. Sports whose slug also
    # changed since then (hockey -> ice-hockey, indoor/outdoor-track ->
    # -and-field) aren't covered - that's a second rename stacked on this
    # one, not worth chasing for a handful of stale URLs. "emisca" rode along
    # on the same old per-sport-governing-body scheme as miaa/nfhs even
    # though sport_governing_body_page_generator.rb doesn't generate its page.
    ORGANIZATION_BODIES = %w[miaa nfhs emisca].freeze

    # Per-year rankings pages (one static page per season) got consolidated
    # into a single page per meet type at some point - there's no current
    # year-specific page left to mirror for these, unlike everything in
    # REDIRECTS above. Each old year path instead redirects to that one
    # consolidated page; the valid years come from the meet type's own
    # season folders (which still exist per year), not a hardcoded range.
    COLLAPSED_RANKINGS_REDIRECTS = {
      "sports/swimming-diving/sectionals/rankings" => "sports/swimming-diving/meets/sectional",
      "sports/swimming-diving/states/rankings" => "sports/swimming-diving/meets/state",
      "sports/swimming-diving/bsc/rankings" => "sports/swimming-diving/meets/conference",
    }.freeze

    def generate(site)
      redirects = REDIRECTS.merge(organization_body_redirects(site))

      redirects.each do |old_dir, new_dir|
        new_prefix = "/#{new_dir}/"

        site.pages.select { |page| page.data["permalink"].to_s.start_with?(new_prefix) }
                  .each do |page|
                    new_permalink = page.data["permalink"]
                    old_permalink = new_permalink.sub("/#{new_dir}/", "/#{old_dir}/")
                    next if shadowed_by_more_specific_redirect?(redirects, old_dir, old_permalink)

                    site.pages << build_redirect(site, old_dir, old_permalink, new_permalink)
                  end
      end

      generate_collapsed_rankings_redirects(site)
    end

    private

    def generate_collapsed_rankings_redirects(site)
      COLLAPSED_RANKINGS_REDIRECTS.each do |old_rankings_dir, meet_type_dir|
        new_permalink = "/#{meet_type_dir}/rankings/"
        next unless site.pages.any? { |page| page.data["permalink"] == new_permalink }

        season_years(site, meet_type_dir).each do |year|
          site.pages << build_redirect(site, old_rankings_dir, "/#{old_rankings_dir}/#{year}/", new_permalink)
        end
      end
    end

    def season_years(site, meet_type_dir)
      prefix = "/#{meet_type_dir}/"

      site.pages.filter_map do |page|
        permalink = page.data["permalink"].to_s
        next unless permalink.start_with?(prefix)

        year = permalink.delete_prefix(prefix).delete_suffix("/")
        year if year.match?(/\A\d{4}-\d{4}\z/)
      end
    end

    def organization_body_redirects(site)
      pattern = %r{\A/(sports/[^/]+)/organizations/(#{ORGANIZATION_BODIES.join('|')})/\z}

      site.pages.each_with_object({}) do |page, redirects|
        m = pattern.match(page.data["permalink"].to_s)
        next unless m

        redirects["#{m[1]}/#{m[2]}"] = "#{m[1]}/organizations/#{m[2]}"
      end
    end

    # A broad old_dir (e.g. "bsc", mirroring the whole meets/conference
    # subtree) can land on the same old path as a narrower, more specific
    # old_dir (e.g. "bsc/records", mirroring records/conference) that
    # points somewhere more correct. Let the narrower entry win rather than
    # emitting both and letting Jekyll's last-write-wins order decide.
    def shadowed_by_more_specific_redirect?(redirects, old_dir, old_permalink)
      redirects.keys.any? do |other_dir|
        other_dir != old_dir && other_dir.start_with?("#{old_dir}/") && old_permalink.start_with?("/#{other_dir}/")
      end
    end

    def build_redirect(site, old_dir, old_permalink, new_permalink)
      rest = old_permalink.delete_prefix("/#{old_dir}/").delete_suffix("/")
      dir = rest.empty? ? old_dir : "#{old_dir}/#{rest}"

      page = Jekyll::PageWithoutAFile.new(site, site.source, dir, "index.html")
      page.content = ""
      page.data.merge!(
        "layout" => "page",
        "title" => "Redirecting",
        "permalink" => old_permalink,
        "redirect_to" => new_permalink,
        "exclude_from_directory" => true,
        "sitemap" => false
      )
      page
    end
  end
end
