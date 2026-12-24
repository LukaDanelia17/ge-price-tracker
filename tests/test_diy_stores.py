"""domino.com.ge and citadeli.com: listing pages parsed offline from saved
(trimmed) copies, and how their fetchers page through a listing."""

from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from gept import catalog
from gept.fetch import Throttle, citadeli, domino
from gept.parse import citadeli_listing, comma_money, domino_listing, parse_citadeli, parse_domino

FIXTURES = Path(__file__).parent / "fixtures"
DOMINO = (FIXTURES / "domino" / "climatic_page1.html").read_text()
CITADELI = (FIXTURES / "citadeli" / "products_page1.html").read_text()


def by_id(items):
    return {i.store_product_id: i for i in items}


def test_domino_card_price_list_price_stock_photo_and_next():
    listing = domino_listing(DOMINO)
    assert listing["next"] is True and len(listing["products"]) == 3
    fan = by_id(parse_domino("domino", "x", listing["products"]))["246625"]
    assert (fan.price, fan.old_price) == (Decimal("106.00"), Decimal("289.00"))
    assert fan.in_stock is True and fan.buyable is True
    assert fan.name.startswith("მაგიდის ვენტილატორი Reffon")
    assert fan.url.startswith("https://www.domino.com.ge/products/climatic-equipments/")
    assert fan.image_url.endswith(".webp")
    assert listing["products"][0]["category"] == "ვენტილატორი"


def test_domino_without_cart_button_or_list_price():
    card = {"id": "1", "name": "x", "url": "u", "category": "", "price": "10.00000000", "old": None,
            "in_stock": False, "cart": False, "image": None}
    [item] = parse_domino("domino", "x", [card])
    assert item.old_price is None and item.in_stock is False and item.buyable is False
    # a "list price" that isn't above the price is no sale
    [item] = parse_domino("domino", "x", [{**card, "old": "10,00", "cart": True}])
    assert item.old_price is None and item.buyable is True


def test_comma_money():
    assert comma_money("1 799,00") == Decimal("1799.00")
    assert comma_money("289,00\xa0₾") == Decimal("289.00")
    assert comma_money("") is None and comma_money(None) is None


def test_citadeli_cards_prices_in_either_order_stock_and_order_only():
    listing = citadeli_listing(CITADELI, 1)
    assert listing["next"] is True
    items = by_id(parse_citadeli("citadeli", "x", listing["products"]))
    assert (items["1556"].price, items["1556"].old_price) == (Decimal("3.00"), Decimal("3.85"))
    assert (items["1337"].price, items["1337"].old_price) == (Decimal("7.85"), Decimal("9.50"))  # old after new
    assert items["516"].old_price is None and items["516"].buyable is True
    order_only = items["24157"]
    assert order_only.price is None and order_only.in_stock is False and order_only.buyable is False
    assert items["31041"].url.startswith("https://citadeli.com/products/")
    tools = next(p for p in listing["products"] if p["id"] == "516")["categories"]
    assert tools[0] == "საკანცელარიო დანა"  # leaf first


def test_citadeli_last_page_has_no_next():
    assert citadeli_listing(CITADELI, 2)["next"] is False


def test_citadeli_pages_until_no_next():
    seen = []

    def handler(request):
        page = int(request.url.params["page"])
        seen.append(page)
        html = CITADELI.replace("?page=2", f"?page={page + 1}") if page < 3 else CITADELI.replace("?page=2", "")
        return httpx.Response(200, text=html)

    pages = list(citadeli(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0)))
    assert seen == [1, 2, 3] and len(pages) == 3


def test_citadeli_empty_store_is_an_error():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html></html>")))
    with pytest.raises(RuntimeError, match="no products"):
        list(citadeli(client, Throttle(0)))


def test_domino_pages_by_path():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        last = request.url.path.endswith("/page-2/")
        return httpx.Response(200, text=DOMINO.replace("ty-pagination__next", "x") if last else DOMINO)

    pages = list(domino(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0), "climatic-equipments"))
    assert len(pages) == 2 and seen[1].endswith("/climatic-equipments/page-2/")
    assert "?" not in "".join(seen)


def test_domino_top_categories_come_from_the_homepage_menu():
    home = ('<a href="https://www.domino.com.ge/products/tile/">ფილა</a>'
            '<a href="https://www.domino.com.ge/products/%E1%83%AE%E1%83%94%E1%83%9A/">ხელ</a>'
            '<a href="https://www.domino.com.ge/products/tile/sub/">sub</a>')

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, text=home)
        return httpx.Response(200, text=DOMINO.replace("ty-pagination__next", "x"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    refs = [ref for ref, pages, names in catalog.sources("domino", client, Throttle(0), {}, {}, [])]
    assert refs == ["tile", "ხელ"]
