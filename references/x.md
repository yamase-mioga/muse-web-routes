# X: reading public posts without a session

All routes here need no account, no cookie, no API key. Public posts only:
protected accounts, deleted posts, and age-gated posts are unreachable, and
that is a property of the route, not a bug to work around.

## Route table

| Job | Route | Notes |
|---|---|---|
| One post, quick check (text, counts, media URLs, poll/card, article body) | FxTwitter `GET https://api.fxtwitter.com/2/status/<id>` | JSON. Article bodies come back as markdown-lite (headings, lists, quotes, code fences, images, links survive). Quote is one level |
| An account's recent posts | FxTwitter `GET https://api.fxtwitter.com/2/profile/<handle>/statuses` (cursor pagination, ~20/page), fallback RSS `https://fxtwitter.com/<handle>/feed.xml` (~90 items, lossy: title/desc/link) | Pass the handle in its registered case; exact case is the reliable form. In the RSS feed, reposts/quotes of others are mixed in unless filtered by link handle |
| Whole author thread, recursive quote chains, other people's replies separated | Syndication endpoint + public status page HTML (the x_thread approach) | See below. Replies are a floor (public page only), not a total |
| Long-form notes / X Articles, full text | Same syndication route in thread mode | Single-post mode may truncate long-form text; say so when using it |
| Photos in a post | Same route's media download, or the `pbs.twimg.com` URLs from FxTwitter JSON | yt-dlp cannot fetch photos (`No video could be found` is the signal to switch, not an error to retry) |
| Sensitive-flagged posts (`possibly_sensitive`) | FxTwitter detail first | Syndication refuses these. FxTwitter returns the flag plus media URLs, and `pbs.twimg.com` serves the full original (`name=orig`) with no blur (verified 2026-11-27) |
| Video / GIF | yt-dlp on the public post URL | GIFs are mp4 on X. Verify every download with `ffprobe -show_entries format=duration,size`; a zero-byte or probe-silent file is a failure, not a result |
| Keyword search, public list timelines | **No session-free route** | FxTwitter's search route has been unavailable since 2026-11-20. Search indexes (web search, realtime-search sites) have different scope and delay; presenting them as X search is a category error. Say it cannot be done without a session or the official API |
| Likes, bookmarks, notifications, timeline | **No session-free route** | These are properties of a logged-in account |

## The syndication route (threads)

Origin: nyanshiba's x-thread / muse-tan (MIT). The idea, for reimplementation:

- Two unauthenticated HTTPS sources: the syndication tweet-result endpoint
  (`cdn.syndication.twimg.com`) and the public status page HTML on x.com.
- Walk up first, following reply parents in the syndication payload to the
  root, so starting from any post returns the whole author thread. Then walk
  down: candidate IDs from the newest post's page, each verified through
  syndication, so only the author's self-reply chain joins the body and other
  people's replies stay in a separate section.
- Note tweets get full text from the page HTML; article bodies are rebuilt
  from the page's embedded content blocks in order.
- Keep the sections apart when summarizing: the numbered body is the author's
  own thread, quoted posts are other people's words, replies are reactions —
  not part of the author's claim.
- Degraded builds must declare their gaps (e.g. page fetch failed, so the
  down-chain or long-form completion may be missing). Relay that limitation
  instead of presenting the digest as complete.
- The syndication endpoint is unofficial and undocumented; X can change or
  retire it without notice. Treat sudden failure as an upstream change before
  suspecting local setup. Keep volume modest: one thread build is the unit of
  work; do not bulk-crawl or poll with it.

## FxTwitter notes

- Built to fix X link previews in Discord/Telegram; the public API also
  serves post JSON, profiles, and RSS. No account or key.
- Official domains: fxtwitter.com, twittpr.com, fixupx.com, xfixup.com.
  A lookalike domain with one letter missing was reported as a scam redirect;
  check spelling before opening a link.
- A Cloudflare "Just a moment" response means the route is challenged from
  this environment, not that the content is missing. Wait, or switch route
  (feed instead of statuses). Do not retry in a loop; never retry a 429.
- Transient 404/5xx on statuses/feed flap and recover within seconds
  (measured 2026-11-30); a small number of spaced retries is reasonable,
  then fall back.
- User-Agent: browser-like UAs trigger challenges (measured 2026-12-24).
  Send no UA or a plain custom UA.
- The service gathers data through real X accounts — the pattern that drew a
  cease-and-desist to Nitter. Treat availability as best-effort and keep a
  fallback.

## yt-dlp notes

- Inspect first when quality/size matters (`yt-dlp -F <url>`). X serves
  progressive `http-*` mp4 (single file; 1080p can be very large) and
  `hls-*` video-only + separate audio (smaller, needs ffmpeg merge).
- Age-gated or restricted posts may need cookies; report that instead of
  working around it.
- The Twitter extractor breaks occasionally when X changes its API. One
  retry after checking the URL, then report.
