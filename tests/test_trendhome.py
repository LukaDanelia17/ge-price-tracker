"""trendhome.ge: its storefront JSON API, parsed offline from a saved page."""

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from gept import catalog, run
from gept.fetch import Throttle, trendhome
from gept.parse import parse_trendhome

PAGE = json.loads((Path(__file__).parent / "fixtures" / "trendhome" / "products_offset0.json").read_text())


@pytest.fixture
def items():
    return {i.store_product_id: i for i in parse_trendhome("trendhome", "home", PAGE["results"])}


def test_sale_price_crossed_out_price_stock_and_link(items):
    tree = items["220747352"]
    assert (tree.price, tree.old_price) == (Decimal("602.00"), Decimal("860.00"))
    assert tree.in_stock is True and tree.buyable is True
    assert tree.has_discount is True and tree.discount_percent == Decimal("30")
    assert tree.discount_amount == Decimal("258.00")
    assert tree.url == "https://trendhome.ge/products/220747352"
    assert tree.image_url.startswith("https://trendhome.ge/uploads/")


def test_georgian_name_with_size_tells_same_named_products_apart(items):
    small, big = items["220747352"], items["1691428239"]
    assert small.name.startswith("ნაძვის ხე") and small.name.endswith("(სიმაღლე 210-სმ, სიგანე 110-სმ)")
    assert small.name != big.name


def test_out_of_stock_is_not_buyable(items):
    assert items["1691428239"].in_stock is False and items["1691428239"].buyable is False


def test_no_sale_means_no_old_price(items):
    cups = items["553758520"]  # original_price == price
    assert cups.old_price is None and cups.has_discount is False and cups.discount_amount is None
    assert cups.name == "ყავის ფინჯანი (6 ცალი)"  # no dimensions: name as is


def test_every_trendhome_category_is_home():
    for p in PAGE["results"]:
        assert catalog.classify([p["category"], p["subcategory"], p["name"]]) == "home"
    assert catalog.classify(["Tableware", "Wine Glasses", "x"]) == "home"  # not smart glasses


def test_pages_by_offset_until_count():
    offsets = []

    def handler(request):
        off = int(request.url.params["offset"])
        assert request.url.params["limit"] == "16"
        offsets.append(off)
        ids = range(off, min(off + 16, 40))
        return httpx.Response(200, json={"count": 40, "results": [{**PAGE["results"][2], "id": i} for i in ids]})

    pages = list(trendhome(httpx.Client(transport=httpx.MockTransport(handler)), Throttle(0)))
    assert offsets == [0, 16, 32] and sum(len(p["products"]) for p in pages) == 40


def test_an_empty_store_is_an_error_not_an_empty_category():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"count": 0, "results": []})))
    with pytest.raises(RuntimeError, match="no products"):
        list(trendhome(client, Throttle(0)))


def test_collect_puts_the_whole_store_in_home(monkeypatch):
    monkeypatch.setattr(run.fetch, "trendhome", lambda client, throttle, *a: iter(
        [{"products": PAGE["results"], "productsCount": len(PAGE["results"])}]))
    counts = {}
    items, failures = run.collect("trendhome", counts=counts)
    assert failures == [] and len(items) == 4
    assert {i.category for i in items.values()} == {"home"} and counts["trendhome/group/home"] == 4
