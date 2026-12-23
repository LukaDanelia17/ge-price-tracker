"""Turn the product JSON shared by zoommer.ge, alta.ge and ee.ge into Items.

All three stores run the same platform, so one parser covers them. See
DISCOVERY.md for which fields are trustworthy.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from selectolax.lexbor import LexborHTMLParser

BASE_URL = {
    "zoommer": "https://zoommer.ge/",
    "ee": "https://ee.ge/",
}

CENTS = Decimal("0.01")


@dataclass(frozen=True)
class Item:
    store: str
    store_product_id: str
    name: str
    url: str
    category: str
    price: Decimal | None
    old_price: Decimal | None
    in_stock: bool | None  # None = the store doesn't report stock (zoommer)
    buyable: bool
    # Raw discount fields as the store reports them. They disagree with
    # previousPrice, so they are kept for analysis but never used as old_price.
    has_discount: bool | None
    discount_amount: Decimal | None
    discount_percent: Decimal | None
    # Product photo on the store's own server, for the dashboard. Not part of
    # state(): a new photo isn't a price change.
    image_url: str | None = None

    def state(self) -> tuple:
        """The fields whose change is worth a price_changes row."""
        return (self.price, self.old_price, self.in_stock, self.buyable)


def money(value) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(CENTS)


def is_in_stock(store: str, p: dict) -> bool | None:
    if store == "zoommer":
        # Zoommer's listing reports isInStock=false for everything and has no
        # storageQuantity: stock is unknown.
        return None
    return (p.get("storageQuantity") or 0) > 0


def is_buyable(p: dict) -> bool:
    """The listing would let you add it to the cart."""
    return not p.get("disableBuyButton") and not p.get("onSaleSoon") and (p.get("price") or 0) > 0


def parse_products(store: str, category: str, products: list[dict]) -> list[Item]:
    return [
        Item(
            store=store,
            store_product_id=str(p["id"]),
            name=p["name"].strip(),
            url=BASE_URL[store] + p["route"].lstrip("/"),
            category=category,
            price=money(p.get("price")),
            # Only previousPrice is the crossed-out price.
            old_price=money(p.get("previousPrice")),
            in_stock=is_in_stock(store, p),
            buyable=is_buyable(p),
            has_discount=p.get("hasDiscount"),
            discount_amount=money(p.get("discountAmount")),
            discount_percent=money(p.get("discountPercent")),
            image_url=p.get("imageUrl") or None,
        )
        for p in products
    ]


# The store label gamige.com uses for alta.ge inside its price maps.
GAMIGE_ALTA_LABEL = "alta"


def parse_gamige(store: str, category: str, products: list[dict]) -> list[Item]:
    """alta.ge prices taken second-hand from gamige.com's comparison API.

    gamige's list items carry only price and old_price per store (no stock,
    no buy-button state), so in_stock is unknown here. The fetcher resolves the
    real alta.ge link into "altaUrl" (once per product); we fall back to
    gamige's own comparison page if it's missing. See DISCOVERY.md.
    """
    items = []
    for p in products:
        price = _alta_value(p.get("prices"))
        if price is None:
            continue  # gamige matched this product but alta doesn't carry it
        price = money(price)
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=p["name"].strip(),
                url=p.get("altaUrl") or f"https://gamige.com/?p={p['id']}",
                category=category,
                price=price,
                old_price=money(_alta_value(p.get("oldPrices"))),
                in_stock=None,  # gamige's listing doesn't report stock
                buyable=bool(price and price > 0),
                has_discount=None,
                discount_amount=None,
                discount_percent=None,
                image_url=p.get("image") or None,
            )
        )
    return items


def _alta_value(prices: dict | None):
    """alta's entry from a gamige {store: price} map, matched case-insensitively."""
    for store, value in (prices or {}).items():
        if store.lower() == GAMIGE_ALTA_LABEL:
            return value
    return None


# kontakt.ge's listing is filtered to in-stock items while this filter tag shows.
KONTAKT_IN_STOCK_TAG = "მარაგში: დიახ"


def kontakt_money(text: str | None) -> Decimal | None:
    """'1539,99 ₾' -> 1539.99; '------ ₾' (no price shown) -> None."""
    digits = re.sub(r"[^\d,.]", "", text or "")
    if not re.search(r"\d", digits):
        return None
    if "," in digits:  # comma decimal; any dots are thousands separators
        digits = digits.replace(".", "").replace(",", ".")
    return money(digits)


def kontakt_listing(html: str) -> dict:
    """Product cards on a kontakt.ge category page: {products, next_url}.

    Prices stay as the page's text (parse_kontakt converts them) so a page can
    be dumped as JSON. Raises if a card lacks its id, title or link: that means
    the layout changed, and the category should fail rather than come back thin.
    """
    tree = LexborHTMLParser(html)
    in_stock = True if any(n.text(strip=True) == KONTAKT_IN_STOCK_TAG for n in tree.css(".customTag span")) else None
    products = []
    for card in tree.css(".prodItem.product-item"):
        pid, title, link = card.css_first("[data-product-id]"), card.css_first(".prodItem__title"), card.css_first("a.prodItem__img")
        if not (pid and title and link):
            raise ValueError("kontakt card without id/title/link; page layout changed?")
        prices = card.css_first(".prodItem__prices strong")
        current = prices.css_first("b") if prices else None
        crossed = prices.css_first("i") if prices else None
        img = link.css_first("img")
        products.append({
            "id": pid.attributes["data-product-id"],
            "name": title.text(strip=True),
            "url": link.attributes["href"],
            "price": current.text(strip=True) if current else None,
            "old": crossed.text(strip=True) if crossed else None,
            "in_stock": in_stock,
            "image": img.attributes.get("src") if img else None,
        })
    nxt = tree.css_first(".pages-item-next a")
    return {"products": products, "next_url": nxt.attributes.get("href") if nxt else None}


def parse_kontakt(store: str, category: str, products: list[dict]) -> list[Item]:
    """kontakt.ge cards from kontakt_listing. No buy-button or raw discount
    fields on its listing; buyable just mirrors a shown price > 0."""
    items = []
    for p in products:
        price = kontakt_money(p["price"])
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=p["name"].strip(),
                url=p["url"],
                category=category,
                price=price,
                old_price=kontakt_money(p["old"]),
                in_stock=p.get("in_stock"),
                buyable=bool(price and price > 0),
                has_discount=None,
                discount_amount=None,
                discount_percent=None,
                image_url=p.get("image") or None,
            )
        )
    return items


def pcshop_money(text: str | None) -> Decimal | None:
    """'₾2,199.00' -> 2199.00 (comma thousands, dot decimals); no digits -> None."""
    digits = re.sub(r"[^\d.]", "", text or "")
    if not re.search(r"\d", digits):
        return None
    return money(digits)


def _pcshop_total(tree: LexborHTMLParser) -> int | None:
    """N from WooCommerce's "Showing 1–20 of N results" line."""
    node = tree.css_first(".woocommerce-result-count")
    text = node.text(strip=True) if node else ""
    if m := re.search(r"of (\d+) results|all (\d+) results", text):
        return int(m.group(1) or m.group(2))
    return 1 if "single result" in text else None


def pcshop_listing(html: str) -> dict:
    """Product cards on a pcshop.ge (WooCommerce) category page:
    {products, next_url, total}.

    Prices stay as the page's text (parse_pcshop converts them). The card's
    classes carry WooCommerce's own flags: instock/outofstock/onbackorder,
    purchasable (buy button) and sale. Raises if a card lacks its id, title or
    link: the layout changed, and the category should fail rather than come
    back thin.
    """
    tree = LexborHTMLParser(html)
    products = []
    for card in tree.css("li.product.type-product"):
        classes = set((card.attributes.get("class") or "").split())
        pid = next((c[5:] for c in classes if c.startswith("post-") and c[5:].isdigit()), None)
        title = card.css_first(".woocommerce-loop-product__title")
        link = card.css_first("a.woocommerce-LoopProduct-link")
        if not (pid and title and link and link.attributes.get("href")):
            raise ValueError("pcshop card without id/title/link; page layout changed?")
        sale_now, crossed = card.css_first(".price ins .amount"), card.css_first(".price del .amount")
        amounts = card.css(".price .amount")
        if sale_now:
            current = sale_now
        elif len(amounts) == 1:
            current = amounts[0]
        else:
            current = None  # no price, or a "from – to" range (variable product)
        if "instock" in classes:
            stock = True
        elif classes & {"outofstock", "onbackorder"}:
            stock = False
        else:
            stock = None
        img = card.css_first("img")
        src = (img.attributes.get("src") or "") if img else ""
        if src.startswith("//"):
            src = "https:" + src
        products.append({
            "id": pid,
            "name": title.text(strip=True),
            "url": link.attributes["href"],
            "price": current.text(strip=True) if current else None,
            "old": crossed.text(strip=True) if sale_now and crossed else None,
            "in_stock": stock,
            "purchasable": "purchasable" in classes,
            "on_sale": "sale" in classes,
            "image": src if src.startswith("https://") else None,
        })
    nxt = tree.css_first("a.next.page-numbers")
    return {
        "products": products,
        "next_url": nxt.attributes.get("href") if nxt else None,
        "total": _pcshop_total(tree),
    }


def parse_pcshop(store: str, category: str, products: list[dict]) -> list[Item]:
    """pcshop.ge cards from pcshop_listing. buyable = the card is purchasable
    and shows a price > 0; the raw WooCommerce "sale" flag goes to has_discount
    (informational only, like the other stores' hasDiscount)."""
    items = []
    for p in products:
        price = pcshop_money(p["price"])
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=p["name"].strip(),
                url=p["url"],
                category=category,
                price=price,
                old_price=pcshop_money(p["old"]),
                in_stock=p.get("in_stock"),
                buyable=bool(p.get("purchasable") and price and price > 0),
                has_discount=p.get("on_sale"),
                discount_amount=None,
                discount_percent=None,
                image_url=p.get("image") or None,
            )
        )
    return items


def next_data(html: str) -> dict:
    node = LexborHTMLParser(html).css_first("script#__NEXT_DATA__")
    if node is None:
        raise ValueError("no __NEXT_DATA__ script in page")
    return json.loads(node.text())


class NotAListing(ValueError):
    """The page is not a product listing (e.g. an ee section page)."""


def listing_from_html(html: str) -> dict:
    """The listing envelope ({products, productsCount, ...}) embedded in a category page."""
    listing = next_data(html)["props"]["pageProps"].get("initialListingData")
    if listing is None:
        raise NotAListing("page has no initialListingData (not a leaf category?)")
    return listing
