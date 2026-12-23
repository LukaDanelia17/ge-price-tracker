"""Fetch category listing pages. Each fetcher yields the raw listing envelope
({products, productsCount, ...}) page by page; parsing lives in parse.py.
"""

import logging
import time
from collections.abc import Callable, Iterator

import httpx

from .config import DELAY, MAX_PAGES, USER_AGENT
from .parse import kontakt_listing, listing_from_html, pcshop_listing

log = logging.getLogger(__name__)


class Throttle:
    """Keep at least `delay` seconds between consecutive requests."""

    def __init__(self, delay: float):
        self.delay = delay
        self._last = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last = time.monotonic()


# Seconds to wait before each retry of a failed request (connection errors,
# timeouts, 5xx). 4xx is not retried. A Mac waking from sleep can take a couple
# of minutes to get its network back, hence the longer tail.
RETRY_WAITS = (10, 30, 60, 120)

# A whole response must arrive within this many seconds. httpx's timeouts are
# per read, so a server that trickles bytes never trips them; on 2026-11-02
# ee held single requests open for 15-80 minutes.
REQUEST_DEADLINE = 90


def get_bounded(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    """GET that raises httpx.ReadTimeout once REQUEST_DEADLINE has passed."""
    started = time.monotonic()
    with client.stream("GET", url, **kwargs) as r:
        body = bytearray()
        for chunk in r.iter_bytes():
            body += chunk
            if time.monotonic() - started > REQUEST_DEADLINE:
                raise httpx.ReadTimeout(f"response took over {REQUEST_DEADLINE}s", request=r.request)
        # iter_bytes() already undid any content-encoding.
        headers = [(k, v) for k, v in r.headers.items() if k not in ("content-encoding", "content-length")]
        return httpx.Response(r.status_code, headers=headers, content=bytes(body), request=r.request, history=r.history)


def get_with_retry(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    for wait in (*RETRY_WAITS, None):
        try:
            r = get_bounded(client, url, **kwargs)
            if r.status_code < 500 or wait is None:
                r.raise_for_status()
                return r
            log.warning("%s: HTTP %d, retrying in %ds", url, r.status_code, wait)
        except httpx.TransportError as e:
            if wait is None:
                raise
            log.warning("%s: %s, retrying in %ds", url, e, wait)
        time.sleep(wait)
    raise AssertionError("unreachable")


def paginate(fetch_page: Callable[[int], dict], page_size: int) -> Iterator[dict]:
    for page in range(1, MAX_PAGES + 1):
        data = fetch_page(page)
        yield data
        total = data.get("productsCount") or 0
        if not data.get("products") or page * page_size >= total:
            return
    log.warning("stopped at MAX_PAGES=%d", MAX_PAGES)


def http_client() -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ka"},
        timeout=30,
        follow_redirects=True,
    )


def zoommer(client: httpx.Client, throttle: Throttle, category_id: int | None) -> Iterator[dict]:
    """One Zoommer category, or with category_id=None the whole catalog."""
    def fetch_page(page: int) -> dict:
        throttle.wait()
        # The API has no sort by id; NameAsc (the site's own "by name" sort) is
        # steadier across a run than the default merchandising order.
        params = {"Page": page, "Limit": 28, "NameAsc": "true"}
        if category_id is not None:
            params["CategoryId"] = category_id
        r = get_with_retry(client, "https://zoommer.ge/api/proxy/v1/Products/v3", params=params)
        return r.json()

    return paginate(fetch_page, 28)


def ee(client: httpx.Client, throttle: Throttle, slug: str) -> Iterator[dict]:
    # The JSON API needs a session token; the server-rendered HTML carries the same data.
    def fetch_page(page: int) -> dict:
        throttle.wait()
        try:
            r = get_with_retry(client, f"https://ee.ge/{slug}", params={"page": page})
        except httpx.HTTPStatusError as e:
            # During Black Friday 2026 ee's listings shrank while we paged through
            # them (5 s per page), and a page past the new end answers 404. One
            # retry, then treat it as the end of the listing. Page 1 missing is
            # still an error: the category itself is gone.
            if e.response.status_code != 404 or page == 1:
                raise
            time.sleep(RETRY_WAITS[0])
            throttle.wait()
            try:
                r = get_with_retry(client, f"https://ee.ge/{slug}", params={"page": page})
            except httpx.HTTPStatusError as again:
                if again.response.status_code != 404:
                    raise
                log.warning("ee: %s page %d is gone (404); the listing shrank mid-crawl, stopping there", slug, page)
                return {"products": [], "productsCount": None}
        if r.history and r.url.params.get("page") != str(page):
            # ee renames slugs, and the redirect to the new one drops ?page=,
            # which would serve page 1 again. Request the new URL with the page.
            if page == 1:
                log.warning("ee: %s now redirects to %s; update config", slug, r.url.path)
            throttle.wait()
            r = get_with_retry(client, f"https://ee.ge{r.url.path}", params={"page": page})
        return listing_from_html(r.text)

    return paginate(fetch_page, 16)


# gamige.com returns 20 results per search page.
GAMIGE_PAGE_SIZE = 20


def _alta_detail(client: httpx.Client, throttle: Throttle, product_id: str) -> tuple[str | None, str | None]:
    """(alta.ge's own product link, product photo) from gamige's per-product
    detail endpoint.

    The search list has neither; only /api/product/{id} carries stores[].url
    and gamige's "image" (hosted by gamige or by another store). One extra
    call, so we only make it for products we're still missing one of (see
    gamige_alta's `known`).
    """
    throttle.wait()
    try:
        d = get_with_retry(client, f"https://gamige.com/api/product/{product_id}").json()
    except (httpx.HTTPError, ValueError):
        log.warning("gamige: detail fetch failed for %s", product_id)
        return None, None
    link = next((s.get("url") for s in d.get("stores") or [] if (s.get("store") or "").lower() == "alta"), None)
    return link, d.get("image") or None


def gamige_alta(
    client: httpx.Client, throttle: Throttle, category: str | None,
    known: dict[str, tuple[str | None, str | None]] | None = None,
) -> Iterator[dict]:
    """alta.ge prices via gamige.com's open comparison API (no auth, no challenge).

    alta.ge blocks automated access behind Cloudflare, so we don't fetch it
    directly; gamige is an open third-party aggregator that publishes alta's
    prices. `category` is gamige's own Georgian category name (None: all of
    alta's products, each with its own "category"). Each result is
    enriched with "altaUrl" (alta's own link) and "image": reused from `known`
    ({id: (link, photo)} from the DB) when we have both, otherwise fetched once
    from the detail endpoint. Yields the same {products, productsCount}
    envelope the other fetchers do.
    """
    known = known or {}

    def fetch_page(page: int) -> dict:
        throttle.wait()
        params = {"storeType": "electronics", "store": "Alta", "page": page}
        if category is not None:
            params["category"] = category
        r = get_with_retry(client, "https://gamige.com/api/search", params=params)
        data = r.json()
        results = data.get("results") or []
        for item in results:
            pid = str(item["id"])
            link, image = known.get(pid, (None, None))
            if not (link and image):
                found_link, found_image = _alta_detail(client, throttle, pid)
                link, image = link or found_link, image or found_image
            item["altaUrl"], item["image"] = link, image
        return {"products": results, "productsCount": data.get("total") or 0}

    return paginate(fetch_page, GAMIGE_PAGE_SIZE)


def kontakt(client: httpx.Client, throttle: Throttle, path: str) -> Iterator[dict]:
    """kontakt.ge category pages, page by page via ?p=N until there's no "next".

    Server-rendered HTML; kontakt's GraphQL API is Cloudflare-blocked for
    automation, so we don't use it. Default sort only: robots.txt disallows the
    sort parameters. The page count isn't shown, so productsCount is None.
    """
    url = f"https://kontakt.ge/{path}"
    for page in range(1, MAX_PAGES + 1):
        throttle.wait()
        r = get_with_retry(client, url, params={"p": page} if page > 1 else None)
        listing = kontakt_listing(r.text)
        yield {"products": listing["products"], "productsCount": None}
        if not listing["next_url"] or not listing["products"]:
            return
    log.warning("stopped at MAX_PAGES=%d", MAX_PAGES)


def pcshop(client: httpx.Client, throttle: Throttle, path: str) -> Iterator[dict]:
    """pcshop.ge (WooCommerce) category pages, page by page via the path
    /page/N/ until there's no "next".

    robots.txt disallows every URL with a query string (`Disallow: /*?`), so
    pages go through the path, never ?paged=, and the default sort is kept.
    """
    base = f"https://pcshop.ge/product-category/{path.strip('/')}/"
    for page in range(1, MAX_PAGES + 1):
        throttle.wait()
        try:
            r = get_with_retry(client, base if page == 1 else f"{base}page/{page}/")
        except httpx.HTTPStatusError as e:
            # WooCommerce answers 404 past the last page; if the listing shrank
            # while we paged through it, treat that as its end (page 1 missing
            # still fails: the category itself is gone).
            if e.response.status_code != 404 or page == 1:
                raise
            log.warning("pcshop: %s page %d is gone (404); the listing shrank mid-crawl, stopping there", path, page)
            return
        listing = pcshop_listing(r.text)
        yield {"products": listing["products"], "productsCount": listing["total"]}
        if not listing["next_url"] or not listing["products"]:
            return
    log.warning("stopped at MAX_PAGES=%d", MAX_PAGES)


def new_throttle(store: str) -> Throttle:
    return Throttle(DELAY[store])
