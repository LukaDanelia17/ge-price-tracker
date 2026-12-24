# Discovery — where prices come from (2026-11-02)

All three stores run the **same e-commerce platform** (Next.js pages-router
front end, .NET/Kestrel backend, `/api/proxy/v1/Products/v3|v4` endpoints,
identical product JSON schema). One parser can map all three; only the
transport differs.

## Summary

| Store | Best source | Transport | Page size | old_price | Stock |
|---|---|---|---|---|---|
| zoommer.ge | JSON API `GET /api/proxy/v1/Products/v3?CategoryId={id}&Page={n}&Limit=28` | **httpx**, no cookies/auth | 28 | `previousPrice` | ⚠ no reliable field (see below) |
| alta.ge (via gamige.com) | `GET https://gamige.com/api/search?storeType=electronics&store=Alta&category={ka}&page={n}` — alta direct is Cloudflare-blocked, don't work around it | **httpx**, no cookies/auth | 20 | `oldPrices.Alta` | ⚠ not in list endpoint → NULL |
| ee.ge | Embedded JSON: `__NEXT_DATA__.props.pageProps.initialListingData` on `/{slug}-c{id}t?page={n}` | **httpx**, plain HTML | 16 | `previousPrice` | `storageQuantity` |
| pcshop.ge | Server HTML (WooCommerce) `/product-category/{path}/page/{n}/` — robots.txt forbids any `?` URL | **httpx**, plain HTML | 20 | `<del>` price | `instock`/`outofstock` class |
| ultra.ge | — Cloudflare managed challenge on every request; not built | — | — | — | — |

## Shared product schema (fields we need)

```
id, name, route, barCode, brandName, categoryId, categoryName,
price            -> price
previousPrice    -> old_price (null when no crossed-out price)
discountAmount, discountPercent, hasDiscount   -- informational, NOT reliable
storageQuantity  -> in_stock = storageQuantity > 0   (alta, ee)
disableBuyButton, onSaleSoon, isPreOrderProduct
```

Response envelope: `products[]`, `productsCount`, `hasNextPage` (alta/ee),
`categoryName`. Paginate until `page * size >= productsCount`.

## zoommer.ge

- robots.txt: allows category pages and `/api/proxy`; disallows `?orderby=`,
  `?viewmode=`, `?pagesize=` on HTML pages (we don't use those).
- Category page XHR → `Products/v3`. Works from curl with an honest UA, no
  cookies. Behind Cloudflare, but not challenged (from a Georgian IP — the
  response came through Cloudflare's Tbilisi edge).
- Phones (cat 855): 450 products, 17 pages; 134 with `previousPrice`.
- **Stock caveat:** `isInStock` is `false` for all 450 listing items, even ones
  the product page shows "in stock" at every branch. There's no
  `storageQuantity` in Zoommer's listing and no stock filter. **Decided
  (2026-11-02):** `in_stock = not disableBuyButton and not onSaleSoon and price > 0`
  ("buyable"). It's a proxy, not true stock — say so in the report.
  First live run: 1076 of 1086 items count as buyable, so for Zoommer this
  field is close to "listed" and carries little signal.
- `hasDiscount` is true for 198 items but only 134 have `previousPrice`.
  Trust `previousPrice` only.
- One item had `price <= 0` → the quality check will catch these.
- Category IDs:
  - smartphones **855**
  - laptops **531** (152)
  - TVs **505** (61)
  - headphones **533** (424, includes buds)
  - large appliances — **Zoommer doesn't sell them** (none of its 13 top-level menu sections covers them)

## alta.ge

- robots.txt: only account/cart/search/compare disallowed.
- **Every** request from curl/httpx (HTML and API, any UA) gets Cloudflare's
  "Just a moment..." managed challenge (403). A real browser passes.
- Category HTML embeds page 1 in `__NEXT_DATA__.props.pageProps.initialListingData`;
  "ნახე მეტი" (see more) calls `Products/v4?CategoryId=..&Limit=16&Page=n`.
  `v3` and `Limit=48` both 403 → stick exactly to what the site sends.
- Plan was: Playwright opens the site once (clears the challenge), then calls
  `Products/v4` via `page.evaluate(fetch)`. **Tested 2026-11-02 — doesn't work:**
  headless Chromium gets Cloudflare's "Attention Required" block page; headed
  Chromium loads the site and receives `cf_clearance`, but `Products/v4` still
  returns 403 (it returns 200 in a normal desktop browser). Cloudflare is
  blocking automated browsers on the API on purpose. Getting around that means
  hiding automation (stealth plugins etc.) — not doing that. Alta is not
  fetched directly; its prices come from gamige.com instead (see below).
- Phones (cat 16): 299 products → 19 pages. `storageQuantity` is a real count.
- Category IDs:
  - smartphones **16**
  - laptops **34** (+ gaming laptops 110)
  - TVs **88**
  - headphones: parent **299**, children 22 / 300 / 308 / 212
  - large appliances: parent **6**, refrigerator **135**; still need the washer/dishwasher/oven IDs
  (these alta category IDs are unused now — kept only as a record.)

## gamige.com (alta source, 2026-11-09)

Open third-party price-comparison aggregator ("გამიგე"), React SPA on a public
JSON API. We read alta.ge's prices from here instead of hitting alta directly.

- Open: plain curl + honest UA → HTTP 200, `robots.txt: Allow: /`, no Cloudflare
  challenge. No auth, no cookie needed for reads.
- `GET /api/search?storeType=electronics&store=Alta&category={ka}&page={n}`
  → `{results:[...], total, page, limit}`, 20 results/page.
- Each result: `{id, name, category, prices:{StoreLabel:number},
  oldPrices:{StoreLabel:number}, slug, ...}`. alta's label is `Alta`. The list
  has **no** per-store stock or URL — those are only in
  `GET /api/product/{id}` (`stores:[{store,price,inStock,url}]`).
- The alta.ge link is resolved from `/api/product/{id}` once per product (the
  run reuses links already in the DB, so only newly-seen products cost a detail
  call). in_stock stays NULL — we deliberately don't take detail's stock, since
  we only hit detail once and stock would go stale.
- gamige category names (its `category=` filter) → our categories:
  ტელეფონები→smartphones, ლეპტოპები→laptops, ტელევიზორები→tvs,
  ყურსასმენები→headphones, მსხვილი ტექნიკა→large_appliances.
- Alta product counts (2026-11-09): phones 115, laptops 144, TVs 168,
  headphones 112, large appliances 502.
- Stored as store `alta_gamige`, url = the resolved alta.ge product link
  (gamige.com/?p={id} as a fallback), store_product_id = gamige's id.
  Second-hand data: attribute gamige in reports.

- No price history (checked 2026-11-11): `/api/analysis/product/{barcode}` and
  `/api/analysis/by-name/{name}` are food/nutrition analysis, not prices; the
  product endpoint only has a one-word `priceTrend`. Nothing before our own
  collection start can come from gamige.

## kontakt.ge (discovered and built 2026-11-11)

- Magento 2 behind Cloudflare. Category HTML pages return 200 to our honest UA.
- `/graphql` returns Cloudflare "Attention Required" (403) → blocked for
  automation on purpose; don't use it, don't work around it.
- robots.txt: category pages allowed; `?p=N` pagination allowed; sort params
  (`?dir`, `?product_list_*`, `?mode`, `?limit=all`), `/catalog/`, search are
  disallowed → use default order. No Crawl-delay → 1 req/s.
- Source: server-rendered cards, 20 per page, next page via `pages-item-next`
  (page links only show a window of 5, so follow "next" until it's gone).
  Per card: `data-product-id`, `.prodItem__title`, link on `.prodItem__img`,
  `.prodItem__prices strong`: `<b>` = current price, `<i>` = crossed-out price
  (only when discounted). Prices like `1539,99 ₾` (comma decimal).
- Stock: listing has an active "მარაგში: დიახ" (in stock) filter by default,
  so only in-stock items are listed; out-of-stock ones just drop out. No
  buy-button or raw discount fields.
- Category leaves (all verified 200, in-stock filter on):
  - smartphones `mobilurebi-da-aksesuarebi/mobiluri-telefonebi`
  - laptops `kompiuteruli-teknika/leptopebi`
  - tvs `televizorebi/televizorebi`
  - headphones `mobilurebi-da-aksesuarebi/qursasmenebi/{tws-yursasmenebi,
    usadeno-qursasmenebi, kabeliani-qursasmenebi, gaming-qursasmenebi}`
    (skipping `yursasmenis-qeisebi`, cases)
  - large appliances `saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/
    {matsivrebi, saretskhi-mankanebi, sashrobi-mankanebi,
    churchlis-sareckhi-manqana, gazqura}` + `saqophatskhovrebo-teknika/
    chasashenebeli-teknika/{chasashenebeli-ghumeli, gazquris-zedapiri}`
## pcshop.ge (discovered 2026-12-08)

- WordPress + WooCommerce (Electro theme) behind Cloudflare. Category HTML
  returns 200 to our honest UA with no challenge (Tbilisi edge).
- robots.txt: `User-agent: *` / `Disallow: /*?` → **no URL with a query
  string**. Category pages and path pagination (`/page/N/`) are allowed;
  sorting, filters, `?add-to-cart=` and the WooCommerce Store API
  (`/wp-json/wc/store/...`, which pages and filters through query params)
  are not. No Crawl-delay → 1 req/s.
- No JSON API we may use and no JSON-LD on listings. Each card carries a
  `pmwDataLayer.products[id]` snippet, but it has the current price only (no
  crossed-out price) → **source = server-rendered cards**.
- Listing `/product-category/{path}/` and `/product-category/{path}/page/{n}/`,
  20 per page, "Showing 1–20 of N results"; next page via `a.next.page-numbers`
  (page links show a window, so follow "next" until it's gone).
- Per card `li.product.type-product`:
  - id: `post-{id}` class (= `data-product_id` on the cart button)
  - name `h2.woocommerce-loop-product__title`, link `a.woocommerce-LoopProduct-link`
  - price: `.price ins .amount` when on sale (crossed-out `.price del .amount`),
    else the single `.price .amount`. Format `₾2,199.00` (comma thousands, dot decimals).
  - stock: class `instock` / `outofstock` (WooCommerce's own stock status).
  - buy button: class `purchasable`; raw "on sale" flag: class `sale`.
  - photo: `img` src, protocol-relative 300×300 thumbnail
    (`//pcshop.ge/wp-content/uploads/...-300x300.jpg`).
- Mostly in-stock listings: all 122 cards sampled were `instock` + `purchasable`;
  the first full dry run found 458 `instock` and 2 out of stock of 460, so the
  class is read per card (in_stock true/false, NULL when neither class shows).
- First dry run (2026-12-08): 460 unique items, all buyable, 187 with old_price;
  every category matched its "of N results" count.
- Categories (counts 2026-12-08):
  - smartphones `smartphones-tablets/smartphones` (108, 6 pages)
  - laptops `notebooks` (106; parent, includes its 7 children)
  - TVs `tv-accessories/tv` (50)
  - headphones `accessories/headphones` (196); `bluetooth-mono-headsets` is empty
  - large appliances — **pcshop doesn't sell them** (PC/electronics store)
  - ≈ 25 requests per run.

## trendhome.ge (discovered and built 2026-12-24)

- robots.txt: `User-agent: * / Disallow:` (everything allowed). No Cloudflare.
- The site is a React single-page app (`/static/js/main.*.js`); the bundle's
  API client uses base `/api` on the same host. Storefront endpoints, all
  open JSON without auth:
  - `GET /api/products?offset=N&limit=16` → `{count, next, previous, results,
    price_max}`; 16 per page (limit honored), `next` is the following offset.
  - `GET /api/categories/` → 5 top categories (Decoration, Furniture, New Year,
    Tableware, plus "Christmas Decorations" seen on one product), with
    subcategories.
  - `GET /api/products/{id}` (detail; not used — the list has everything).
- Product fields: `id`, `name` (English, often generic: "CHRISTMAS TREES"),
  `name_i18n.ka` (Georgian, descriptive), `price`, `original_price` (equals
  `price` when there's no sale), `discount_percentage` (0/10/20/30 on
  2026-12-24), `stock` (int), `image`, `category`/`subcategory` (+ `_i18n`),
  `dimensions`, `variants` (none on 2026-12-24; the site reads price and stock
  per variant when present — revisit if they appear).
- Product page: `https://trendhome.ge/products/{id}`.
- Size on 2026-12-24: 159 products (10 requests), 88 on sale, 24 out of stock.
  Home goods, not electronics: all go to group `home`.

## ultra.ge (checked 2026-12-08) — blocked, not built

- **Every** request from our honest UA, `robots.txt` included, gets Cloudflare's
  "Just a moment..." managed challenge (403, `cType: 'managed'`), same as alta.ge.
  Getting past it means hiding automation → not doing that.
- No second-hand source either: gamige.com's search has no Ultra store
  (`store=Ultra` → 0 results; its phone listing shows Zoomer, Alta,
  Megatechnica, MetroMart, EE, Kontakt).

- Other candidates seen in gamige's data, reachable with our UA, not inspected:
  megatechnica.ge (Laravel, Cloudflare, appliances chain), alneo.ge
  (WordPress/WooCommerce — check its Store API first).

## ee.ge (Elite)

- robots.txt: `Crawl-delay: 5` for `*` (the file is malformed — several rules
  on one line — but the intent is clear). **Use 5 s between requests**, not 1 s.
- The API (`ee-api.ee.ge/v1/Products/v3`) returns 401 without the anonymous
  JWT the site sets in a cookie. Not needed: the SSR HTML has the same JSON.
- `?page=N` works in plain HTML (verified pages 1, 2, 21; no overlap).
  Phones: 327 products, 21 pages × 16. ~450 KB per page.
- Only leaf categories (`-c{id}t`) list products; section pages (`-c{id}s`) return 0–1.
- **Slugs change without notice** (`sareckhi-manqana-sashrobit-c78t` →
  `sareckhis-…` mid-day on 2026-11-02). The old slug 301-redirects to the new
  one but **drops `?page=N`**, so every page silently becomes page 1. The
  fetcher re-requests the redirect target with the page number and logs the
  move; a page that only repeats earlier products fails the category.
- `hasDiscount` can be `false` while `previousPrice` is set (e.g. 4929.99 vs
  5309.99). Trust `previousPrice` only. Prices can have cents (`.99`).
- Category slugs (leaf):
  - smartphones `mobiluri-telefoni-c377t`
  - laptops `noutbuqebi-c58t` (151)
  - TVs `televizori-c73t` (253)
  - headphones `headphones-c134t`, `buds-c127t`, `earphones-c131t`, `yursasmenebi-c15t`
  - large appliances `macivari-c300t`, `sareckhi-manqana-c77t`, … (rest from `sitemap/category/domestic-appliances-c16.xml`)

## Whole catalog (2026-12-21)

The user asked for every product of every store, not just the Phase 1 five
categories. Sizes measured that day: Zoommer 6,202, ee ~13,700 (product
sitemaps), kontakt ~8,700 (sitemap; the in-stock listing is smaller), pcshop
4,222, alta via gamige 3,933 — ~36k products against ~6.7k before.

How each store's catalog is found (gept/catalog.py), all within robots.txt:
- **Zoommer**: `Products/v3` without `CategoryId` pages through everything
  (222 pages of 28). Each product has Georgian `categoryName` (often a brand)
  and `parentCategoryName`.
- **alta via gamige**: `/api/search?storeType=electronics&store=Alta` without
  `category` (197 pages of 20); each result has its gamige `category`. The first
  run looks up the alta link + photo of every new product (~2,500 × 1 s, once).
- **ee**: `sitemap.xml` → `/sitemap/category/*.xml` list the leaf categories
  (`-c{id}t`), each under a Georgian and an English slug (~280 ids). One fetch
  per id; ee's Crawl-delay 5 makes this the long pole (~1.5 h per run). Some
  sitemap entries reuse a section id (`…-c16t`); fetching them is harmless
  (products dedupe by id). A product's group comes from its own `categoryId`.
- **kontakt**: `media/sitemap/sitemap_ge.xml` → 3 sub-sitemaps mixing product
  URLs (one path segment) and category paths. Top sections and most second
  level pages are landing pages with no cards; the walk descends until a page
  lists products and takes that page whole (its brand/size children repeat it).
  `/catalog/…` entries are skipped (robots.txt).
- **pcshop**: `sitemap-taxonomy-product_cat.xml`; every English path has a
  Georgian twin with the same products, so English leaves only (~145).

Groups: `catalog.GROUPS` (20, Georgian names for the dashboard); rules are
keyword regexes over the store's own names (English, Georgian, and the Latin
transliterations in ee/kontakt URLs), most specific name first. Checked
offline against every category name above before the first run.

## Implications for the build

1. One `parse_products(json) -> list[Item]` shared by all stores; three thin fetchers.
2. Dedupe by `(store, id)` within a run — parent categories overlap children.
3. Scheduling: Zoommer + ee are httpx-only → fine for GitHub Actions *if* their
   Cloudflare doesn't challenge datacenter IPs (untested). Alta needs Playwright
   and is the most likely to fail from GH runners → plan on the local runner for alta.
4. Fixtures saved: `tests/fixtures/zoommer/`, `tests/fixtures/ee/`. Alta fixture
   still to capture (needs Playwright).

## Decisions

- 2026-11-09: GitHub Actions. The workflow reaches Supabase, but every
  request to zoommer.ge and ee.ge from a GitHub-hosted runner returns 403
  (Cloudflare, datacenter IPs). Not working around it: the crawl runs from
  launchd on the Mac instead (see CLAUDE.md → Scheduling).

- 2026-11-02: Zoommer stock → "buyable" proxy (see zoommer.ge section).
  **Superseded the same day:** Zoommer `in_stock` is NULL (unknown); `buyable`
  is its own column for every store and part of change detection. Raw
  discount flags are stored in price_changes.
- 2026-11-02: ee headphones. `yursasmenebi-c15t` is the Headphones *section*
  (0 products of its own, confirmed via ee's API: CategoryId 15 → 0). ee's
  mega-menu lists its product leaves as c127t buds (176), c134t headphones
  (184), c131t earphones (98) — all configured — plus c126t accessories.
- 2026-11-02: Zoommer pagination. The API has no sort by id (params:
  NameAsc, PriceAsc, NotInStock, …). Default, NameAsc and PriceAsc full passes
  all returned 448/448 unique ids; the earlier 449/450 didn't reproduce
  (likely a catalogue change mid-run). Using NameAsc=true; a run logs a
  warning when unique ids ≠ productsCount.
- 2026-11-02: Large appliances → Alta + ee only. Zoommer doesn't sell them;
  no veli.store.
- 2026-11-02: Alta dropped for Phase 1 (API blocked for automation, see above).
- 2026-11-09: Alta back in, but **only via gamige.com** (store `alta_gamige`),
  the open aggregator — we never work around alta's Cloudflare. Second-hand
  data, so it's marked as its own store and gamige is credited as the source.
  The direct Playwright Alta fetcher was removed (it was the Cloudflare
  workaround we'd declined); alta's own category IDs above are now just a record.
  Large appliances = ee + alta_gamige.

## Building-materials stores (2026-12-24)

- **domino.com.ge** — CS-Cart, server-rendered. robots.txt allows `*` (blocks
  AI-training bots by name). The homepage menu has 16 top categories
  (`/products/<slug>/`), each listing its subcategories' products, 48 a page,
  paginated by path `/page-N/`. Card data in a hidden `data-cpga-*` span.
  First crawl: 37,423 products, practically all in stock (the listing seems to
  show in-stock items). Group = the top category (diy / home / climate /
  hobby); only `home-appliances` goes through the generic rules.
- **citadeli.com** — Laravel, server-rendered `/ka/products?page=N`, 20 a page,
  ~174 pages, 2,189 unique products. Card breadcrumb (`ul.cat`) gives the
  Georgian categories; heating/cooling → climate, garden → home, rest → diy.
- **gorgia.ge** — CS-Cart behind Cloudflare: empty 200 bodies for every
  request but robots.txt (sitemap included) → not collected.

## Moto gear stores (2026-12-24)

- **dreamride.ge**, **husky.ge** — WordPress/WooCommerce. Public Store API
  `/wp-json/wc/store/v1/products?per_page=100&page=N` (X-WP-Total /
  X-WP-TotalPages headers): 469 and 753 products. Prices in minor units.
- **scootscoot.ge** — WooCommerce for bikes only (71 via the Store API);
  equipment & accessories (651, 304 of them helmets) are a custom post type
  loaded by `/ekipireba-aqsesuarebi/` from `/wp-json/ss/v1/items` in one list
  (fields t=title, u=url, p=price, s=sale, o=old, c/m=categories, img).
- **rbola.ge** — Storera platform, server-rendered. robots.txt `User-agent: *` /
  `Disallow: /` (Google, Bing, Facebook, Storera's own bot allowed by name);
  collected by the user's decision. 25 menu categories (/categories), all
  products at /products?page=N (~21 pages × 24). First crawl: 486 products,
  178 helmets, 347 with a struck price.
- **pitstopmoto.ge** — custom PHP; listings at `/ka/store/<cat>_<id>/…`, 20
  cards a page, `?p=N` (p=0/1/none = first page; past the end = no cards).
  robots.txt `Disallow: /*?p=`; collected by the user's decision. Menu at
  /ka/store/equipment lists every category; equipment ~28 pages, helmets ~18,
  parts & accessories ~147, motorcycles under motorcycle_26/style_130 and
  bicycle_195 (the motorcycle_26 page itself shows no cards).
