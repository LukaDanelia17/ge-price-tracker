"""Collect one snapshot from the stores and save what changed.

    python -m gept.run                          # default stores, needs DATABASE_URL
    python -m gept.run --store ee --dry-run     # fetch + parse only, print counts
    python -m gept.run --store zoommer --dry-run --dump /tmp/zoommer-pages
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from . import catalog, fetch, telegram
from .config import CATEGORIES, COUNTS_FILE, DEFAULT_STORES, LAST_SUCCESS_FILE, WHOLE_CATALOG
from .parse import Item, parse_gamige, parse_kontakt, parse_citadeli, parse_domino, parse_pcshop, parse_products, parse_trendhome, parse_woo, parse_rbola
from .quality import count_issues

log = logging.getLogger("gept")
SAVE_RETRY_WAIT = 30  # seconds before the one retry of a failed save


def collect(
    store: str,
    dump: Path | None = None,
    counts: dict[str, int] | None = None,
    known: dict[str, tuple] | None = None,
) -> tuple[dict[str, Item], list[str]]:
    """Fetch every configured category of one store. Returns items keyed by
    store_product_id and a list of failed categories; fills `counts` with
    items per finished category ("store/category/ref"). `known` (alta only:
    {id: (alta link, photo)} from the DB) lets the gamige fetcher skip the
    per-product detail lookup once we have both."""
    items: dict[str, Item] = {}
    failures: list[str] = []
    throttle = fetch.new_throttle(store)
    fetcher = {"zoommer": fetch.zoommer, "ee": fetch.ee, "alta_gamige": fetch.gamige_alta, "kontakt": fetch.kontakt,
               "pcshop": fetch.pcshop, "trendhome": fetch.trendhome, "domino": fetch.domino,
               "citadeli": fetch.citadeli, "dreamride": fetch.woo, "husky": fetch.woo,
               "scootscoot": fetch.woo, "rbola": fetch.rbola, "pitstopmoto": fetch.pitstop}[store]
    parse = {"alta_gamige": parse_gamige, "kontakt": parse_kontakt, "pcshop": parse_pcshop,
             "trendhome": parse_trendhome, "domino": parse_domino, "citadeli": parse_citadeli,
             "dreamride": parse_woo, "husky": parse_woo, "scootscoot": parse_woo, "rbola": parse_rbola, "pitstopmoto": parse_rbola}.get(store, parse_products)

    def take(category: str | None, ref, pages: Iterable[dict], label: Callable[[dict], str] | None = None) -> int:
        """Add one listing's products to `items` (the first listing a product
        shows up in wins) and return how many it listed. category=None: each
        product's group comes from catalog.classify(label(product))."""
        seen: set[str] = set()
        reported = None
        try:
            for n, page in enumerate(pages, start=1):
                if dump:
                    dump.mkdir(parents=True, exist_ok=True)
                    name = re.sub(r"[^\w.-]", "_", str(ref))
                    (dump / f"{name}_page{n}.json").write_text(json.dumps(page, ensure_ascii=False))
                reported = page.get("productsCount")
                raw = page.get("products") or []
                parsed = parse(store, category or "", raw)
                if category is None:
                    group = {str(p["id"]): catalog.classify(label(p)) for p in raw}
                    parsed = [replace(i, category=catalog.refine(group[i.store_product_id], i.name)) for i in parsed]
                page_ids = {i.store_product_id for i in parsed}
                if n > 1 and page_ids and page_ids <= seen:
                    raise RuntimeError(f"page {n} only repeats earlier products; pagination is broken")
                for item in parsed:
                    items.setdefault(item.store_product_id, item)
                seen |= page_ids
        except Exception as e:
            e.add_note(f"after {len(seen)} items")
            raise
        if reported is not None and len(seen) != reported:
            log.warning(
                "%s %s %s: %d unique items but productsCount=%d (catalogue changed mid-run?)",
                store, category or "catalog", ref, len(seen), reported,
            )
        return len(seen)

    with ExitStack() as stack:
        client = stack.enter_context(fetch.http_client())
        if store == "alta_gamige":
            pages_for = lambda ref: fetcher(client, throttle, ref, known or {})  # noqa: E731
        else:
            pages_for = lambda ref: fetcher(client, throttle, ref)  # noqa: E731

        for category, refs in CATEGORIES[store].items():
            for ref in refs:
                try:
                    n = take(category, ref, pages_for(ref))
                except Exception:
                    log.exception("%s %s %s failed", store, category, ref)
                    failures.append(f"{store}/{category}/{ref}")
                    continue
                log.info("%s %s %s: %d items", store, category, ref, n)
                if not n:
                    # A configured category that lists nothing means a moved
                    # category or a broken parser, never a normal run.
                    log.error("%s %s %s: 0 items", store, category, ref)
                    failures.append(f"{store}/{category}/{ref}")
                    continue
                if counts is not None:
                    counts[f"{store}/{category}/{ref}"] = n

        if store in WHOLE_CATALOG:
            # Everything else the store lists. Categories found at run time may
            # be empty, so 0 items there is normal; a listing that errors still
            # fails the run, like a configured one.
            before, listings, catalog_failures = len(items), 0, []
            try:
                for ref, pages, label in catalog.sources(
                    store, client, throttle, CATEGORIES[store], known or {}, catalog_failures
                ):
                    try:
                        take(None, ref, pages, label)
                        listings += 1
                    except Exception:
                        log.exception("%s catalog %s failed", store, ref)
                        catalog_failures.append(f"{store}/catalog/{ref}")
            except Exception:
                log.exception("%s: finding the catalog's categories failed", store)
                catalog_failures.append(f"{store}/catalog")
            log.info("%s catalog: %d more items from %d listings", store, len(items) - before, listings)
            failures += catalog_failures
            if counts is not None and not catalog_failures:
                for group, n in Counter(i.category for i in items.values()).items():
                    counts[f"{store}/group/{group}"] = n
    return items, failures


def load_counts() -> dict[str, int]:
    try:
        return json.loads(COUNTS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_counts(counts: dict[str, int]) -> None:
    COUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    COUNTS_FILE.write_text(json.dumps(counts, indent=1, sort_keys=True))


def report(issues: list[str], totals: dict[str, tuple[int, int]]) -> None:
    """One Telegram message per run: the issues, or a short summary that also
    shows the scheduled runs are still happening (TELEGRAM_SUMMARY=0 to skip)."""
    summary = ", ".join(f"{s} {n} products / {added} changes" for s, (n, added) in totals.items())
    if issues:
        telegram.send(f"⚠️ ge-price-tracker: {len(issues)} issue(s)\n" + "\n".join(issues) + f"\n\n{summary}")
    elif os.environ.get("TELEGRAM_SUMMARY", "1") != "0":
        telegram.send(f"✅ ge-price-tracker: {summary}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--store", action="append", choices=list(CATEGORIES), help=f"repeatable; default {', '.join(DEFAULT_STORES)}"
    )
    ap.add_argument("--dry-run", action="store_true", help="don't touch the database")
    ap.add_argument("--dump", type=Path, help="write raw listing pages here (for fixtures)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    url = None
    if not args.dry_run:
        from . import db

        url = os.environ.get("DATABASE_URL")
        if not url:
            ap.error("DATABASE_URL is not set (or use --dry-run)")
        with db.connect(url) as conn:
            db.ensure_schema(conn)

    observed_at = datetime.now(timezone.utc)

    def crawl(store: str) -> tuple:
        known = None
        if store == "alta_gamige" and url is not None:
            with db.connect(url) as conn:
                rows = conn.execute(
                    "select store_product_id, url, image_url from products where store = %s", (store,)
                ).fetchall()
            known = {pid: (u if u.startswith("https://alta.ge/") else None, img) for pid, u, img in rows}
            log.info("alta_gamige: %d products with both alta link and photo; looking up the rest",
                     sum(bool(a and b) for a, b in known.values()))
        store_counts: dict[str, int] = {}
        items, failures = collect(store, args.dump, store_counts, known)
        values = items.values()
        log.info(
            "%s: %d unique items, in_stock true/false/unknown %d/%d/%d, %d buyable, %d with old_price",
            store, len(items),
            sum(i.in_stock is True for i in values), sum(i.in_stock is False for i in values),
            sum(i.in_stock is None for i in values),
            sum(i.buyable for i in values), sum(i.old_price is not None for i in values),
        )
        saved = None
        if url is not None:
            # Connect per save: a connection left idle through a 10+ minute
            # crawl doesn't survive network blips or pooler idle timeouts. A
            # save is one transaction, so one retry on a fresh connection is
            # safe; it covers a dropped connection or a one-off statement timeout.
            for attempt in (1, 2):
                try:
                    with db.connect(url) as conn:
                        saved = db.save(conn, store, list(items.values()), observed_at)
                    log.info("%s: %d price_changes rows added", store, saved.added)
                    break
                except Exception:
                    if attempt == 1:
                        log.warning("%s: saving failed, retrying in %ds on a new connection",
                                    store, SAVE_RETRY_WAIT, exc_info=True)
                        time.sleep(SAVE_RETRY_WAIT)
                        continue
                    log.exception("%s: saving failed", store)
                    failures = failures + [f"{store}/save"]
        return items, failures, store_counts, saved

    # Stores are separate sites, each with its own throttle, so crawl them at
    # the same time: the run takes as long as the slowest store (ee, with its
    # 5 s crawl delay) instead of the sum of all of them.
    stores = args.store or DEFAULT_STORES
    with ThreadPoolExecutor(max_workers=len(stores)) as pool:
        results = list(pool.map(crawl, stores))

    all_failures: list[str] = []
    counts: dict[str, int] = {}
    price_flags: list[str] = []
    totals: dict[str, tuple[int, int]] = {}
    for store, (items, failures, store_counts, saved) in zip(stores, results):
        all_failures += failures
        counts |= store_counts
        if saved is not None:
            price_flags += saved.price_issues
            totals[store] = (len(items), saved.added)

    if url is not None:
        previous = load_counts()
        issues = [f"failed: {f}" for f in all_failures] + count_issues(previous, counts) + price_flags
        for line in issues:
            log.warning("quality: %s", line)
        save_counts(previous | counts)
        report(issues, totals)
        if totals and not all_failures:  # a partial run leaves the slot open for a retry
            LAST_SUCCESS_FILE.write_text(datetime.now(timezone.utc).isoformat())

    if all_failures:
        log.error("failed categories: %s", ", ".join(all_failures))
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        message = f"{type(e).__name__}: {e}"
        if os.environ.get("DATABASE_URL"):
            message = message.replace(os.environ["DATABASE_URL"], "<DATABASE_URL>")
        telegram.send(f"❌ ge-price-tracker crashed: {message[:500]}")
        raise
