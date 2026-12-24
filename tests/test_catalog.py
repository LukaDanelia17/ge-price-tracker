"""Whole-catalog collection: category groups, discovery of each store's
listings, and how run.collect() merges them with the configured categories."""

import json
from pathlib import Path

import httpx
import pytest

from gept import catalog, fetch, run
from gept.catalog import classify
from gept.fetch import Throttle

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("names, group", [
    # Zoommer: Georgian (category, parent); brand-only names fall back to the parent.
    (["სათამაშო საჭეები", "Gaming აქსესუარები"], "gaming"),  # where the Logitech G923 lives
    (["PlayStation-ის აქსესუარები", "PlayStation"], "gaming"),  # the G923 for PS5
    (["სავარძლები", "Gaming აქსესუარები"], "gaming"),
    (["მობილურის ჩასადებები", "მობილურის აქსესუარები"], "accessories"),
    (["Xiaomi", "მობილური ტელეფონები"], "smartphones"),
    (["JBL", "აუდიო სისტემა"], "audio"),
    (["ლეპტოპის ჩანთები", "ლეპტოპის აქსესუარები"], "accessories"),
    (["მაუსები", "ლეპტოპის აქსესუარები"], "peripherals"),
    (["სმარტ ჩამრთველები", "მონიტორინგი"], "smart_home"),
    # gamige's own Georgian categories
    (["სამზარეულო ტექნიკა"], "small_appliances"),
    (["მსხვილი ტექნიკა"], "large_appliances"),
    # ee: the leaf's Georgian and English slugs
    (["geiming-sache-da-aqsesuarebi-c190t gaming-wheel-and-accessories-c190t"], "gaming"),
    (["skami-c39t chair-c39t"], "home"),  # not "hair" → personal care
    (["samzareulos-kombaini-c205t food-processor-c205t"], "small_appliances"),  # not a CPU
    (["televizoris-magida-c74t tv-unit-c74t"], "home"),
    (["televizoris-sakidi-c289t tv-mounts-c289t"], "accessories"),
    (["mobiluris-qeisi-c477t phone-case-c477t"], "accessories"),
    # kontakt / pcshop: path segments, leaf first
    (["kabeliani-qursasmenebi", "qursasmenebi", "mobilurebi-da-aksesuarebi"], "headphones"),
    (["mikrotalghuri-ghumeli", "samzareulos-tsvrili-teknika", "samzareulos-teknika"], "small_appliances"),
    (["macivrebi", "samzareulos-mskhvili-teknika", "samzareulos-teknika"], "large_appliances"),
    (["asus", "monitorebi", "kompiuteruli-teknika"], "computers"),
    (["graphics-adapters", "pc-hardware"], "computers"),
    (["wheels", "accessories"], "gaming"),
    (["nothing-we-know"], "other"),
    # ee promo categories say nothing, so the product's own name decides
    (["onlain-eqskluzivi-c400t online-exclusive-c400t", "ონლაინ ექსკლუზივი", "MARAZZI Refrigerator BMF-355FSI(SW)"], "large_appliances"),
    (["", "ციფრული ტექნიკა (აუთლეტი)", "ARDESTO Thermal Mug 500ml AR2650GT"], "home"),
    (["", "ონლაინ ექსკლუზივი", "GEOPets კატის საკაწრი დიკო L"], "home"),
    (["", "ონლაინ ექსკლუზივი", "DJI Pocket 3 Standard Combo"], "photo_video"),
    (["", "ონლაინ ექსკლუზივი", "Gift Card - 50 ₾"], "other"),
    # ...but a category name that matches always wins over the product's name
    (["televizoris-sakidi-c289t tv-mounts-c289t", "", "Samsung QE65 wall mount"], "accessories"),
    (["Canon", "Mirrorless"], "photo_video"),
])
def test_classify(names, group):
    assert classify(names) == group


def test_every_rule_group_has_a_name():
    assert {g for g, _ in catalog.RULES} <= set(catalog.GROUPS)


def product(pid, **extra):
    return {"id": pid, "name": f"p{pid}", "route": f"x-p{pid}", "price": 10, "storageQuantity": 1, **extra}


@pytest.fixture
def ee_store(monkeypatch):
    """collect("ee") with one configured listing and canned catalog listings."""
    monkeypatch.setattr(run, "CATEGORIES", {"ee": {"tvs": ["tv-c73t"]}})
    monkeypatch.setattr(run, "WHOLE_CATALOG", {"ee"})
    monkeypatch.setattr(run.fetch, "ee", lambda client, throttle, slug: iter(
        [{"productsCount": 2, "products": [product(1), product(2)]}]))

    def install(*listings):
        monkeypatch.setattr(run.catalog, "sources", lambda *args: iter(listings))

    return install


def test_catalog_adds_the_rest_in_groups_and_configured_wins(ee_store):
    rest = [{"productsCount": 2, "products": [product(2), product(3)]}]
    ee_store(("wheels-c190t", iter(rest), lambda p: ["gaming-wheel-c190t"]))
    counts = {}
    items, failures = run.collect("ee", counts=counts)
    assert failures == []
    assert {pid: i.category for pid, i in items.items()} == {"1": "tvs", "2": "tvs", "3": "gaming"}
    assert counts["ee/group/gaming"] == 1 and counts["ee/group/tvs"] == 2


def test_empty_catalog_listing_is_fine_but_a_broken_one_fails(ee_store):
    def broken():
        raise httpx.ConnectError("down")
        yield

    ee_store(
        ("empty-c1t", iter([{"productsCount": 0, "products": []}]), lambda p: []),
        ("broken-c2t", broken(), lambda p: []),
    )
    counts = {}
    items, failures = run.collect("ee", counts=counts)
    assert failures == ["ee/catalog/broken-c2t"]
    assert set(items) == {"1", "2"}
    assert not any(k.startswith("ee/group/") for k in counts)  # no drop alerts from a partial catalog


def test_catalog_discovery_failure_fails_the_store(ee_store, monkeypatch):
    def boom(*args):
        raise httpx.ConnectError("no sitemap")
        yield

    monkeypatch.setattr(run.catalog, "sources", boom)
    _, failures = run.collect("ee")
    assert failures == ["ee/catalog"]


def sitemap(*urls):
    return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


def listing_html(*products):
    data = {"props": {"pageProps": {"initialListingData": {"productsCount": len(products), "products": list(products)}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def test_ee_sources_skip_configured_leaves_and_name_items_by_their_own_leaf():
    requested = []

    def handler(request):
        url = str(request.url)
        requested.append(request.url.path)
        if url == "https://ee.ge/sitemap.xml":
            return httpx.Response(200, text=sitemap("https://ee.ge/sitemap/category/a-c1.xml",
                                                    "https://ee.ge/sitemap/products/a-c1.xml"))
        if url == "https://ee.ge/sitemap/category/a-c1.xml":
            return httpx.Response(200, text=sitemap(
                "https://ee.ge/joistiki-c415t", "https://ee.ge/joystick-c415t",
                "https://ee.ge/televizori-c73t", "https://ee.ge/gone-c9t", "https://ee.ge/section-c1s",
                "https://ee.ge/ventilatori-c16t"))
        if request.url.path == "/joistiki-c415t":
            return httpx.Response(200, text=listing_html(product(5, categoryId=415, categoryName="ჯოისტიკი")))
        if request.url.path == "/ventilatori-c16t":  # a leaf slug that now shows a section page
            return httpx.Response(200, text='<script id="__NEXT_DATA__">{"props": {"pageProps": {}}}</script>')
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    out = [(ref, list(pages), names) for ref, pages, names in
           catalog.sources("ee", client, Throttle(0), {"tvs": ["televizori-c73t"]}, {}, [])]
    assert [ref for ref, _, _ in out] == ["gone-c9t", "ventilatori-c16t", "joistiki-c415t"]
    gone, section, joysticks = out
    assert gone[1] == []  # 404 on page 1: skipped, not failed
    assert section[1] == []  # no product list any more: skipped, not failed
    first = joysticks[1][0]["products"][0]
    assert first["id"] == 5
    assert classify(joysticks[2](first)) == "gaming"
    assert "/televizori-c73t" not in requested and "/sitemap/products/a-c1.xml" not in requested


def test_kontakt_sources_descend_through_landing_pages():
    listing = (FIXTURES / "kontakt" / "televizorebi_page1.html").read_text()
    requested = []

    def handler(request):
        url = str(request.url)
        requested.append(url)
        if url == "https://kontakt.ge/media/sitemap/sitemap_ge.xml":
            return httpx.Response(200, text=sitemap("https://kontakt.ge/media/sitemap/sitemap_ge-2-1.xml"))
        if url.endswith("sitemap_ge-2-1.xml"):
            return httpx.Response(200, text=sitemap(
                "https://kontakt.ge/top", "https://kontakt.ge/top/listing", "https://kontakt.ge/top/listing/brand",
                "https://kontakt.ge/top/mine", "https://kontakt.ge/some-product", "https://kontakt.ge/catalog/x"))
        if url == "https://kontakt.ge/top/listing":
            return httpx.Response(200, text=listing)
        return httpx.Response(200, text="<html></html>")  # landing page / past the last page

    client = httpx.Client(transport=httpx.MockTransport(handler))
    errors = []
    out = [(ref, list(pages), names({})) for ref, pages, names in
           catalog.sources("kontakt", client, Throttle(0), {"x": ["top/mine"]}, {}, errors)]
    assert [ref for ref, _, _ in out] == ["top/listing"]
    assert out[0][1][0]["products"] and out[0][2] == ["listing", "top"]
    assert errors == []
    assert not any(u.endswith(("/top/mine", "/brand", "/some-product", "/catalog/x")) for u in requested)


def test_pcshop_sources_take_english_leaves_only():
    def handler(request):
        if request.url.path == "/sitemap-taxonomy-product_cat.xml":
            return httpx.Response(200, text=sitemap(*(
                f"https://pcshop.ge/product-category/{p}/" for p in
                ["accessories", "accessories/wheels", "accessories/headphones", "notebooks", "notebooks/gaming",
                 "%E1%83%90%E1%83%A5%E1%83%A1/x"])))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    refs = [ref for ref, _, _ in catalog.sources(
        "pcshop", client, Throttle(0), {"laptops": ["notebooks"], "headphones": ["accessories/headphones"]}, {}, [])]
    assert refs == ["accessories/wheels"]


def test_whole_catalog_fetchers_drop_the_category_filter():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"products": [], "productsCount": 0, "results": [], "total": 0})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    list(fetch.zoommer(client, Throttle(0), None))
    list(fetch.gamige_alta(client, Throttle(0), None))
    assert "CategoryId" not in seen[0] and "category" not in seen[1]
    assert seen[1]["store"] == "Alta"


@pytest.mark.parametrize("name, group, expected", [
    ("ყავის აპარატი DeLonghi ECAM450.65.S", "small_appliances", "coffee_machines"),
    ("Philips EP2220/10 Coffee Machine", "other", "coffee_machines"),
    ("DELONGHI ECAM470.85.MB", "small_appliances", "coffee_machines"),
    ("Xiaomi Mijia Capsule Coffee Machine Black", "small_appliances", "coffee_machines"),
    ("ელექტრო ყავის მადუღარა ILITEK IL-4345", "home", "coffee_machines"),
    ("Melitta Filter Coffee Machine Epour 1024-11EU", "small_appliances", "coffee_machines"),
    ("NIVONA Coffee Machine Cleaning Tablet NIRT 701", "small_appliances", "small_appliances"),
    ("ყავის აპარატის წყლის ფილტრი DeLonghi DLSC200", "accessories", "accessories"),
    ("DeLonghi Coffee Machine Glasses (DLSC310)", "accessories", "accessories"),
    ("ყავის მარცვლები Lavazza Espresso 500g", "home", "home"),
    ("Melitta Coffee Grinder Molino Black", "small_appliances", "small_appliances"),
    ("ყავის მადუღარა Ardesto AR0806AGS", "home", "home"),            # a stovetop pot
    ("DeLonghi Kettle Brillante Black KBJ2001.BK", "small_appliances", "small_appliances"),
    ("ყავის აპარატი DeLonghi ECAM450.65.S", "smartphones", "smartphones"),  # configured categories stay
    ("DeLonghi Magnifica Evo (ECAM290.42.TB)", "small_appliances", "coffee_machines"),  # no "coffee" word
    ("Nespresso Vertuo Pop Black", "small_appliances", "coffee_machines"),
    ("DELONGHI EXAM420.55.GR", "other", "coffee_machines"),
    ("UGREEN EC705 Car Charger 130W Grey", "accessories", "accessories"),      # a code, no coffee brand
    ("კერამოგრანიტი Cicogres P ESSENZA MIEL MAT", "diy", "diy"),
    ("პლინტუსი Salag NGF galician oak", "diy", "diy"),
    ("ელექტრო ჩოპერი Arshia EC116-2617 1.5ლ", "small_appliances", "small_appliances"),
    ("ფილტრის ყავის აპარატი Melitta Epos 1024-04EU", "small_appliances", "coffee_machines"),
    ("Beko CEG 5331 X Bean to Cup Coffee Maker", "small_appliances", "coffee_machines"),
    ("Electrolux E6EC1-6BST Espresso", "small_appliances", "coffee_machines"),
    ("Smeg TSF01EGMEU", "small_appliances", "small_appliances"),            # a toaster
    ("Massif Irish Coffee Table", "home", "home"),
    ("DeLonghi Alicia Latte EMF2.BK", "small_appliances", "coffee_machines"),
])
def test_coffee_machines_get_their_own_group(name, group, expected):
    assert catalog.refine(group, name) == expected
