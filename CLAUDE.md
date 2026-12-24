# GE Price Tracker — price history for Georgian electronics stores

## Goal
Validate demand for a Keepa-like price history tool for Georgian electronics
retailers. NOT building a product yet. Phase 1 = collect data before
Black Friday (27 Nov 2026), publish a "fake discount" report, measure reaction.

## Scope (do not expand without asking)
- Stores: zoommer.ge, ee.ge, kontakt.ge (added 2026-11-11), pcshop.ge (added
  2026-12-08), trendhome.ge (added 2026-12-24; home decor, not electronics),
  domino.com.ge and citadeli.com (added 2026-12-24; building materials, tools,
  garden, some appliances), dreamride.ge, husky.ge and scootscoot.ge (added
  2026-12-24; moto gear, helmets in their own group), rbola.ge and pitstopmoto.ge
  (see below) fetched directly.
  alta.ge is NOT fetched directly:
  Cloudflare blocks automated access and we don't work around it. Its prices
  come second-hand from gamige.com's open comparison API (store id
  `alta_gamige`, 2026-11-09), never presented as a direct alta observation.
- Categories: each store's whole catalog (since 2026-12-21, user's call).
  The Phase 1 five (smartphones, laptops, TVs, headphones, large appliances)
  stay configured in config.CATEGORIES and are crawled first, so their products
  keep those categories; everything else is found at run time (gept/catalog.py:
  sitemaps for ee/kontakt/pcshop, the unfiltered listing for Zoommer and
  gamige) and sorted into ~20 shared groups by keyword rules (catalog.GROUPS).
  Coffee machines (2026-12-24, user's request) are their own group, picked by
  product name (catalog.refine): "coffee machine" words, or a coffee brand +
  model line (DeLonghi Magnifica, Nespresso Vertuo…); accessories, beans,
  grinders, kettles and stovetop pots stay out.
- ultra.ge (checked 2026-12-08): Cloudflare managed challenge (403) on every
  request, robots.txt included, and gamige has no Ultra → not collected.
- gorgia.ge (checked 2026-12-24): behind Cloudflare it answers every request
  but robots.txt (sitemap, home, categories) with an empty 200 page for our
  honest User-Agent → treated as blocked, not collected; no workaround.
- rbola.ge (2026-12-24): robots.txt `User-agent: *` + `Disallow: /` (only named
  search/social bots allowed). The user decided to collect it anyway — the one
  store where robots.txt is not followed; still honest User-Agent, 1 req/s,
  listing pages only. Storera server-rendered HTML: menu categories from
  /categories then /products, ?page=N; key = /products/<id or slug>; struck
  line-through span = old_price; no stock on cards → in_stock NULL. Visor/
  balaclava/intercom categories are crawled before helmet ones (first listing wins).
- pitstopmoto.ge (2026-12-24): robots.txt `Disallow: /*?p=` blocks paging; the
  user decided to collect it anyway (like rbola: honest User-Agent, 1 req/s,
  listing pages only). Custom PHP, `/ka/store/<cat>_<id>?p=N` from 1 until an
  empty page. Card price block: sale → NPR price + PRA struck (VIS); no sale →
  only PRP visible; a 0.00 sale price (site glitch) → regular price. No stock
  → NULL. Order: helmet add-ons, helmets, bikes, other top categories.
  Status 2026-12-24: first crawl got 3,160 products, then 429 at ~200
  requests and 403 for every page → removed from DEFAULT_STORES (not
  scheduled); retry by hand later at 2 s/req. Don't work around the block.
- Out of scope: cross-store product matching, browser extension, user accounts, UI

## Data collection rules
- Discovery first: for each store, inspect network traffic and report where
  prices come from (JSON API > embedded JSON/JSON-LD > HTML) BEFORE writing a scraper.
- Prefer httpx; Playwright only if blocked or JS-only rendering.
- Scrape category listing pages, not individual product pages.
- Max ~1 req/sec per store, honest User-Agent, respect robots.txt (exceptions,
  by the user's decision: rbola.ge, pitstopmoto.ge paging).
- Capture both current price and crossed-out old_price, plus stock status.
- old_price = `previousPrice` only; `hasDiscount`/`discountAmount` are unreliable.
- in_stock: `storageQuantity > 0` (ee); NULL for Zoommer (no stock field) and
  for alta_gamige (gamige's list endpoint doesn't report stock).
- kontakt: server-rendered category HTML (its GraphQL API is Cloudflare-blocked
  for automation; don't use it). The listing is filtered to in-stock items, so
  in_stock = true while that filter tag shows (else NULL); buyable = price > 0.
- pcshop: WooCommerce server-rendered category HTML. robots.txt has
  `Disallow: /*?`, so never a URL with a query string: paginate via the path
  `/product-category/{path}/page/N/` (no sort, no filters, no Store API).
  Card classes: in_stock = `instock` → true, `outofstock`/`onbackorder` →
  false; buyable = `purchasable` and price > 0; old_price = the `<del>` price
  (only when an `<ins>` sale price shows); raw `sale` class → has_discount.
- alta_gamige: read price + old_price per product from gamige's /api/search
  (store=Alta). The list has no stock or link, so in_stock stays NULL and
  buyable just mirrors price > 0. The real alta.ge link is resolved once per
  product from /api/product/{id} (reused from the DB after that, so steady-state
  runs stay light). Attribute gamige as the source in any report.
- trendhome: its storefront JSON API `/api/products?offset=N&limit=16` (robots.txt
  allows all). old_price = `original_price` only when above `price` (equal = no
  sale); in_stock = `stock > 0`; buyable = price > 0 and in stock (inferred: the
  site shows "out of stock" at 0, there's no buy-button flag). Name = Georgian
  `name_i18n.ka` plus `dimensions` (same-named trees differ only in size). No
  configured categories: the whole store is one listing, all in group `home`;
  an empty listing fails the run.
- domino: CS-Cart server-rendered category HTML. Top categories from the homepage
  menu (each lists its subcategories' products), paginated by path `/page-N/`.
  Card: hidden `data-cpga-*` span (id, name, link, Georgian category, price);
  old_price = struck `ty-list-price` when above the price; in_stock =
  `ty-qty-in-stock` → true, `ty-qty-out-of-stock` → false; buyable = cart button
  and price > 0. robots.txt allows all (blocks AI-training bots by name; we're not one).
- citadeli: Laravel server-rendered `/ka/products?page=N` (20 a page, whole store).
  `span.price` / `span.old_price` (either order); `out_of_stock` → in_stock false;
  "order only" cards have no price → price NULL, not buyable.
- dreamride, husky, scootscoot: WooCommerce Store API
  `/wp-json/wc/store/v1/products?per_page=100&page=N` (robots.txt blocks only
  add-to-cart/admin). Prices in minor units; old_price = `regular_price` when
  above `price`; in_stock = `is_in_stock`; buyable = `is_purchasable` and in
  stock and price > 0. scootscoot's equipment (helmets etc.) is its own post
  type: one JSON list `/wp-json/ss/v1/items` (t, u, p, s, o): sale `s` < `p`
  → price s, old p; else old = `o` when above `p`; no stock field → NULL.
  Group from the store's categories: helmets (not visors/intercoms/
  balaclavas/goggles → moto_gear), bikes → hobby, rest → moto_gear.
- buyable (all stores): `not disableBuyButton and not onSaleSoon and price > 0`.
- Keep raw hasDiscount / discountAmount / discountPercent in price_changes.
- products.image_url: the listing's photo (zoommer/ee `imageUrl`, kontakt/pcshop card
  `img`; alta_gamige: gamige's detail `image`, fetched with the alta link, once
  per product — hosted by gamige or another store). Dashboard only; never a
  reason for a price_changes row, and a missing photo never erases a stored one.
- A configured category that returns 0 items fails the run; fix the config,
  don't delete the entry. Categories found at run time may be empty (0 is
  fine, a sitemap category answering 404 is skipped), but one that errors, or
  failing to read the sitemaps at all, still fails the run. Drop alerts for
  the whole catalog are per store and group (`store/group/<group>`).
- ee.ge robots.txt sets Crawl-delay 5 → 5 s between ee requests.
- See DISCOVERY.md for per-store endpoints and category IDs.

## Storage
Postgres (Supabase). Tables: products, price_changes.
Insert into price_changes ONLY when price, old_price, in_stock or buyable changed.

## Scheduling
Twice daily (08:00 / 20:00 Tbilisi). If GitHub Actions is geo-blocked or hits
Cloudflare, fall back to a local runner.
Status (2026-11-09): GitHub-hosted runners get 403 from both stores, so the
crawl runs from launchd on the Mac (`scripts/install_schedule.sh`, logs in
`logs/`). The repo lives in `~/ge-price-tracker`: launchd jobs can't read
`~/Documents` (macOS privacy protection).
The Mac is a laptop that sleeps (2026-11-11: a run crawled only during
few-second "dark wakes" for 13 h and lost two ee categories). So: the agent
also checks hourly/at login (`crawl.sh --if-due`); a run with a failed category
doesn't count and is retried no more than every 2 h; crawl.sh skips when
there's no network and runs under `caffeinate`. Runs still need the Mac awake
(lid open or on power) — no setting can make a sleeping laptop crawl.

## Judging a discount (dashboard.py, and the report)
Same yardstick as the EU Omnibus rule: compare the sale price with the lowest
price the product sold at in the 30 days before the sale started — not with
the store's crossed-out price.
- fake: sale price isn't below that ("500, was 700" after a day at 500; raise
  then "discount" back; a paused-and-restarted sale), or the crossed-out price
  was raised mid-sale while the price stayed.
- exaggerated: cheaper, but 10+ percentage points less than claimed.
- real / unconfirmed (on sale since we first saw it) / none.
- "perpetual" (dashboard flag on unconfirmed): on sale 14+ days with the same
  price and crossed-out price at every check — say "at least N days", since we
  can't see before our first check.

## Quality checks (each run)
- Item count per store/category vs previous run (alert on 0 or >50% drop)
- Price <= 0, null, or >90% change overnight → flag
- Alerts to Telegram

## Testing
pytest with saved HTML/JSON fixtures per store, so parser changes are tested
offline. Commit fixtures.

## Export for analysis
`export.py` → CSV (products + price_changes) for analysis outside the repo.

## Stack
Python 3.12, httpx, selectolax, psycopg, pytest.
