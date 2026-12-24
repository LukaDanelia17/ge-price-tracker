"""Whole-catalog collection: find every listing a store has, and sort each
product into one shared group so the dashboard can filter across stores.

Each store names and nests its categories its own way (Zoommer in English,
gamige in Georgian, ee/kontakt/pcshop in URL slugs), so a product's group comes
from keyword rules over its store's own category names. `sources()` yields the
listings run.py crawls after the configured CATEGORIES; a product already found
there keeps that category (the first listing a product shows up in wins).
"""

import logging
import re
from collections.abc import Callable, Iterable, Iterator
from urllib.parse import unquote

import httpx

from . import fetch
from .fetch import Throttle, get_with_retry
from .parse import NotAListing, woo_categories

log = logging.getLogger("gept")

# group key -> name on the dashboard. The first five are Phase 1's categories.
GROUPS = {
    "smartphones": "ტელეფონები",
    "laptops": "ლეპტოპები",
    "tvs": "ტელევიზორები",
    "headphones": "ყურსასმენები",
    "large_appliances": "მსხვილი ტექნიკა",
    "tablets": "ტაბლეტები",
    "wearables": "სმარტ საათები",
    "accessories": "აქსესუარები",
    "computers": "კომპიუტერები და მონიტორები",
    "peripherals": "პერიფერია და ქსელი",
    "gaming": "გეიმინგი",
    "audio": "დინამიკები და აუდიო",
    "photo_video": "ფოტო, ვიდეო, პროექტორები",
    "smart_home": "ჭკვიანი სახლი",
    "coffee_machines": "ყავის აპარატები",
    "small_appliances": "წვრილი ტექნიკა",
    "climate": "გათბობა და გაგრილება",
    "personal_care": "თავის მოვლა",
    "diy": "მშენებლობა და რემონტი",
    "home": "სახლი, ავეჯი, ბაღი",
    "helmets": "მოტო ჩაფხუტები",
    "moto_gear": "მოტო ეკიპირება და ნაწილები",
    "hobby": "ჰობი და ტრანსპორტი",
    "other": "სხვა",
}


def _w(word: str) -> str:
    """A word on its own inside a slug or name ("tv" in "tv-c73t", not in "tvs")."""
    return rf"(?:^|[\s/_-]){word}(?:$|[\s/_-])"


# (group, pattern), first match wins, so the specific comes before the general:
# "phone case" is an accessory before it's a phone, a gaming headset is
# headphones, "TV table" is furniture. Words are English, Georgian, and the
# Latin transliterations ee and kontakt use in their URLs.
_RULES = [
    # Console accessories and gaming chairs are gaming gear, not "accessories" (Zoommer:
    # "PlayStation-ის აქსესუარები", the G923 wheel; "Gaming აქსესუარები / სავარძლები").
    ("gaming", r"playstation|xbox|nintendo|კონსოლ|კონტროლერ|gaming აქსესუარ"),
    ("accessories", r"qeis|keis|-case|ქეის|გარსაცმ|screen-protector|ekranis-dam|ეკრანის დამც|stilus|stylus|სტილუს"
                    r"|power-?bank|portatuli-damteni|პორტატული დამტ|charger|damten|დამტენ|kabel(?!iani)|cable|კაბელ"
                    r"|(?<!graphics-)adapter|ადაპტერ|sadgam|notebook-options|airtag|memory-card|mekhsierebis-barat|flash|flesh|ფლეშ|card-reader"
                    r"|tsamkitkhvel|sakid|mount|charcho|frame|tv-box|tv-boqsi|android-mini-pc|element|batter"
                    r"|ბატარე|stabilizat|სტაბილიზ|tripod|shtativ|შტატივ|chanta|" + _w("bag") + r"|bags|suitcase"
                    r"|chemodan|manqanis|mankanis|avtomobil|car-|smart-saatis-aqsesuar|smart-watch-accessor"
                    r"|yursasmenis|headphone-accessor|planshetis-aksesuar|tablet-accessor|e-book-accessor"
                    r"|notebook-accessor|projector-accessor|dronis-aqsesuar|drone-accessor|insta360-is-aqsesuar"
                    r"|insta360-accessor|dji-osmo-s-aqsesuar|dji-osmo-accessor|gps-trekeris-aqsesuar"
                    r"|gps-tracker-accessor|mikrofonis-aqsesuar|microphone-accessor|televizoris-aqsesuar"
                    r"|mobiluris-aksesuar|smartphone-accessor|monitor-accessor|camera-cases|power-station"
                    r"|eleqtrosadgur|elektro-sadgur|ელექტროსადგურ|აქსესუარ|ჩასადებ|საკიდ|სამაგრ|კონექტორ|სელფი|selfie|ჯოხ"
                    r"|დამცავ|ჩანთ|სამაჯურ|თავაკ|სადგამ|ელემენტ|მეხსიერების ბარათ|დამაგრძელებ|მონიტორის საწმენდ"
                    r"|tv box|tv stick|ვლოგ|ორგანაიზერ"),
    # Before computers ("baby monitor") and personal care ("baby scale").
    ("home", r"bavshv|baby|dzidza|child|sterilizat|breast|satsvel|botlis|bottle-warmer|sakvebis-mosamzad"
             r"|aspirator|chvilis|dedebistvis|ბავშვ|" + _w("pet") + r"|pet-|" + _w("dog") + r"|dog-|katis|cat-"
             r"|dzaghl|tskhovel|grooming|gazon|lawn|baghis|garden|fotleb|leaf|hedge|cockhal|balakh|kherkh"
             r"|" + _w("saw") + r"|-saw|khelsatsy|" + _w("tools") + r"|pool|auzis|tsnevit|ბაღ|ძიძა|შინაური ცხოველ|გაზონ"
             r"|ხელსაწყო|სახრახნის|ბურღ"),
    # Words from product names, which decide only when none of the store's category
    # names matched: ee files some products under a promo category alone ("ონლაინ
    # ექსკლუზივი", "ციფრული ტექნიკა (აუთლეტი)"). Before computers ("Thermal Mug").
    # trendhome.ge's own categories (English): all home goods.
    ("home", r"^(decoration|furniture|tableware|new year|christmas decorations)$"),
    ("home", r"\bmugs?\b|\bthermos\b|თერმოს|towel|blanket|napkin|tablecloth|table runner|mirror(?!less)|strainer"
             r"|peeler|კატის|ძაღლის|სააბაზანო|საპნის|კალათ"),
    ("personal_care", r"skin treatment|cosmetic|toothbrush|zubni|nasal care|" + _w("face")),
    ("accessories", r"phone holder|neck holder"),
    ("small_appliances", r"ice maker|drink maker|filterbag|frozen drink|ice cream"),
    ("laptops", r"zenbook|\bxps 1\d|extensa"),
    ("computers", r"\bimac\b"),
    ("photo_video", r"dji pocket|osmo pocket"),
    ("tvs", r"^samsung qe\d"),
    ("headphones", r"yursasmen|qursasmen|headphone|headset|earphone|" + _w("buds") + r"|airpods|ყურსასმენ"),
    ("gaming", r"ps5|ps-disk|playstation|fleisteishen|xbox|iqsboqsi|nintendo|joist|joyst|ჯოისტიკ|wheel|sache"
               r"|satamasho-konsol|სათამაშო კონსოლ|საჭე|კონსოლ|სარბოლო|" + _w("vr")),
    ("computers", r"personaluri-kompiuter|desktop|all-in-one|mini-pc|monoblok|monitor|" + _w("cpu") +
                  r"|(?<!food-)processor|motherboard|graphics|videobarat|" + _w("ram") + r"|memory|" + _w("ssd") +
                  r"|" + _w("hdd") + r"|myari-disk|case-fan|power-suppl|quler|cooler|thermal|server|storage"
                  r"|optical-drive|rgb-controller|lan-card|internal-cable|pc-hardware|კომპიუტერ|მონიტორ(?!ინგ)"),
    ("laptops", r"noutbuq|notebook|leptop|laptop|macbook|maqbuq|netbook|ნოუთბუქ|ლეპტოპ"),
    ("tablets", r"planshet|tablet|tabeb|ipad|e-?book|ტაბლეტ|პლანშეტ"),
    ("wearables", r"smart-?saat|smart-?watch|smartwatch|" + _w("saat") + r"|watch|fit-tracker|trekeri|tracker"
                  r"|satvale|smart-glasses|საათ|სმარტ სათვალ|ტრეკერ"),
    ("smartphones", r"mobil|smartphone|ghilakiani|ტელეფონ|სმარტფონ|მობილურ"),
    ("gaming", r"gaming|geim|" + _w("game") + r"|games|გეიმ|nitro-blaze"),
    ("small_appliances", r"vacuum|mtversasrut|მტვერსასრუტ"),
    ("smart_home", r"chkvian|smart-(?:bulb|light|plug|switch|sensor|camera|speaker|home|video-doorbell)"
                   r"|usafrtkhoebis|usaphrtkhoebis|security|doorbell|ჭკვიანი|ასისტენტ|სენსორ|სმარტ მოწყობილობ|სმარტ განათ"
                   r"|ჩამრთველ|მზის პანელ"),
    ("climate", r"kondicion|konditsion|air-condition|gamatbob|heater|gatbob|boiler|ventilat|" + _w("fan") +
                r"|fans|gagril|haeris|air-purif|humidif|damatenian|dehumid|tenis|pirsakhocis-sashrob|towel-dr"
                r"|water-heater|gamackhel|gamatskhel|radiator|klimat|კონდიციონერ|გამათბობ|ვენტილატორ|გათბობ"
                r"|ჰაერის|გამაცხელ|კლიმატ"),
    ("personal_care", r"kbilis|toothbrush|jagris|epilat|savarckhel|airbrush|tmis|(?<!c)hair|" + _w("feni") +
                      r"|scale|sastsor|tsversapars|shaver|trimer|trimmer|kosmetik|beauty|nighab|" + _w("mask") +
                      r"|higien|irigator|frchkhil|janmrtel|inhalat|masazh|massag|termometr|tonometr|kanis"
                      r"|silamaze|personal-care|თმის|სილამაზ|ჯანმრთელ|საპარს|ეპილატ|თავის მოვლ|პირადი მოვლ"),
    # Small appliances whose names would read as large ones ("mini oven").
    ("small_appliances", r"mikrotalghur|microwave|mini-ghumel|mini-oven|eleqtro-ghumel|khilis-sashrob"
                         r"|khelis-sashrob|hand-dryer|multi-?sakharsh|samzareulos-sastsor|tsvril|მიკროტალღ|მტვერსასრუტ|ორთქლ"
                         r"|საწმენდ|უთო|ჩაიდან|ყავის|ბლენდერ|აეროგრილ|ტოსტერ|სამზარეულო|დასუფთავება"
                         r"|ტანსაცმლის მოვლ"),
    ("home", r"aveji|furniture|magida|table|skami|chair|savardz|armchair|divan|sofa|karada|wardrobe|komod"
             r"|dresser|tumbo|night-stand|matras|mattress|satsol|" + _w("bed") + r"|pufi|pouf|bench|konsol"
             r"|console|desau|sideboard|shirma|divider|khalicha|" + _w("rug") + r"|sabani|duvet|balish|pillow"
             r"|pled|blanket|pirsakhoc|towel|sufra|abazan|bathroom|samzareulo-c|samreckhao|laundry|sagarderobe"
             r"|makiazh|vanity|shezlong|sun-bed|sanat|lamp|natur|tafa|" + _w("pan") + r"|qvab|kvab|" + _w("pot") +
             r"|" + _w("dana") + r"|danebi|knife|chiq|glasses-cups|" + _w("cups") + r"|mug|kovz|spoon|spatula"
             r"|ghvin|wine|bostneul|vegetable|konteiner|container|botl|bottle|doqi|jug|termos|sachrel|cutting"
             r"|tavsakhur|lids|taphe|churchel|qimia|chemical|cleaning-product|jokhi|" + _w("mop") +
             r"|organaizer|organizer|sareckhis-sashrob|tsylis-filtr|water-filter|ავეჯ|ჭურჭ|ტექსტილ|სახლის მოვლ|მაგიდ"
             r"|განათება|არომატიზატორ"),
    ("tvs", r"televizor|" + _w("tv") + r"|ტელევიზორ|smart-board|commercial-display|interaqtiul"),
    ("audio", r"dinamik|spiker|speaker|saundbar|soundbar|audio|blutuz|home-cinema|kinoteatr|voice-recorder|khmis"
              r"|დინამიკ|აუდიო|სპიკერ|ხმის|ფირსაკრავ|აკუსტიკ"),
    ("hobby", r"skuter|scooter|velosiped|bike|bicycl|kvadrocikl|transport|lego|satamashoeb|toys|teleskop"
              r"|telescope|binocul|binokl|durbind|" + _w("hobi") + r"|სკუტერ|ველოსიპედ|სათამაშოებ|ჩაფხუტ"),
    ("peripherals", r"webcam|vebkamera|veb-kamera|web-camera|web კამერ"),
    ("photo_video", r"kamera|camera|foto|photo|video|gopro|insta360|osmo|dron|" + _w("lens") + r"|linz"
                    r"|proeqtor|proektor|projector|ekshen|ფოტო|კამერ|დრონ|პროექტორ|ვიდეო|mirrorless|dslr"),
    ("peripherals", r"klaviatur|keyboard|maus|mouse|printer|kartrij|cartridge|scanner|skaner|3d-print|webcam"
                    r"|vebkamera|veb-kamera|web-camera|mikrofon|mikrophon|microphone|presenter|router|wifi|wi-fi|wireless"
                    r"|" + _w("lan") + r"|network|ksel|qsel|switch|" + _w("hub") + r"|hubs|habi|" + _w("ups") +
                    r"|utsyveti|surge|denis|voltage|inverter|" + _w("pdu") + r"|racks|access-point|extender"
                    r"|antenna|paper|qaghald|optical|toner|consumable|cleaners|ekranis-satsmend|docking|connectivity"
                    r"|periphery|software|microsoft|programeb|power-products|კლავიატურ|მაუს|პრინტერ|როუტერ"
                    r"|პერიფერ|ქსელ|მიკროფონ|გრაფიკული ტაბ|სკანერ|dock|როუტერ"),
    ("large_appliances", r"maciv|matsiv|mskhvil|refrigerator|fridge|sareckh|saretskh|washing|washer|sashrob|dryer"
                         r"|churchlis|dishwasher|gazqur|oven|ghumel|" + _w("hob") + r"|zedapir|gamtsov|" + _w("hood") +
                         r"|chasashenebel|built-in|dispenser|მაცივარ|სარეცხ|ჭურჭლის|ღუმელ|გაზქურ|ქურა|გამწოვ"
                         r"|ჩასაშენებ|საშრობ|მსხვილი"),
    ("small_appliances", r"blender|miqser|mikser|mixer|chaidan|kettle|toster|toaster|" + _w("yav") + r"|yavis"
                         r"|qavis|coffee|aero|air-fryer|multi|gril|chop|tsvensatsur|juicer|khorc|meat|puris|bread"
                         r"|sendvich|sandwich|vafl|waffle|kverckh|egg|popkorn|popcorn|slaiser|slicer|dehidrator"
                         r"|dehydrator|ice-|yinul|nayin|slash|ortq|ortkl|steam|" + _w("uto") + r"|iron|sautoo"
                         r"|qimtsmend|spot-cleaner|shushis-satsmend|window-cleaner|sakeravi|sewing|kombaini"
                         r"|food-processor|khorts|termopot|madughara|rdzis|milk|vakuum|წვრილი|ყავ|ჩაიდან|ბლენდერ|მიქსერ"
                         r"|უთო|სამზარეულოს"),
    ("accessories", r"aqsesuar|aksesuar|accessor|აქსესუარ"),
]
RULES = [(group, re.compile(pattern)) for group, pattern in _RULES]


def classify(names: Iterable[str | None]) -> str:
    """The group for a product, from its store's category names, most specific
    first: the first name any rule matches decides, so a brand-only leaf
    ("…/monitorebi/asus") falls back to its parent ("monitorebi")."""
    for name in names:
        text = (name or "").lower()
        if text.startswith("=") and text[1:] in GROUPS:
            return text[1:]  # the store's own category already says which group ("=diy")
        for group, pattern in RULES:
            if pattern.search(text):
                return group
    return "other"


# One listing to crawl: (ref for logs, its pages, product -> its category names).
Source = tuple[str, Iterable[dict], Callable[[dict], list]]

LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")


def _locs(client: httpx.Client, throttle: Throttle, url: str) -> list[str]:
    throttle.wait()
    return [unquote(u) for u in LOC.findall(get_with_retry(client, url).text)]


def _unless_gone(store: str, ref: str, pages: Iterable[dict]) -> Iterator[dict]:
    """A category from a sitemap can be gone (404 on its first page) or now
    lead to a section page with no product list (ee: `ventilatori-c16t` →
    `/sayofackhovrebo-teqnika-c16`): skip it. Trouble after the first page is
    the fetcher's business (a listing that shrank)."""
    it = iter(pages)
    try:
        first = next(it)
    except StopIteration:
        return
    except NotAListing:
        log.warning("%s: %s is not a product listing any more, skipping", store, ref)
        return
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404:
            raise
        log.warning("%s: %s is gone (404), skipping", store, ref)
        return
    yield first
    yield from it


def sources(
    store: str, client: httpx.Client, throttle: Throttle, configured: dict[str, list],
    known: dict, errors: list[str],
) -> Iterator[Source]:
    """Every listing of `store` beyond its configured categories. Discovery
    requests share the store's throttle. Listings that fail while being found
    (kontakt reads each first page to decide) are added to `errors`."""
    refs = {str(r) for rs in configured.values() for r in rs}
    if store == "zoommer":
        # One listing: the API without CategoryId pages through everything.
        yield "all", fetch.zoommer(client, throttle, None), lambda p: [p.get("categoryName"), p.get("parentCategoryName"), p.get("name")]
    elif store == "alta_gamige":
        yield "all", fetch.gamige_alta(client, throttle, None, known), lambda p: [p.get("category"), p.get("name")]
    elif store == "ee":
        yield from _ee(client, throttle, refs)
    elif store == "kontakt":
        yield from _kontakt(client, throttle, refs, errors)
    elif store == "pcshop":
        yield from _pcshop(client, throttle, refs)
    elif store == "trendhome":
        # Its five top categories are all home goods; the leaf ("Glasses") would mislead.
        yield "all", fetch.trendhome(client, throttle), lambda p: [p.get("category"), p.get("subcategory"), p.get("name")]
    elif store == "domino":
        yield from _domino(client, throttle)
    elif store == "pitstopmoto":
        yield from _pitstop(client, throttle)
    elif store == "rbola":
        yield from _rbola(client, throttle)
    elif store in ("dreamride", "husky", "scootscoot"):
        host = f"{store}.ge"
        yield "all", fetch.woo(client, throttle, host), _moto_label
        if store == "scootscoot":
            yield "equipment", fetch.scootscoot_items(client, throttle), _moto_label
    elif store == "citadeli":
        # One listing; each card has its Georgian category breadcrumb, leaf first.
        yield "all", fetch.citadeli(client, throttle), lambda p: [_citadeli_group(p.get("categories", []))]
    else:
        raise ValueError(f"no whole-catalog source for {store}")


EE_LEAF = re.compile(r"-c(\d+)t/?$")


def ee_leaves(client: httpx.Client, throttle: Throttle) -> dict[int, list[str]]:
    """ee's product-listing categories from its sitemaps: {id: [slugs]}. ee
    lists each leaf (`-c{id}t`) under a Georgian and an English slug; the first
    is the one its menu links to."""
    leaves: dict[int, list[str]] = {}
    for sitemap in _locs(client, throttle, "https://ee.ge/sitemap.xml"):
        if "/sitemap/category/" not in sitemap:
            continue
        for url in _locs(client, throttle, sitemap):
            if m := EE_LEAF.search(url):
                slug = url.rstrip("/").rsplit("/", 1)[1]
                names = leaves.setdefault(int(m.group(1)), [])
                if slug not in names:
                    names.append(slug)
    if not leaves:
        raise RuntimeError("ee sitemaps list no categories; layout changed?")
    return leaves


def _ee(client: httpx.Client, throttle: Throttle, configured: set[str]) -> Iterator[Source]:
    leaves = ee_leaves(client, throttle)
    skip = {int(m.group(1)) for r in configured if (m := EE_LEAF.search(r))}
    log.info("ee: %d leaf categories in the sitemaps, %d configured", len(leaves), len(skip))

    def names(p: dict) -> list:
        # The product's own leaf (ee reports it), by its slugs, then its name; the
        # product's name last, for products filed under a promo category only.
        return [" ".join(leaves.get(p.get("categoryId"), [])), p.get("categoryName"), p.get("name")]

    for cid, slugs in sorted(leaves.items()):
        if cid not in skip:
            yield slugs[0], _unless_gone("ee", slugs[0], fetch.ee(client, throttle, slugs[0])), names


def _kontakt(client: httpx.Client, throttle: Throttle, configured: set[str], errors: list[str]) -> Iterator[Source]:
    """kontakt's sitemap mixes products (one path segment) and categories. A
    section page that lists products covers its subcategories (brands, sizes),
    so it's crawled as one listing; a landing page that lists none sends us to
    its children instead."""
    paths: list[str] = []
    for sub in _locs(client, throttle, "https://kontakt.ge/media/sitemap/sitemap_ge.xml"):
        paths += [u.removeprefix("https://kontakt.ge/").strip("/") for u in _locs(client, throttle, sub)]
    # robots.txt disallows /catalog/; configured categories were crawled already.
    cats = {p for p in paths if "/" in p and not p.startswith("catalog")}
    cats |= {p.split("/")[0] for p in cats}
    if not cats:
        raise RuntimeError("kontakt sitemap lists no categories; layout changed?")
    children: dict[str, list[str]] = {}
    for p in sorted(cats):
        if "/" in p:
            children.setdefault(p.rsplit("/", 1)[0], []).append(p)
    log.info("kontakt: %d categories in the sitemap", len(cats))

    def walk(path: str) -> Iterator[Source]:
        if path in configured or any(path.startswith(c + "/") for c in configured):
            return
        pages = fetch.kontakt(client, throttle, path)
        try:
            first = next(pages)
        except StopIteration:
            return
        except Exception:
            log.exception("kontakt catalog %s failed", path)
            errors.append(f"kontakt/catalog/{path}")
            return
        if first["products"]:
            parts = path.split("/")[::-1]  # leaf first
            yield path, _chain(first, pages), lambda p: parts
        else:
            for child in children.get(path, []):
                yield from walk(child)

    for top in sorted(p for p in cats if "/" not in p):
        yield from walk(top)


def _chain(first: dict, rest: Iterable[dict]) -> Iterator[dict]:
    yield first
    yield from rest


def _pcshop(client: httpx.Client, throttle: Throttle, configured: set[str]) -> Iterator[Source]:
    """pcshop's product categories from its sitemap. Each English path has a
    Georgian twin listing the same products, so only the English ones; and
    only leaves, since a parent lists its children's products again."""
    paths = {
        u.split("/product-category/", 1)[1].strip("/")
        for u in _locs(client, throttle, "https://pcshop.ge/sitemap-taxonomy-product_cat.xml")
        if "/product-category/" in u
    }
    english = {p for p in paths if re.match(r"[a-z0-9]", p)}
    if not english:
        raise RuntimeError("pcshop sitemap lists no categories; layout changed?")
    leaves = sorted(p for p in english if not any(q.startswith(p + "/") for q in english))
    log.info("pcshop: %d leaf categories in the sitemap", len(leaves))
    configured = {c.strip("/") for c in configured}
    for path in leaves:
        if path in configured or any(path.startswith(c + "/") for c in configured):
            continue
        parts = path.split("/")[::-1]
        yield path, _unless_gone("pcshop", path, fetch.pcshop(client, throttle, path)), lambda p, parts=parts: parts


DOMINO_TOP = re.compile(r'href="https://www\.domino\.com\.ge/products/([^/"]+)/"')


def _domino(client: httpx.Client, throttle: Throttle) -> Iterator[Source]:
    """domino's top categories from its homepage menu (a top category lists
    its subcategories' products, so these cover the catalog; the sitemaps are
    partly stale). Each product's group comes from its own Georgian category,
    then the top category's slug."""
    throttle.wait()
    home = get_with_retry(client, "https://www.domino.com.ge/").text
    tops = sorted({unquote(m) for m in DOMINO_TOP.findall(home)})
    if not tops:
        raise RuntimeError("domino homepage menu lists no categories; layout changed?")
    log.info("domino: %d top categories in the menu", len(tops))
    for top in tops:
        forced = _domino_group(top)
        yield top, _unless_gone("domino", top, fetch.domino(client, throttle, top)), \
            (lambda p, g=forced: [f"={g}"]) if forced else \
            (lambda p, top=top: [p.get("category"), top, p.get("name"), "=small_appliances"])


# Building-materials stores: their own top categories decide the group, since
# generic word rules misfire there ("ხმის იზოლაცია" is insulation, not audio).
# Only domino's home-appliances menu goes through the usual rules.
DOMINO_GROUPS = [
    ("diy", r"^(ხელსაწყოები|სანტექნიკა|building-materials|electrical-goods|floor-coverings|tile"
            r"|საღებავები|doors-windows)"),
    ("home", r"^(gardening|furniture|household-goods|decorative-goods|ახალი-წელი)"),
    ("hobby", r"^auto-products"),
    ("climate", r"^climatic-equipments"),
]


def _domino_group(top: str) -> str | None:
    return next((g for g, pat in DOMINO_GROUPS if re.search(pat, top)), None)


def _citadeli_group(categories: list) -> str:
    text = " ".join(categories)
    if re.search(r"გათბობ|გაგრილებ|კონდიციონ|რადიატორ|გამაცხელებ", text):
        return "=climate"
    if re.search(r"ბაღ", text):
        return "=home"
    return "=diy"


# Moto stores: helmets are what we watch most, so they get their own group;
# helmet add-ons (visors, intercoms, balaclavas, goggles) and the rest of the
# gear go to moto_gear; the bikes themselves to hobby (transport).
MOTO_BIKE = re.compile(r"motorcycle|scooter|მოტოციკლ|სკუტერ|მოპედ|ველოსიპედ|e-?bike|snowmobile|კვადროციკლ")
HELMET_ADDON = re.compile(r"ჩაფხუტის აქსესუარ|ვიზორ|visor|ინტერკომ|intercom|ბალაკლავ|ნიღ|goggle|სათვალ")
HELMET = re.compile(r"ჩაფხუტ|helmet")
GEAR = re.compile(r"აქსესუარ|ნაწილ|ეკიპირ|ტანსაცმ|ხელთათმან|ქურთუკ|საბურავ")


def _moto_label(p: dict) -> list[str]:
    cats = " | ".join(woo_categories(p)).lower()
    if HELMET_ADDON.search(cats):
        return ["=moto_gear"]
    if HELMET.search(cats) or (not cats and HELMET.search((p.get("name") or p.get("t") or "").lower())):
        return ["=helmets"]
    if MOTO_BIKE.search(cats) and not GEAR.search(cats):
        return ["=hobby"]
    return ["=moto_gear"]


RBOLA_CAT = re.compile(r'href="(?:https://(?:www\.)?rbola\.ge)?/categories/([^"/?]+)"[^>]*>(.*?)</a>', re.S)
HELMET_BRANDS = re.compile(r"^(nolan|agv|shark|shoei|arai|hjc|ls2|mt helmets|axor|ilm)$")


def _rbola_rank(name: str) -> int:
    """Crawl order, since a product keeps the first listing it shows up in:
    helmet add-ons first (so a visor never counts as a helmet), then helmet
    types, then helmet brands, then the rest."""
    n = name.lower()
    if HELMET_ADDON.search(n) or re.search(r"კომუნიკაც|საქარე", n):
        return 0
    if HELMET.search(n) or "მოდულარ" in n:
        return 1
    return 2 if HELMET_BRANDS.match(n.strip()) else 3


def _rbola(client, throttle):
    throttle.wait()
    menu = get_with_retry(client, "https://rbola.ge/categories").text
    cats: dict[str, str] = {}
    for path, label in RBOLA_CAT.findall(menu):
        text = re.sub(r"<[^>]+>|\s+", " ", label).strip()
        if text:
            cats.setdefault(unquote(path), text)
    if not cats:
        raise RuntimeError("rbola category menu is empty; layout changed?")
    log.info("rbola: %d categories in the menu", len(cats))
    for path, name in sorted(cats.items(), key=lambda kv: _rbola_rank(kv[1])):
        group = "helmets" if _rbola_rank(name) in (1, 2) else "moto_gear"
        yield name, _unless_gone("rbola", name, fetch.rbola(client, throttle, f"categories/{path}")), \
            lambda p, g=group: [f"={g}"]
    # Everything, for products filed under no menu category.
    yield "all", fetch.rbola(client, throttle, "products"), \
        lambda p: ["=helmets" if HELMET.search((p.get("name") or "").lower()) else "=moto_gear"]


PITSTOP_CAT = re.compile(r'href="(?:https://pitstopmoto\.ge)?(/ka/store/[A-Za-z0-9_&-]+_\d+(?:/+[A-Za-z0-9_&-]+_\d+)*)/?"')
PITSTOP_ADDON = re.compile(r"/(visor|balaclava|bluetooth|goggle)_\d+$", re.I)


def _pitstop(client, throttle):
    """pitstopmoto.ge: the store menu's categories, in an order that settles
    each product's group (first listing wins): helmet add-ons (visors,
    balaclavas, intercoms, goggles) → helmets → motorcycles & bicycles (their
    top page shows no cards, so their subcategories) → every other top
    category (equipment, parts & accessories, …). Gift cards are skipped."""
    throttle.wait()
    menu = get_with_retry(client, "https://pitstopmoto.ge/ka/store/equipment").text
    paths = sorted({re.sub(r"/+", "/", m) for m in PITSTOP_CAT.findall(menu)})
    if not paths:
        raise RuntimeError("pitstopmoto store menu is empty; layout changed?")
    helmets = [p for p in paths if re.search(r"/helmets_\d+$", p, re.I)]
    addons = [p for p in paths if PITSTOP_ADDON.search(p) and "/helmets_" in p.lower()]
    bikes = [p for p in paths if p.count("/") == 4 and "/motorcycle_" in p]
    tops = [p for p in paths if p.count("/") == 3 and not re.search(r"/(motorcycle|gift-ideas)_", p)]
    if not helmets:
        raise RuntimeError("pitstopmoto menu has no helmets category; layout changed?")
    log.info("pitstopmoto: %d helmet add-on, %d helmet, %d bike, %d other listings",
             len(addons), len(helmets), len(bikes), len(tops))
    for group, listing in (("moto_gear", addons), ("helmets", helmets), ("hobby", bikes), ("moto_gear", tops)):
        for path in listing:
            yield path, _unless_gone("pitstopmoto", path, fetch.pitstop(client, throttle, path)), \
                lambda p, g=group: [f"={g}"]


# Coffee machines get their own group (user's request, 2026-12-24), picked by
# product name since stores file them with kettles, accessories or promos.
# A name counts if it says it's a machine (or carries a machine model code)
# and isn't an accessory, coffee, a grinder, a manual pot or a kettle.
COFFEE_MACHINE = re.compile(
    r"ყავის (აპარატი|მანქანა)|ელექტრო ყავის მადუღარა|coff?ee? ?(machine|maker)|coffeemaker"
    r"|espresso( coffee)? (machine|maker)|capsule espresso|bean to cup|ესპრესო(ს)? აპარატ",
    re.I)
# Machines often go by brand + model line alone ("DeLonghi Magnifica Evo",
# "Nespresso Vertuo"). A line or code only counts next to a coffee brand,
# since codes like EC705 or words like Essenza also name chargers and tiles.
COFFEE_BRAND = re.compile(
    r"de.?longhi|philips|saeco|krups|\bjura\b|melitta|nivona|nespresso|siemens|bosch|smeg|\bsage\b"
    r"|breville|beko|gaggia|electrolux|tchibo|dolce gusto|russell hobbs|sencor|\beta\b|xiaomi|dreame|ardesto|franko",
    re.I)
COFFEE_LINE = re.compile(
    r"\b(ecam|exam|etam|epam|esam)\s?\d|\bec ?\d{3}\b|\bep ?\d{4}\b|\bhd ?87\d\d|\bea ?8\d\d|\bnicr ?\d"
    r"|magnifica|dinamica|eletta|rivelia|primadonna|specialista|dedica|stilosa|perfetto|lattego"
    r"|xelsis|picobaristo|granaroma|evidence|barista t|caffeo|avanza|latticia|purista|\beq\.?\s?\d"
    r"|vertuo|essenza|inissia|pixie|citiz|lattissima|creatista|genio s|piccolo xs|mini me|\becf ?\d"
    r"|bambino|barista express|\bcep ?\d|\bceg ?\d|\bfcm-?\d|\bses ?\d{4}|\be6ec\d|alicia|\bemf ?\d",
    re.I)
COFFEE_NOT_MACHINE = re.compile(
    r"\bbag\b|ჩანთ|clean|გამწმენდ|საწმენდ|tablet|ტაბლეტ|აბები|liquid|ხსნარ|container|კონტეინერ"
    r"|filterbag|ფილტრი\b|ფილტრები|water ?filter|cartridge|კარტრიჯ|decalk|descal|ნადებ|\bmug|(?<!to )\bcups?\b|ჭიქ"
    r"|glass|ლამბაქ|ფინჯან|milk (lance|frother|system)|რძის|upgrade set|beans|ground coffee|capsules"
    r"|კაფსულები|grinder|საფქვავ|kettle|ჩაიდან|toaster|ტოსტერ|stand|სადგამ|tamper|french press|პრესი"
    r"|მარცვლ|ნაწილ|სათადარიგო|\bdlsc\d",
    re.I)
# Groups a coffee machine may be filed under before this refinement.
COFFEE_FROM = {"small_appliances", "home", "accessories", "diy", "other"}


def refine(group: str, name: str | None) -> str:
    """A product's group after the name-based refinements (coffee machines)."""
    text = name or ""
    machine = COFFEE_MACHINE.search(text) or (COFFEE_BRAND.search(text) and COFFEE_LINE.search(text))
    if group in COFFEE_FROM and machine and not COFFEE_NOT_MACHINE.search(text):
        return "coffee_machines"
    return group
