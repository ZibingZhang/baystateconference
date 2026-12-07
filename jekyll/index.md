---
layout: page
title: Bay State Conference
permalink: /
home_cards:
  - title: Schools
    icon: school
    url: /schools/
  - title: Sports
    icon: sports
    url: /sports/
  - title: News
    icon: newspaper
    url: /news/
  - title: Schedules
    icon: calendar_month
    url: /schedules/
---

{% include cards.html items=page.home_cards class="cards-2x2" %}

This is a hub for Bay State Conference athletics, built to make it easier to follow the ten schools that make up the league.
The Bay State Conference is split into two divisions: the Carey Division (Brookline, Framingham, Natick, Newton North, and Wellesley) and the Herget Division (Braintree, Milton, Needham, Walpole, and Weymouth).
Across those schools, the conference fields teams in dozens of sports, from football and basketball to track and field, swimming, and golf.
Here you'll find schedules and results for every game, updated daily, along with sport-specific pages that break down standings, rosters, and season history by school.

{% include todays-games.html %}

## In the News

{% include news-feed.html mode="home" limit=6 %}

[See the full archive →]({{ '/news/' | relative_url }})
