# Temporary redirects for three swimming/diving URL prefixes renamed on
# 2026-11-15/16/17 (bsc -> conference, twice, and sectionals -> sectional)
# with no redirect at the time - every page Google had already indexed under
# the old prefix just started 404ing instead. For each (old, new) pair below,
# mirrors every already-generated page under the new prefix into an
# old-prefix stub pointing at it, reusing the same redirect_to/
# exclude_from_directory mechanism _includes/head.html and the other page
# generators already use for current-season/latest shortcuts - just scoped
# here to a renamed subtree instead of a single page.
#
# TTL: delete this file (and REDIRECTS) around 2027-06-06 - six months out,
# once Google's had time to drop the old paths and pick up the new ones.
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
    }.freeze

    def generate(site)
      REDIRECTS.each do |old_dir, new_dir|
        new_prefix = "/#{new_dir}/"

        site.pages.select { |page| page.data["permalink"].to_s.start_with?(new_prefix) }
                  .each { |page| site.pages << build_redirect(site, old_dir, new_dir, page.data["permalink"]) }
      end
    end

    private

    def build_redirect(site, old_dir, new_dir, new_permalink)
      old_permalink = new_permalink.sub("/#{new_dir}/", "/#{old_dir}/")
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
