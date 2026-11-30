# Google Trends signal algorithm

The worker reads Google's public [Trending Now RSS feed](https://trends.google.com/trending/rss?geo=US) every three hours. It stores one timestamped snapshot per successful read in Neon. The feed reports current rising queries and approximate traffic bands; it does not provide Etsy keyword volumes, listing competition, sales, or a complete search history.

## Score

Each active query receives a 0–100 **trend signal score**:

| Component | Weight | Calculation |
| --- | ---: | --- |
| Search interest | 0–35 | Log-scaled lower bound of Google's approximate RSS traffic band. The displayed band remains visible so a score is not mistaken for an exact count. |
| Momentum | 0–30 | Current traffic lower bound compared with the average of the previous successful snapshots among the most recent eight. A query missing from a successful snapshot contributes zero to that baseline. With no prior snapshot, momentum is neutral and growth is not shown. |
| Persistence | 0–20 | Five points for each of the most recent four successful snapshots where the query appeared. |
| Product fit | 0 or 15 | Deterministic keyword match against generic POD categories such as apparel, drinkware, wall decor, gifts, seasonal, wedding, and pets. No match is labelled `not_assessed`. |

Confidence is `low` before four successful snapshots, `medium` for four through seven, and `high` from eight onward. Scores are sorted highest first. Repeated scans are de-duplicated by query within a scan.

## Safety and interpretation

- Google Trends reflects sampled and normalized search interest. It is not absolute search volume and does not prove purchase intent. See Google's [data FAQ](https://support.google.com/trends/answer/4365533?hl=en) and [API alpha information](https://developers.google.com/search/apis/trends).
- This worker does not create product candidates, estimate Etsy competition, publish listings, or contact Etsy/Printful.
- Category matching is only a rough relevance hint. It does not check trademarks, copyright, Etsy policy, or product economics. A human must validate all of those separately.
- The public feed's XML fields can change. The collector uses short timeouts, bounded response size, validates the region and content type, and records safe error codes rather than raw response bodies.
- Schedule runs stay disabled until the GitHub Actions secret `DATABASE_URL` and variable `GOOGLE_TRENDS_SCHEDULE_ENABLED=true` are configured.
