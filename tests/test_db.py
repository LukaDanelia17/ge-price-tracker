from decimal import Decimal

import pytest

from gept import run
from gept.db import changed_items
from gept.fetch import paginate
from gept.parse import Item


def item(pid="1", price="100.00", old=None, stock=True, buyable=True, has_discount=False):
    return Item(
        store="ee",
        store_product_id=pid,
        name="x",
        url="https://ee.ge/x",
        category="tvs",
        price=Decimal(price),
        old_price=Decimal(old) if old else None,
        in_stock=stock,
        buyable=buyable,
        has_discount=has_discount,
        discount_amount=None,
        discount_percent=None,
    )


LATEST = {"1": (Decimal("100.00"), None, True, True)}


def test_new_product_is_a_change():
    assert changed_items({}, [item()]) == [item()]


def test_unchanged_product_is_skipped():
    # numeric(12,2) comes back from Postgres as Decimal('100.00')
    assert changed_items(LATEST, [item()]) == []


def test_each_tracked_field_counts():
    assert changed_items(LATEST, [item(price="90.00")])
    assert changed_items(LATEST, [item(old="120.00")])
    assert changed_items(LATEST, [item(stock=False)])
    assert changed_items(LATEST, [item(buyable=False)])


def test_unknown_stock_compares_as_unknown():
    latest = {"1": (Decimal("100.00"), None, None, True)}
    assert changed_items(latest, [item(stock=None)]) == []
    assert changed_items(latest, [item(stock=True)])


def test_discount_flags_alone_dont_count():
    assert changed_items(LATEST, [item(has_discount=True)]) == []


def test_paginate_stops_at_products_count():
    calls = []

    def fetch_page(n):
        calls.append(n)
        return {"productsCount": 33, "products": [{}] * (16 if n < 3 else 1)}

    assert len(list(paginate(fetch_page, 16))) == 3
    assert calls == [1, 2, 3]


def test_paginate_stops_on_empty_page():
    pages = list(paginate(lambda n: {"productsCount": 999, "products": [] if n == 2 else [{}]}, 16))
    assert len(pages) == 2


def product(pid):
    return {"id": pid, "name": f"p{pid}", "route": f"x-p{pid}", "price": 10, "storageQuantity": 1}


@pytest.fixture
def fake_ee(monkeypatch):
    """Point collect() at canned listings instead of the network."""
    listings: dict[str, list[dict]] = {}

    def install(**by_slug):
        listings.update(by_slug)
        monkeypatch.setattr(run, "CATEGORIES", {"ee": {"tvs": list(listings)}})
        monkeypatch.setattr(run, "WHOLE_CATALOG", set())  # configured categories only
        monkeypatch.setattr(run.fetch, "ee", lambda client, throttle, slug: iter(listings[slug]))

    return install


def test_zero_item_category_fails_the_run(fake_ee):
    fake_ee(good=[{"productsCount": 1, "products": [product(1)]}], empty=[{"productsCount": 0, "products": []}])
    items, failures = run.collect("ee")
    assert list(items) == ["1"]
    assert failures == ["ee/tvs/empty"]


def test_repeated_page_fails_the_category(fake_ee):
    page = {"productsCount": 3, "products": [product(1), product(2)]}
    fake_ee(stuck=[page, page])
    _, failures = run.collect("ee")
    assert failures == ["ee/tvs/stuck"]


def test_ee_follows_renamed_slug_keeping_the_page():
    import httpx

    from gept.fetch import Throttle, ee

    def listing(ids):
        products = ",".join(
            f'{{"id": {i}, "name": "p{i}", "route": "x-p{i}", "price": 1, "storageQuantity": 1}}' for i in ids
        )
        return (
            '<script id="__NEXT_DATA__">{"props": {"pageProps": {"initialListingData": '
            f'{{"productsCount": 17, "products": [{products}]}}}}}}}}</script>'
        )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old-c78t":  # ee's redirect drops the query string
            return httpx.Response(301, headers={"Location": "https://ee.ge/new-c78t"})
        page = request.url.params.get("page")
        return httpx.Response(200, text=listing(range(1, 17) if page in (None, "1") else [17]))

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    pages = list(ee(client, Throttle(0), "old-c78t"))
    assert [len(pg["products"]) for pg in pages] == [16, 1]
    assert pages[1]["products"][0]["id"] == 17


def test_transient_errors_are_retried(monkeypatch):
    import httpx

    from gept import fetch

    monkeypatch.setattr(fetch, "RETRY_WAITS", (0, 0))
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("[Errno 49] Can't assign requested address")
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"productsCount": 1, "products": [product(1)]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    pages = list(fetch.zoommer(client, fetch.Throttle(0), 855))
    assert len(calls) == 3 and pages[0]["products"][0]["id"] == 1


def test_trickling_response_hits_the_deadline(monkeypatch):
    import time

    import httpx

    from gept import fetch

    monkeypatch.setattr(fetch, "REQUEST_DEADLINE", 0.05)

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(10):
                time.sleep(0.02)
                yield b" "

    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Trickle())))
    with pytest.raises(httpx.ReadTimeout):
        fetch.get_bounded(client, "https://ee.ge/x")


def test_bounded_get_keeps_json_and_redirect_history():
    import httpx

    from gept import fetch

    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "https://ee.ge/new"})
        return httpx.Response(200, json={"ok": "ფასი"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    r = fetch.get_bounded(client, "https://ee.ge/old")
    assert r.json() == {"ok": "ფასი"}
    assert r.url.path == "/new" and len(r.history) == 1


def test_client_errors_are_not_retried(monkeypatch):
    import httpx

    from gept import fetch

    monkeypatch.setattr(fetch, "RETRY_WAITS", (0, 0))
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        list(fetch.zoommer(client, fetch.Throttle(0), 855))
    assert len(calls) == 1


def test_count_mismatch_only_warns(fake_ee, caplog):
    fake_ee(short=[{"productsCount": 3, "products": [product(1), product(2)]}])
    items, failures = run.collect("ee")
    assert len(items) == 2 and failures == []
    assert "productsCount=3" in caplog.text


def test_kontakt_follows_next_until_the_last_page():
    import httpx

    from gept.fetch import Throttle, kontakt

    def card(i):
        return (f'<div class="prodItem product-item"><a class="prodItem__img" href="https://kontakt.ge/p{i}"></a>'
                f'<a data-product-id="{i}"></a><div class="prodItem__title">p{i}</div>'
                f'<div class="prodItem__prices"><strong><b>{i},00 ₾</b></strong></div></div>')

    seen = []

    def handler(request):
        page = int(request.url.params.get("p", "1"))
        seen.append(page)
        nxt = f'<li class="pages-item-next"><a href="https://kontakt.ge/tvs?p={page + 1}"></a></li>' if page < 3 else ""
        return httpx.Response(200, text=card(page) + nxt)

    pages = list(kontakt(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "tvs"))
    assert seen == [1, 2, 3]
    assert [p["products"][0]["id"] for p in pages] == ["1", "2", "3"]


def test_pcshop_pages_through_the_path_until_the_last_page():
    import httpx

    from gept.fetch import Throttle, pcshop

    seen = []

    def handler(request):
        assert not request.url.query  # robots.txt: Disallow: /*?
        seen.append(request.url.path)
        page = 1 if request.url.path.endswith("/tv/") else int(request.url.path.rstrip("/").rsplit("/", 1)[1])
        card = (f'<li class="product type-product post-{page} instock purchasable">'
                f'<a href="https://pcshop.ge/shop/p{page}/" class="woocommerce-LoopProduct-link">'
                f'<h2 class="woocommerce-loop-product__title">p{page}</h2></a>'
                f'<span class="price"><span class="woocommerce-Price-amount amount">{page}.00</span></span></li>')
        nxt = f'<a class="next page-numbers" href="https://pcshop.ge/x/page/{page + 1}/">→</a>' if page < 3 else ""
        count = '<p class="woocommerce-result-count">Showing 1&ndash;1 of 3 results</p>'
        return httpx.Response(200, text=count + card + nxt)

    pages = list(pcshop(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "tv-accessories/tv"))
    assert seen == ["/product-category/tv-accessories/tv/", "/product-category/tv-accessories/tv/page/2/",
                    "/product-category/tv-accessories/tv/page/3/"]
    assert [p["products"][0]["id"] for p in pages] == ["1", "2", "3"]
    assert pages[0]["productsCount"] == 3


def test_pcshop_404_past_page_one_ends_the_listing_but_page_one_fails():
    import httpx

    from gept.fetch import Throttle, pcshop

    card = ('<li class="product type-product post-1 instock purchasable">'
            '<a href="https://pcshop.ge/shop/p1/" class="woocommerce-LoopProduct-link">'
            '<h2 class="woocommerce-loop-product__title">p1</h2></a></li>'
            '<a class="next page-numbers" href="https://pcshop.ge/x/page/2/">→</a>')

    def handler(request):
        return httpx.Response(404 if "/page/" in request.url.path else 200, text=card)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert len(list(pcshop(client, Throttle(0), "tv"))) == 1
    gone = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(httpx.HTTPStatusError):
        list(pcshop(gone, Throttle(0), "tv"))


def test_stores_are_crawled_at_the_same_time(monkeypatch):
    import threading

    # Both fake stores must be inside collect() at once to get past the barrier;
    # run one after the other, the first would time out waiting for the second.
    barrier = threading.Barrier(2, timeout=5)

    def fake_collect(store, dump=None, counts=None, known=None):
        barrier.wait()
        counts[f"{store}/tvs/x"] = 1
        return {"1": item()}, []

    monkeypatch.setattr(run, "collect", fake_collect)
    assert run.main(["--dry-run", "--store", "zoommer", "--store", "ee"]) == 0


def test_gamige_looks_up_link_and_photo_once():
    import httpx

    from gept.fetch import Throttle, gamige_alta
    from gept.parse import parse_gamige

    details = []

    def handler(request):
        if request.url.path == "/api/search":
            results = [{"id": i, "name": f"p{i}", "prices": {"Alta": 10}, "oldPrices": {}} for i in (1, 2, 3)]
            return httpx.Response(200, json={"results": results, "total": 3})
        pid = request.url.path.rsplit("/", 1)[1]
        details.append(pid)
        return httpx.Response(200, json={"image": f"https://gamige.com/img/{pid}.jpg",
                                         "stores": [{"store": "Alta", "url": f"https://alta.ge/p{pid}"}]})

    known = {"1": ("https://alta.ge/p1", "https://x/1.jpg"),  # complete: no lookup
             "2": ("https://alta.ge/p2", None)}               # photo missing: looked up once
    client = httpx.Client(transport=httpx.MockTransport(handler))
    [page] = list(gamige_alta(client, Throttle(0), "ტელევიზორები", known))
    items = {i.store_product_id: i for i in parse_gamige("alta_gamige", "tvs", page["products"])}
    assert details == ["2", "3"]
    assert (items["1"].url, items["1"].image_url) == ("https://alta.ge/p1", "https://x/1.jpg")
    assert (items["2"].url, items["2"].image_url) == ("https://alta.ge/p2", "https://gamige.com/img/2.jpg")
    assert (items["3"].url, items["3"].image_url) == ("https://alta.ge/p3", "https://gamige.com/img/3.jpg")


def _ee_listing(ids, count):
    products = ",".join(f'{{"id": {i}, "name": "p{i}", "route": "x-p{i}", "price": 1, "storageQuantity": 1}}' for i in ids)
    return ('<script id="__NEXT_DATA__">{"props": {"pageProps": {"initialListingData": '
            f'{{"productsCount": {count}, "products": [{products}]}}}}}}}}</script>')


def test_ee_page_that_vanished_mid_crawl_ends_the_listing(monkeypatch):
    # Black Friday: the listing shrank while we paged, and page 3 answered 404.
    import httpx

    from gept import fetch

    monkeypatch.setattr(fetch, "RETRY_WAITS", (0, 0))
    calls = []

    def handler(request):
        page = int(request.url.params.get("page", "1"))
        calls.append(page)
        if page >= 3:
            return httpx.Response(404)
        return httpx.Response(200, text=_ee_listing(range(page * 16 - 15, page * 16 + 1), 60))

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    pages = list(fetch.ee(client, fetch.Throttle(0), "tv-c73t"))
    assert [len(p["products"]) for p in pages] == [16, 16, 0]
    assert calls == [1, 2, 3, 3]  # page 3 asked once more before giving up


def test_ee_missing_first_page_still_fails(monkeypatch):
    import httpx

    from gept import fetch

    monkeypatch.setattr(fetch, "RETRY_WAITS", (0, 0))
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(404)))
    with pytest.raises(httpx.HTTPStatusError):
        list(fetch.ee(client, fetch.Throttle(0), "gone-c1t"))


def test_a_failed_save_is_retried_once_on_a_new_connection(monkeypatch):
    from contextlib import nullcontext

    from gept import db

    monkeypatch.setattr(run, "SAVE_RETRY_WAIT", 0)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(run, "LAST_SUCCESS_FILE", __import__("pathlib").Path("/dev/null"))
    monkeypatch.setattr(run, "save_counts", lambda counts: None)
    monkeypatch.setattr(run, "load_counts", lambda: {})
    monkeypatch.setattr(run, "report", lambda issues, totals: None)
    monkeypatch.setattr(run, "collect", lambda store, dump=None, counts=None, known=None: ({"1": item()}, []))
    connects, saves = [], []
    monkeypatch.setattr(db, "connect", lambda url: connects.append(url) or nullcontext(object()))
    monkeypatch.setattr(db, "ensure_schema", lambda conn: None)

    def flaky_save(conn, store, items, observed_at):
        saves.append(store)
        if len(saves) == 1:
            raise OSError("server closed the connection unexpectedly")
        return db.Saved(1, [])

    monkeypatch.setattr(db, "save", flaky_save)
    assert run.main(["--store", "ee"]) == 0
    assert saves == ["ee", "ee"] and len(connects) == 3  # schema check + two save attempts


def test_connections_time_out_instead_of_hanging(monkeypatch):
    from gept import db

    seen = {}
    monkeypatch.setattr(db.psycopg, "connect", lambda url, **kw: seen.update(kw))
    db.connect("postgresql://test")
    assert seen["connect_timeout"] > 0 and seen["keepalives"] == 1 and seen["tcp_user_timeout"] > 0
