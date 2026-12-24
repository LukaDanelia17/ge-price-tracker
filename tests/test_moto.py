"""Moto gear stores: dreamride.ge and husky.ge (WooCommerce Store API) and
scootscoot.ge (Store API for bikes + its own equipment JSON), parsed offline
from trimmed real responses. Helmets get their own group."""

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from gept import catalog
from gept.fetch import Throttle, scootscoot_items, woo
from gept.parse import parse_woo

FIXTURES = Path(__file__).parent / "fixtures" / "moto"
STORE_API = json.loads((FIXTURES / "store_api.json").read_text())
SS_ITEMS = json.loads((FIXTURES / "scootscoot_items.json").read_text())


def by_id(items):
    return {i.store_product_id: i for i in items}


def group(p):
    return catalog.classify(catalog._moto_label(p))


def test_woo_prices_are_minor_units_and_regular_price_is_the_struck_one():
    items = by_id(parse_woo("dreamride", "x", STORE_API))
    helmet = items["20298"]
    assert (helmet.price, helmet.old_price) == (Decimal("350.00"), Decimal("450.00"))
    assert helmet.in_stock is True and helmet.buyable is True and helmet.has_discount is True
    assert helmet.url.startswith("https://dreamride.ge/product/") and helmet.image_url
    assert items["20243"].old_price is None  # regular == price: no sale


def test_woo_unpriced_product_has_no_price():
    unpriced = {**STORE_API[0], "is_purchasable": False,
                "prices": {**STORE_API[0]["prices"], "price": "0", "regular_price": "0", "sale_price": "0"}}
    [item] = parse_woo("husky", "x", [unpriced])
    assert item.price is None and item.old_price is None and item.buyable is False


def test_woo_out_of_stock_is_not_buyable():
    holder = by_id(parse_woo("dreamride", "x", STORE_API))["21476"]
    assert holder.in_stock is False and holder.buyable is False and holder.price == Decimal("130.00")


def test_scootscoot_items_price_and_unknown_stock():
    items = by_id(parse_woo("scootscoot", "x", SS_ITEMS))
    helmet = items["48463"]
    assert helmet.price == Decimal("289.00") and helmet.old_price is None
    assert helmet.in_stock is None and helmet.buyable is True
    assert helmet.url.startswith("https://scootscoot.ge/items/")


def test_scootscoot_item_sale_reads_like_its_page_script():
    base = {**SS_ITEMS[0], "p": 300, "s": 250, "o": None}
    [item] = parse_woo("scootscoot", "x", [base])
    assert (item.price, item.old_price) == (Decimal("250.00"), Decimal("300.00"))
    [item] = parse_woo("scootscoot", "x", [{**base, "s": None, "o": 400}])
    assert (item.price, item.old_price) == (Decimal("300.00"), Decimal("400.00"))


def test_helmets_get_their_own_group_but_visors_dont():
    groups = {str(p["id"]): group(p) for p in STORE_API + SS_ITEMS}
    assert groups["20298"] == "helmets"      # dreamride full-face
    assert groups["28376"] == "helmets"      # husky, filed under clothing + helmets
    assert groups["48463"] == "helmets"      # scootscoot equipment
    assert groups["20243"] == "moto_gear"    # a visor filed under helmets too
    assert groups["47088"] == "moto_gear"    # scootscoot helmet accessories
    assert groups["21476"] == "moto_gear"    # phone holder
    assert groups["47511"] == "hobby"        # the motorcycle itself


def test_woo_pages_until_total_pages():
    seen = []

    def handler(request):
        page = int(request.url.params["page"])
        seen.append(page)
        assert request.url.path == "/wp-json/wc/store/v1/products"
        return httpx.Response(200, json=STORE_API, headers={"X-WP-Total": "15", "X-WP-TotalPages": "3"})

    pages = list(woo(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "husky.ge"))
    assert seen == [1, 2, 3] and pages[0]["productsCount"] == 15


def test_woo_empty_store_is_an_error():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])))
    with pytest.raises(RuntimeError, match="no products"):
        list(woo(client, Throttle(0), "dreamride.ge"))


def test_scootscoot_has_bikes_and_equipment_sources():
    def handler(request):
        if request.url.path == "/wp-json/ss/v1/items":
            return httpx.Response(200, json=SS_ITEMS)
        return httpx.Response(200, json=STORE_API[-1:], headers={"X-WP-TotalPages": "1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = {ref: [p for page in pages for p in page["products"]]
           for ref, pages, _ in catalog.sources("scootscoot", client, Throttle(0), {}, {}, [])}
    assert set(got) == {"all", "equipment"} and len(got["equipment"]) == 2
    assert list(scootscoot_items(client, Throttle(0)))[0]["productsCount"] == 2


# --- rbola.ge (Storera): server-rendered listing pages ---------------------

from gept.fetch import rbola  # noqa: E402
from gept.parse import parse_rbola, rbola_listing  # noqa: E402

RBOLA = (Path(__file__).parent / "fixtures" / "rbola" / "helmets_page1.html").read_text()


def test_rbola_card_price_struck_price_and_photo():
    listing = rbola_listing(RBOLA, 1)
    assert listing["next"] is True and len(listing["products"]) == 3
    helmet = by_id(parse_rbola("rbola", "x", listing["products"]))["ilm-f607"]
    assert (helmet.price, helmet.old_price) == (Decimal("149.00"), Decimal("300.00"))
    assert helmet.in_stock is None and helmet.buyable is True and helmet.has_discount is True
    assert helmet.url == "https://rbola.ge/products/ilm-f607"
    assert helmet.image_url.startswith("https://rbola.ge/files/products/")
    assert rbola_listing(RBOLA, 2)["next"] is False


def test_rbola_visors_are_crawled_before_helmets_and_stay_gear():
    menu = ('<a href="/categories/7">დახურული ჩაფხუტი</a>'
            '<a href="/categories/ვიზორები">ვიზორები ( ჩაფხუტის საქარე მინები )</a>'
            '<a href="/categories/27">AGV</a><a href="/categories/8">ხელთათმანი</a>')
    seen = []

    def handler(request):
        if request.url.path == "/categories" and "page" not in request.url.params:
            return httpx.Response(200, text=menu)
        seen.append(request.url.path)
        return httpx.Response(200, text=RBOLA.replace("page=2", "x"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    groups = {}
    for ref, pages, label in catalog.sources("rbola", client, Throttle(0), {}, {}, []):
        for page in pages:
            for p in page["products"]:
                groups.setdefault(ref, catalog.classify(label(p)))
    assert list(groups) == ["ვიზორები ( ჩაფხუტის საქარე მინები )", "დახურული ჩაფხუტი", "AGV", "ხელთათმანი", "all"]
    assert groups["ვიზორები ( ჩაფხუტის საქარე მინები )"] == "moto_gear"
    assert groups["დახურული ჩაფხუტი"] == groups["AGV"] == "helmets"
    assert groups["ხელთათმანი"] == "moto_gear"
    assert seen[-1] == "/products"


def test_rbola_pages_with_page_param_until_no_next():
    pages_seen = []

    def handler(request):
        page = int(request.url.params["page"])
        pages_seen.append(page)
        return httpx.Response(200, text=RBOLA.replace("page=2", f"page={page + 1}") if page < 2 else RBOLA.replace("page=2", ""))

    pages = list(rbola(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "categories/7"))
    assert pages_seen == [1, 2] and len(pages) == 2


# --- pitstopmoto.ge: server-rendered category pages, ?p=N --------------------

from gept.fetch import pitstop  # noqa: E402
from gept.parse import pitstop_listing  # noqa: E402

PITSTOP = (Path(__file__).parent / "fixtures" / "pitstopmoto" / "oil_page1.html").read_text()


def test_pitstop_sale_regular_and_zero_sale_price_cards():
    items = by_id(parse_rbola("pitstopmoto", "x", pitstop_listing(PITSTOP)))
    sale = items["16657"]
    assert (sale.price, sale.old_price) == (Decimal("29.75"), Decimal("35.00"))
    assert sale.url.endswith("/16657") and sale.image_url.startswith("https://pitstopmoto.ge/admin/uploads/")
    assert (items["14329"].price, items["14329"].old_price) == (Decimal("105.00"), None)  # no sale
    # the site shows a 0.00 sale price here: we keep the regular price, no discount
    assert (items["16654"].price, items["16654"].old_price) == (Decimal("35.00"), None)
    assert all(i.in_stock is None and i.buyable for i in items.values())


def test_pitstop_pages_until_an_empty_page():
    seen = []

    def handler(request):
        page = int(request.url.params["p"])
        seen.append(page)
        return httpx.Response(200, text=PITSTOP if page == 1 else
                              PITSTOP.replace("/16657", "/1").replace("/16654", "/2").replace("/14329", "/3") if page == 2
                              else "<html></html>")

    pages = list(pitstop(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "/ka/store/x_1"))
    assert seen == [1, 2, 3] and len(pages) == 2


def test_pitstop_stops_when_a_page_repeats():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=PITSTOP)))
    assert len(list(pitstop(client, Throttle(0), "/ka/store/x_1"))) == 1


def test_pitstop_order_helmet_addons_then_helmets_then_bikes_then_rest():
    menu = "".join(f'<a href="/ka/store/{p}/">x</a>' for p in (
        "equipment_129", "equipment_129//helmets_27", "equipment_129/helmets_27/VISOR_48",
        "equipment_129/helmets_27/full-face_40", "motorcycle_26", "motorcycle_26/style_130",
        "parts-and-accessories_131", "gift-ideas_153"))

    def handler(request):
        if "p" not in request.url.params:
            return httpx.Response(200, text=menu)
        return httpx.Response(200, text="<html></html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    refs = [ref for ref, pages, label in catalog.sources("pitstopmoto", client, Throttle(0), {}, {}, [])]
    assert refs == ["/ka/store/equipment_129/helmets_27/VISOR_48", "/ka/store/equipment_129/helmets_27",
                    "/ka/store/motorcycle_26/style_130", "/ka/store/equipment_129", "/ka/store/parts-and-accessories_131"]


def test_rate_limit_429_is_retried(monkeypatch):
    from gept import fetch
    monkeypatch.setattr(fetch.time, "sleep", lambda s: waits.append(s))
    waits, calls = [], []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "90"})
        return httpx.Response(200, text="ok")

    r = fetch.get_with_retry(httpx.Client(transport=httpx.MockTransport(handler)), "https://x.test/")
    assert r.text == "ok" and waits == [90]
