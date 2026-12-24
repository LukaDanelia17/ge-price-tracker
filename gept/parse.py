"""Turn the product JSON shared by zoommer.ge, alta.ge and ee.ge into Items.

All three stores run the same platform, so one parser covers them. See
DISCOVERY.md for which fields are trustworthy.
"""

import html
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


def parse_trendhome(store: str, category: str, products: list[dict]) -> list[Item]:
    """trendhome.ge API products. old_price = `original_price` when it's above
    the price (it equals the price when there's no sale). in_stock = stock > 0;
    buyable also needs stock, since the site shows "მარაგში არ არის" at 0 (we
    infer from that label; there's no separate buy-button flag). Several
    products share a Georgian name (Christmas trees in different sizes), so
    the dimensions are added to tell them apart."""
    items = []
    for p in products:
        price = money(p.get("price"))
        original = money(p.get("original_price"))
        stock = p.get("stock")
        in_stock = None if stock is None else stock > 0
        name = ((p.get("name_i18n") or {}).get("ka") or p["name"]).strip()
        if (size := (p.get("dimensions") or "").strip()):
            name = f"{name} ({size})"
        percent = p.get("discount_percentage")
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=name,
                url=f"https://trendhome.ge/products/{p['id']}",
                category=category,
                price=price,
                old_price=original if original and price and original > price else None,
                in_stock=in_stock,
                buyable=bool(price and price > 0 and in_stock is not False),
                has_discount=None if percent is None else percent > 0,
                discount_amount=original - price if original and price and original > price else None,
                discount_percent=None if percent is None else Decimal(str(percent)),
                image_url=p.get("image") or None,
            )
        )
    return items


def comma_money(text: str | None) -> Decimal | None:
    """'1 799,00 ₾' -> 1799.00 (space thousands, comma decimals); no digits -> None."""
    digits = re.sub(r"[^\d,]", "", text or "").replace(",", ".")
    if not re.search(r"\d", digits):
        return None
    return money(digits)


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.text()).strip() if node is not None else ""


def domino_listing(html: str) -> dict:
    """Product cards on a domino.com.ge (CS-Cart) category page. Each card has
    a hidden analytics span (data-cpga-*: id, name, link, Georgian category,
    price), the crossed-out list price, the stock count and the cart button."""
    tree = LexborHTMLParser(html)
    products = []
    for card in tree.css("div.ut2-gl__item"):
        data = card.css_first("[data-cpga-pid]")
        if data is None:
            continue  # a banner or an empty grid cell
        a = data.attributes
        if not (a.get("data-cpga-pid") and a.get("data-cpga-prodname") and a.get("data-cpga-href")):
            raise ValueError("domino card without id/name/link; page layout changed?")
        stock = card.css_first(".ty-qty-in-stock")
        img = card.css_first("img")
        products.append({
            "id": a["data-cpga-pid"],
            "name": a["data-cpga-prodname"],
            "url": a["data-cpga-href"],
            "category": a.get("data-cpga-cm") or "",
            "price": a.get("data-cpga-price"),
            "old": _text(card.css_first(".ty-list-price.ty-nowrap")) or None,
            "in_stock": True if stock is not None else (False if card.css_first(".ty-qty-out-of-stock") else None),
            "cart": card.css_first(".ty-btn__add-to-cart") is not None,
            "image": (img.attributes.get("data-src") or img.attributes.get("src")) if img is not None else None,
        })
    return {"products": products, "next": tree.css_first("a.ty-pagination__next") is not None}


def parse_domino(store: str, category: str, products: list[dict]) -> list[Item]:
    """domino cards from domino_listing. old_price = the struck list price when
    it's above the price; buyable = the cart button shows and price > 0."""
    items = []
    for p in products:
        price = money(p["price"]) if p.get("price") not in (None, "") else None
        old = comma_money(p.get("old"))
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=p["name"].strip(),
                url=p["url"],
                category=category,
                price=price,
                old_price=old if old and price and old > price else None,
                in_stock=p.get("in_stock"),
                buyable=bool(p.get("cart") and price and price > 0),
                has_discount=None,
                discount_amount=None,
                discount_percent=None,
                image_url=p.get("image") or None,
            )
        )
    return items


def citadeli_listing(html: str, page: int) -> dict:
    """Product cards on citadeli.com's /ka/products?page=N. A card has the
    price (`span.price`), the crossed-out one (`span.old_price`, in either
    order), "out of stock" / "order only" notes, and its Georgian category
    breadcrumb (leaf first)."""
    tree = LexborHTMLParser(html)
    products = []
    for card in tree.css("div.product_item"):
        link = card.css_first("div.product_info h2 a")
        cart = card.css_first("[data-id]")
        if link is None or cart is None:
            raise ValueError("citadeli card without link/id; page layout changed?")
        box = card.css_first("div.pr_right div.product_price") or card.css_first("div.product_price")
        img = card.css_first("img")
        cats = card.css_first("ul.cat li")
        products.append({
            "id": cart.attributes["data-id"],
            "name": _text(link),
            "url": link.attributes.get("href"),
            "categories": [_text(a) for a in cats.css("a")] if cats is not None else [],
            "price": _text(box.css_first("span.price")) if box is not None else "",
            "old": _text(box.css_first("span.old_price")) if box is not None else "",
            "out_of_stock": box is not None and box.css_first(".out_of_stock") is not None,
            "image": img.attributes.get("src") if img is not None else None,
        })
    has_next = any(f"page={page + 1}" in (a.attributes.get("href") or "") for a in tree.css("a[href]"))
    return {"products": products, "next": has_next}


def parse_citadeli(store: str, category: str, products: list[dict]) -> list[Item]:
    """citadeli cards from citadeli_listing. An "order only" card has no
    price: kept with price None and not buyable."""
    items = []
    for p in products:
        price = pcshop_money(p.get("price"))
        old = pcshop_money(p.get("old"))
        in_stock = not p.get("out_of_stock")
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=p["name"],
                url=p["url"],
                category=category,
                price=price,
                old_price=old if old and price and old > price else None,
                in_stock=in_stock,
                buyable=bool(price and price > 0 and in_stock),
                has_discount=None,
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


def _woo_money(prices: dict, key: str) -> Decimal | None:
    """WooCommerce Store API amounts are strings in minor units ("35000" = 350.00)."""
    raw = prices.get(key)
    if raw in (None, ""):
        return None
    return money(Decimal(raw) / (10 ** int(prices.get("currency_minor_unit", 2))))


def woo_categories(p: dict) -> list[str]:
    """A product's category names, from either moto listing shape."""
    if "prices" in p:
        return [html.unescape(c.get("name", "")) for c in p.get("categories") or []]
    return [*(p.get("m") or []), *(p.get("c") or [])]


def parse_woo(store: str, category: str, products: list[dict]) -> list[Item]:
    """WooCommerce Store API products (dreamride, husky, scootscoot's bikes),
    plus scootscoot's own equipment items (/wp-json/ss/v1/items: t, u, p, s, o).
    Woo: price = `price` (the lowest variation's for a variable product);
    old_price = `regular_price` when above it; in_stock = is_in_stock;
    buyable = is_purchasable and in stock and price > 0.
    Scootscoot items, read the way its own page script reads them: a sale `s`
    below `p` is the price with `p` struck; else `o` above `p` is struck. They
    carry no stock flag, so in_stock = NULL."""
    items = []
    for p in products:
        if "prices" in p:
            pr = p["prices"]
            price, regular = _woo_money(pr, "price"), _woo_money(pr, "regular_price")
            if not price and not p.get("is_purchasable"):
                price = regular = None  # no price shown ("price on request"), like citadeli's order-only
            old = regular if regular and price and regular > price else None
            in_stock = p.get("is_in_stock")
            buyable = bool(p.get("is_purchasable") and in_stock and price and price > 0)
            name, url = html.unescape(p.get("name") or ""), p.get("permalink")
            image = ((p.get("images") or [{}])[0] or {}).get("src")
            on_sale = p.get("on_sale")
        else:
            base, sale, struck = money(p.get("p")), money(p.get("s")), money(p.get("o"))
            if sale and base and 0 < sale < base:
                price, old = sale, base
            else:
                price, old = base, struck if struck and base and struck > base else None
            in_stock, buyable = None, bool(price and price > 0)
            name, url, image, on_sale = html.unescape(p.get("t") or ""), p.get("u"), p.get("img"), old is not None
        items.append(
            Item(
                store=store,
                store_product_id=str(p["id"]),
                name=name.strip(),
                url=url,
                category=category,
                price=price,
                old_price=old,
                in_stock=in_stock,
                buyable=buyable,
                has_discount=on_sale,
                discount_amount=old - price if old and price else None,
                discount_percent=None,
                image_url=image or None,
            )
        )
    return items


def rbola_listing(html_text: str, page: int) -> dict:
    """rbola.ge (Storera) listing page: cards in #scrollproducts. The product
    key is its link path (/products/<number or Georgian slug>); the struck
    price is the line-through span, the last lari amount is the price. Cards
    show no stock. next = a ?page=<page+1> link."""
    tree = LexborHTMLParser(html_text)
    products = []
    for card in tree.css("#scrollproducts > div"):
        link = card.css_first('a[href^="/products/"]')
        title = card.css_first("h5.card-title")
        if not link or not title:
            continue
        key = link.attributes["href"].split("/products/", 1)[1].strip("/")
        amounts = [s for s in card.css("div.text-center span") if s.css_first("i.icon-ia-lari-d")]
        struck = [s for s in amounts if "line-through" in (s.attributes.get("style") or "")]
        plain = [s for s in amounts if s not in struck]
        image = re.search(r"url\(([^)]+)\)", link.attributes.get("style") or "")
        products.append({
            "id": key,
            "name": _text(title),
            "url": f"https://rbola.ge/products/{key}",
            "price": _text(plain[-1]) if plain else None,
            "old": _text(struck[0]) if struck else None,
            "image": f"https://rbola.ge{image.group(1)}" if image and image.group(1).startswith("/") else None,
        })
    return {"products": products, "next": f"page={page + 1}" in html_text}


def parse_rbola(store: str, category: str, products: list[dict]) -> list[Item]:
    """rbola.ge and pitstopmoto.ge cards ({id, name, url, price, old, image}):
    no stock shown → in_stock NULL; buyable = price > 0."""
    items = []
    for p in products:
        price = pcshop_money(p.get("price"))
        old = pcshop_money(p.get("old"))
        old = old if old and price and old > price else None
        items.append(Item(store=store, store_product_id=p["id"], name=p["name"], url=p["url"],
                          category=category, price=price, old_price=old, in_stock=None,
                          buyable=bool(price and price > 0), has_discount=old is not None,
                          discount_amount=old - price if old else None, discount_percent=None,
                          image_url=p.get("image")))
    return items


def pitstop_listing(html_text: str) -> list[dict]:
    """pitstopmoto.ge category page cards (div.col-md-3.col-6 > .PRO). Price
    block: on sale, NPR (new) and PRA (struck) are visible (VIS) and PRP
    (regular) hidden; with no sale only PRP is visible. Product id = the
    number at the end of the photo link (/ka/product/<slug>/<id>)."""
    tree = LexborHTMLParser(html_text)
    products = []
    for card in tree.css("div.col-md-3.col-6"):
        pro = card.css_first(".PRO")
        title = card.css_first("a.PTI h3")
        if not pro or not title:
            continue
        link = next((a.attributes.get("href") or "" for a in card.css('a[href^="/ka/product/"]')
                     if re.search(r"/\d+$", a.attributes.get("href") or "")), "")
        if not link:
            continue
        price = {cls: node for cls in ("PRA", "NPR", "PRP") if (node := card.css_first(f"div.{cls}"))}
        visible = lambda cls: cls in price and "VIS" in (price[cls].attributes.get("class") or "").split()
        # A sale price of 0 is a glitch on their side (seen 2026-12-24): use the regular one.
        on_sale = visible("NPR") and bool(pcshop_money(_text(price["NPR"])))
        photo = card.css_first(".PIM")
        products.append({
            "id": link.rsplit("/", 1)[1],
            "name": _text(title),
            "url": f"https://pitstopmoto.ge{link}",
            "price": _text(price["NPR"] if on_sale else price.get("PRP")),
            "old": _text(price.get("PRA")) if on_sale and visible("PRA") else None,
            "image": f"https://pitstopmoto.ge{photo.attributes['data-hq']}" if photo and photo.attributes.get("data-hq") else None,
        })
    return products
