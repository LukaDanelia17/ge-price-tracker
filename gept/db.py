"""Postgres storage: upsert products, insert price_changes only on change."""

from datetime import datetime
from importlib.resources import files
from typing import NamedTuple

import psycopg

from .parse import Item
from .quality import price_issues


class Saved(NamedTuple):
    added: int  # rows added to price_changes
    price_issues: list[str]


# A connection that dies silently (the laptop slept, the network changed) would
# otherwise leave a save waiting forever: on 2026-12-08 one hung for 4 hours and
# blocked the next scheduled run. Time out the connect, and let TCP keepalives
# and tcp_user_timeout notice a dead peer within about a minute.
CONNECT_OPTIONS = {
    "connect_timeout": 20,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60_000,  # ms
}


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, **CONNECT_OPTIONS)


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(files("gept").joinpath("schema.sql").read_text())
    conn.commit()


def changed_items(latest: dict[str, tuple], items: list[Item]) -> list[Item]:
    """Items whose Item.state() differs from the latest stored state, keyed by
    store_product_id. New products always count as changed."""
    return [i for i in items if latest.get(i.store_product_id) != i.state()]


def save(conn: psycopg.Connection, store: str, items: list[Item], observed_at: datetime) -> Saved:
    """Save one store's snapshot in a single transaction."""
    if not items:
        return Saved(0, [])
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            insert into products (store, store_product_id, name, url, category, first_seen, last_seen, image_url)
            select %(store)s, t.pid, t.name, t.url, t.category, %(ts)s, %(ts)s, t.image_url
            from unnest(%(pids)s::text[], %(names)s::text[], %(urls)s::text[], %(cats)s::text[], %(images)s::text[])
                 as t(pid, name, url, category, image_url)
            on conflict (store, store_product_id) do update
                set name = excluded.name, url = excluded.url, last_seen = excluded.last_seen,
                    category = excluded.category,  -- group rules (gept/catalog.py) can improve
                    image_url = coalesce(excluded.image_url, products.image_url)
            returning store_product_id, id
            """,
            {
                "store": store,
                "ts": observed_at,
                "pids": [i.store_product_id for i in items],
                "names": [i.name for i in items],
                "urls": [i.url for i in items],
                "cats": [i.category for i in items],
                "images": [i.image_url for i in items],
            },
        )
        ids = dict(cur.fetchall())

        cur.execute(
            """
            select distinct on (p.store_product_id)
                   p.store_product_id, c.price, c.old_price, c.in_stock, c.buyable
            from price_changes c join products p on p.id = c.product_id
            where c.product_id = any(%s)
            order by p.store_product_id, c.observed_at desc, c.id desc
            """,
            (list(ids.values()),),
        )
        latest = {row[0]: tuple(row[1:]) for row in cur.fetchall()}

        changes = changed_items(latest, items)
        cur.executemany(
            """
            insert into price_changes (product_id, observed_at, price, old_price, in_stock, buyable,
                                       has_discount, discount_amount, discount_percent)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    ids[i.store_product_id], observed_at, i.price, i.old_price, i.in_stock, i.buyable,
                    i.has_discount, i.discount_amount, i.discount_percent,
                )
                for i in changes
            ],
        )
        cur.execute(
            "insert into runs (store, observed_at, items) values (%s, %s, %s) on conflict do nothing",
            (store, observed_at, len(items)),
        )
    return Saved(len(changes), price_issues(latest, changes))
