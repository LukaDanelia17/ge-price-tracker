"""Stores, categories and politeness settings. IDs come from DISCOVERY.md."""

from pathlib import Path

# Item counts per category from the last real run, for the drop check.
COUNTS_FILE = Path(__file__).resolve().parent.parent / "logs" / "category_counts.json"

# When the last run with no failed category finished, and when crawl.sh last
# started one; together they decide whether a crawl is due.
LAST_SUCCESS_FILE = COUNTS_FILE.parent / "last_success"
LAST_ATTEMPT_FILE = COUNTS_FILE.parent / "last_attempt"

# Scheduled crawl times, Tbilisi hours. A run missed at one of these (Mac off,
# asleep or offline) is caught up by the next hourly check.
SLOTS = (8, 20)

USER_AGENT = "ge-price-tracker/0.1 (price-history research)"

# Seconds between requests to the same store. ee.ge's robots.txt asks for 5.
DELAY = {"zoommer": 1.0, "ee": 5.0, "alta_gamige": 1.0, "kontakt": 1.0, "pcshop": 1.0, "trendhome": 1.0, "domino": 1.0, "citadeli": 1.0,
         "dreamride": 1.0, "husky": 1.0, "scootscoot": 1.0, "rbola": 1.0, "pitstopmoto": 2.0}

# Stores a plain `python -m gept.run` collects. alta.ge blocks automated access
# behind Cloudflare, so its prices come second-hand from gamige.com's open
# comparison API under the store id "alta_gamige" (never a direct observation).
# See DISCOVERY.md.
DEFAULT_STORES = ["zoommer", "ee", "alta_gamige", "kontakt", "pcshop", "trendhome", "domino", "citadeli",
                  "dreamride", "husky", "scootscoot", "rbola"]
# pitstopmoto answered 429 after ~200 requests at 1 req/s and then 403 to
# everything (2026-12-24): out of the schedule until it lets us in again;
# `--store pitstopmoto` still runs it by hand (2 s between requests).

# Hard stop so a pagination bug can't hammer a store. Whole-catalog listings
# are long (Zoommer ~222 pages of 28, gamige's alta ~197 of 20 in Dec 2026).
MAX_PAGES = 400

# Stores whose whole catalog is collected: after the CATEGORIES below, every
# other product the store lists, sorted into a shared group by gept.catalog.
WHOLE_CATALOG = {"zoommer", "ee", "alta_gamige", "kontakt", "pcshop", "trendhome", "domino", "citadeli",
                 "dreamride", "husky", "scootscoot", "rbola", "pitstopmoto"}

# zoommer: numeric CategoryId for the Products API.
# ee: leaf category slug (only "-c{id}t" pages list products).
# alta_gamige: gamige.com's own Georgian category name (its ?category= filter).
# kontakt: category path on kontakt.ge (leaf categories only).
# pcshop: path under pcshop.ge/product-category/ (a parent lists its children's products).
# A product listed under several categories is kept once, under the first one.
# Every entry must list at least one product, or the run fails.
CATEGORIES: dict[str, dict[str, list]] = {
    "zoommer": {
        "smartphones": [855],
        "laptops": [531],
        "tvs": [505],
        "headphones": [533],
        # Zoommer doesn't sell large appliances.
    },
    "alta_gamige": {
        "smartphones": ["ტელეფონები"],
        "laptops": ["ლეპტოპები"],
        "tvs": ["ტელევიზორები"],
        "headphones": ["ყურსასმენები"],
        "large_appliances": ["მსხვილი ტექნიკა"],
    },
    "kontakt": {
        "smartphones": ["mobilurebi-da-aksesuarebi/mobiluri-telefonebi"],
        "laptops": ["kompiuteruli-teknika/leptopebi"],
        "tvs": ["televizorebi/televizorebi"],
        # The headphones section's leaves, minus yursasmenis-qeisebi (cases).
        "headphones": [
            "mobilurebi-da-aksesuarebi/qursasmenebi/tws-yursasmenebi",
            "mobilurebi-da-aksesuarebi/qursasmenebi/usadeno-qursasmenebi",
            "mobilurebi-da-aksesuarebi/qursasmenebi/kabeliani-qursasmenebi",
            "mobilurebi-da-aksesuarebi/qursasmenebi/gaming-qursasmenebi",
        ],
        # fridge, washer, dryer, dishwasher, gas cooker, built-in oven, hob
        "large_appliances": [
            "saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/matsivrebi",
            "saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/saretskhi-mankanebi",
            "saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/sashrobi-mankanebi",
            "saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/churchlis-sareckhi-manqana",
            "saqophatskhovrebo-teknika/mskhvili-saqophatskhovrebo-teknika/gazqura",
            "saqophatskhovrebo-teknika/chasashenebeli-teknika/chasashenebeli-ghumeli",
            "saqophatskhovrebo-teknika/chasashenebeli-teknika/gazquris-zedapiri",
        ],
    },
    "pcshop": {
        "smartphones": ["smartphones-tablets/smartphones"],
        "laptops": ["notebooks"],  # parent: covers all 7 notebook subcategories
        "tvs": ["tv-accessories/tv"],
        "headphones": ["accessories/headphones"],
        # pcshop doesn't sell large appliances.
    },
    "ee": {
        "smartphones": ["mobiluri-telefoni-c377t"],
        "laptops": ["noutbuqebi-c58t"],
        "tvs": ["televizori-c73t"],
        # The "ყურსასმენები" section (yursasmenebi-c15s/t) lists no products
        # itself; per ee's mega-menu its product leaves are these three
        # (the fourth child, c126t, is headphone accessories).
        "headphones": ["headphones-c134t", "buds-c127t", "earphones-c131t"],
        "large_appliances": [
            "macivari-c300t",
            "sareckhi-manqana-c77t",
            "sareckhis-manqana-sashrobit-c78t",  # renamed by ee on 2026-11-02
            "sashrobi-c50t",
            "churchlis-sareckhi-manqana-c45t",
            "gazqura-c59t",
            "gazquris-zedapiri-c53t",
            "chasashenebeli-eleqtro-ghumeli-c52t",
        ],
    },
    # trendhome.ge (added 2026-12-24) sells home decor, furniture, tableware and
    # New Year goods, none of the Phase 1 five: its whole catalog (one ~160-product
    # listing) comes from the catalog pass.
    "trendhome": {},
    # domino.com.ge and citadeli.com (added 2026-12-24): building materials, tools,
    # plumbing, garden, some appliances. Whole catalog only: domino by its top
    # menu categories, citadeli as one listing.
    "domino": {},
    "citadeli": {},
    # Moto gear (added 2026-12-24): dreamride.ge, husky.ge (WooCommerce Store API)
    # and scootscoot.ge (Store API for bikes + its own equipment JSON). Whole
    # stores; helmets get their own group (catalog._moto_group).
    "dreamride": {},
    "husky": {},
    "scootscoot": {},
    # rbola.ge: robots.txt disallows us; collected by the user's decision (2026-12-24).
    "rbola": {},
    # pitstopmoto.ge: robots.txt disallows ?p= paging; collected by the user's decision (2026-12-24).
    "pitstopmoto": {},
}
