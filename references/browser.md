# Browser pages: search, fetch, live verification

## The ladder

1. **Built-in search** is the default. For news, sports, weather, finance,
   and datetime questions, use the dedicated vertical so real data comes
   back instead of index snippets.
2. **Page fetch** when a URL is known and its text can settle the question.
   URLs come from tool results or the user, verbatim — never guessed from a
   domain or title.
3. **Live browser** only when the task needs login, interaction (clicks,
   forms), or verification of current state that fetched text cannot give.
   A failed text fetch does not establish a login barrier or the absence of
   an option; it establishes that this route could not read it.

## Search results are an index

- Snippets can be old: expired prices, finished sales, stale schedules.
  Searching today does not make results current, and adding today's date to
  a query does not verify anything.
- When the answer depends on current price, stock, availability, opening
  hours, or booking state, check the actual provider page for the requested
  date, place, quantity, and variant. Distinguish a listed option from a
  selectable one, and a starting price from the total.
- Say when and for which selections a volatile fact was checked. An observed
  price or slot is not reserved.

## Parallel MCP as a second search route

- Hosted MCP server, keyless free tier (lower rate limits, `fast` mode):
  `https://mcp.parallel.ai/mcp?tools=web_search,web_fetch,web_decisions,image_search,find_verticals,search_vertical`
- `web_search` takes an `objective` (natural language) plus `search_queries`
  (concise keyword queries; `site:` with a bare domain works) and returns
  ranked results with dense excerpts — usually answer-ready. Verified
  2026-11-27: ~1.6s end to end.
- Escalate to it automatically only when built-in results are thin,
  one-sided, or a real decision (purchase, adoption) rides on the answer.
  When both ran, say so briefly and flag only where they differed.
  Excerpts run ~25k characters per call, so running both by default wastes
  tokens.
- `web_fetch` reads up to 20 URLs with an objective; `image_search` returns
  image URLs; `find_verticals`/`search_vertical` cover structured sources
  (PubMed, ClinicalTrials.gov, places, …). `web_decisions` is only for when
  the user asks for a probability, a pick among their options, or a score.
- Keyless limits are unpublished; excess calls are rate-limited and nothing
  is billed. On a rate limit or error, stop and report rather than retrying.
- Transport quirk (measured 2026-11-27): this server's chunked SSE broke
  Python's `http.client` through the VM proxy (`IncompleteRead`); sending
  requests with curl and parsing the SSE/JSON body locally worked reliably.
  If a hand-rolled MCP client fails on large responses, suspect transport
  before suspecting the server.
- Parallel does not verify live state any better than other indexes. Prices
  and stock still get checked on the provider page.

## Reading failures

- A blocked page, empty result, or failed fetch is a statement about the
  route, not about the world. Before reporting "closed", "sold out",
  "discontinued", or "does not exist", get a second route to agree.
- For service-outage/recovery claims, one fetch is never enough: require two
  live reads that agree (operational, consistent last-updated times) before
  announcing recovery; if they disagree, report it as unconfirmed.
- Keep request volume close to ordinary use of the account or service.
  Stated rate limits and blocks mean stop that scope, not switch tools to
  continue.
