import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import i18n
from app.database import repo
from app.database.db import Database
from app.parsers import platforms
from app.parsers.handlers import game_deals
from app.services.feed_updater import FeedUpdater
from app.services.http_client import FetchResult
from tests import insert_new_items


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        response = self.responses.pop(0)
        if callable(response):
            response = response(url, kwargs)
        if isinstance(response, Exception):
            raise response
        return response


def response(url, payload, *, content_type="application/json", headers=None, status=200):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    return FetchResult(url=url, status=status, body=body,
                       headers={"content-type": content_type, **(headers or {})})


def rss_date(timestamp):
    return format_datetime(datetime.fromtimestamp(timestamp, timezone.utc), usegmt=True)


def iso_date(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def itch_feed(entries):
    items = "".join(entries)
    return (f'<rss version="2.0"><channel><title> itch.io </title>{items}</channel></rss>').encode()


def itch_entry(*, url, title, free=False, updated=3000, published=2000,
               discount=50, price="$5.00", full_price="$10.00", expiry="", description="Deal"):
    marker = " [Free]" if free else ""
    return f'''<item>
<title><![CDATA[{title}{marker}]]></title><plainTitle>{title}</plainTitle>
<link>{url}</link><price>{price}</price><fullPrice>{full_price}</fullPrice>
<discountpercent>{discount}</discountpercent><saleends>{expiry}</saleends>
<description><![CDATA[{description}]]></description>
<imageurl>https://example.test/image.png</imageurl>
<pubDate>{rss_date(published)}</pubDate><createDate>{rss_date(1000)}</createDate>
<updateDate>{rss_date(updated)}</updateDate>
<platforms><windows>yes</windows><linux>yes</linux><osx>no</osx></platforms></item>'''


def indiegala_feed(items, total_pages=1):
    return (f'<rss><channel><browse><totalPages>{total_pages}</totalPages></browse>'
            f'{"".join(items)}</channel></rss>').encode()


def indiegala_item(*, sku, title="Game", price="10.00", sale="4.00",
                   start=3000, end="2050-01-01T00:00:00Z", dlc="0",
                   state="available"):
    return f'''<item><sku>{sku}</sku><title>{title}</title>
<link>https://www.indiegala.com/game/{sku}</link><isDLC>{dlc}</isDLC><state>{state}</state>
<priceUSD>{price}</priceUSD><discountPriceUSD>{sale}</discountPriceUSD>
<discountStart>{iso_date(start)}</discountStart><discountEnd>{end}</discountEnd>
<platforms><platform>Windows</platform><platform>Linux</platform></platforms></item>'''


def ubisoft_page(*, app_id="XELY3U4LOD", public_key="public-search-key-123",
                 index="production__us_ubisoft__products__en_US__best_sellers"):
    config = {
        "ALGOLIA_API_ID": app_id,
        "ALGOLIA_API_KEY": public_key,
        "ALGOLIA_INDEXES_V2": json.dumps({"en_US": {"defaultIndex": index}}),
        "ALGOLIA_HITS_PER_PAGE": "24",
    }
    return f"<html><script>window.ubisoft = {json.dumps(config)};</script></html>".encode()


def ubisoft_hit(*, identifier="game-1", title="Game", normal_price="19.99",
                sale_price="9.99", discount="50", sale_start=20000,
                url="https://store.ubisoft.com/us/game/game-1.html?lang=en_US",
                image="https://example.test/game.png", product_type="Games",
                platform="PC (Digital)"):
    return {
        "objectID": identifier,
        "id": identifier,
        "MasterID": f"master-{identifier}",
        "name": title,
        "title": title,
        "link": url,
        "url": url,
        "price": {"USD": sale_price},
        "default_price": {"USD": normal_price},
        "promotion_percentage": discount,
        "sale_price_effective_date": iso_date(sale_start) if sale_start else "",
        "image_link": image,
        "product_type": product_type,
        "Platform": platform,
    }


class GameDealsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.db = Database(base / "test.db")
        self.db.connect()
        self.addCleanup(self.db.close)
        patcher = patch.object(repo, "DB", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        settings_patcher = patch.object(
            game_deals, "SETTINGS", {"game_deals_cheapshark_stores": None})
        settings_patcher.start()
        self.addCleanup(settings_patcher.stop)
        language_patcher = patch.object(i18n, "SETTINGS", {"language": "en"})
        language_patcher.start()
        self.addCleanup(language_patcher.stop)
        self.old_page = game_deals._indiegala_page
        self.addCleanup(setattr, game_deals, "_indiegala_page", self.old_page)
        game_deals._indiegala_page = 1
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        self.db.write(lambda conn: conn.execute("UPDATE sources SET added_at=10000"))

    def run_fetch(self, url, http):
        return asyncio.run(game_deals.fetch(http, url))

    def run_check(self, url, responses):
        source = repo.get_source_by_url(url)
        return asyncio.run(FeedUpdater(FakeHttp(responses)).check(source["id"]))

    def cheapshark_responses(self, deals):
        return [
            response("https://www.cheapshark.com/api/1.0/stores",
                     [{"storeID": "1", "storeName": "Steam"},
                      {"storeID": "2", "storeName": "GOG"}]),
            response(platforms.CHEAPSHARK_DEALS_URL, deals,
                     headers={"X-Total-Page-Count": "1"}),
        ]

    def cheapshark_paginated_responses(self, deals):
        page_size = game_deals._CHEAPSHARK_PAGE_SIZE
        total_pages = max(1, (len(deals) + page_size - 1) // page_size)
        responses = [response("https://www.cheapshark.com/api/1.0/stores",
                              [{"storeID": "1", "storeName": "Steam"}])]
        for start in range(0, len(deals), page_size):
            responses.append(response(
                platforms.CHEAPSHARK_DEALS_URL, deals[start:start + page_size],
                headers={"X-Total-Page-Count": str(total_pages)}))
        return responses

    def baseline(self, url):
        source = repo.get_source_by_url(url)
        return self.db.get_meta(f"{repo.GAME_DEALS_BASELINE_PREFIX}{source['id']}")

    def test_sync_creates_all_game_sources_but_not_twitch_drops(self):
        sources = {source["url"]: source for source in repo.list_sources()}
        self.assertEqual(set(sources), platforms.GAME_DEALS_URLS)
        self.assertTrue(all(source["kind"] == platforms.GAME_DEALS_KIND
                            and source["enabled"] == 1 for source in sources.values()))
        self.assertTrue(all(platforms.is_system_source(source) for source in sources.values()))
        self.assertFalse(platforms.is_system_source({"kind": "game_deals",
                                                     "url": "https://example.test/custom"}))
        for url in platforms.GAME_DEALS_URLS:
            with self.subTest(url=url):
                self.assertEqual(platforms.detect_platform(url), platforms.GAME_DEALS_KIND)
                candidates = platforms.convert_url(url)
                self.assertEqual([(candidate.kind, candidate.url) for candidate in candidates],
                                 [(platforms.GAME_DEALS_KIND, url)])

    def test_builtin_game_source_names_are_localized_without_import_cycles(self):
        expected = {
            "en": [
                "itch.io — Sales & free games",
                "IndieGala — Sales",
                "CheapShark — Game deals",
                "Free To Keep — Giveaways",
                "Ubisoft — Sales",
            ],
            "ru": [
                "itch.io — скидки и бесплатные игры",
                "IndieGala — скидки",
                "CheapShark — скидки на игры",
                "Free To Keep — раздачи",
                "Ubisoft — скидки",
            ],
        }
        script = """
import json
from unittest.mock import patch
from app.core import i18n
with patch.object(i18n, "SETTINGS", {"language": %r}):
    from app.parsers import platforms
print(json.dumps([name for kind, url, name in platforms.BUILTIN_SOURCES
                  if kind == platforms.GAME_DEALS_KIND], ensure_ascii=False))
"""
        root = Path(__file__).resolve().parents[1]
        for language, names in expected.items():
            with self.subTest(language=language):
                result = subprocess.run(
                    [sys.executable, "-c", script % language], cwd=root,
                    check=True, capture_output=True, text=True, encoding="utf-8",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), names)

    def test_sync_honors_selected_providers_and_cheapshark_stores(self):
        selected = ["cheapshark", "ubisoft"]
        synced = repo.sync_builtin_sources(
            twitch_drops=False, game_deals=True, game_deal_providers=selected,
            cheapshark_stores=["2"])
        enabled = {source["url"] for source in repo.list_sources() if source["enabled"]}
        self.assertEqual(enabled, {platforms.CHEAPSHARK_DEALS_URL,
                                   platforms.UBISOFT_SALES_URL})
        self.assertIsNotNone(synced[platforms.CHEAPSHARK_DEALS_URL])
        self.assertIsNotNone(synced[platforms.UBISOFT_SALES_URL])

        repo.sync_builtin_sources(twitch_drops=True, game_deals=True,
                                  game_deal_providers=["cheapshark"],
                                  cheapshark_stores=[])
        enabled = {source["url"] for source in repo.list_sources() if source["enabled"]}
        self.assertEqual(enabled, {platforms.TWITCH_DROPS_URL})
        cheapshark_id = synced[platforms.CHEAPSHARK_DEALS_URL]
        self.assertEqual(repo.get_source(cheapshark_id)["enabled"], 0)

        self.db.write(lambda conn: conn.execute(
            "UPDATE sources SET added_at=1 WHERE id=?", (cheapshark_id,)))
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deal_providers=["cheapshark"],
                                  cheapshark_stores=["2"])
        self.assertEqual(repo.get_source(cheapshark_id)["enabled"], 1)
        self.assertGreater(repo.get_source(cheapshark_id)["added_at"], 1)

    def test_disabled_sync_does_not_create_dormant_sources(self):
        self.db.write(lambda conn: conn.execute("DELETE FROM sources"))
        synced = repo.sync_builtin_sources(twitch_drops=False, game_deals=False)
        self.assertEqual(repo.list_sources(), [])
        self.assertTrue(all(source_id is None for source_id in synced.values()))

    def test_builtin_sources_survive_deletion_and_reenable_starts_fresh_baseline(self):
        sources = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        source_id = sources[platforms.ITCH_SALES_URL]
        item = insert_new_items(source_id, [{"guid": "deal", "title": "Deal"}])[0]
        repo.delete_sources([source_id])
        repo.set_sources_enabled([source_id], False)
        self.assertEqual(repo.get_source(source_id)["enabled"], 1)
        self.assertIsNotNone(repo.get_item(item["id"]))
        with self.assertRaises(ValueError):
            repo.update_source(source_id, kind="rss")

        self.db.write(lambda conn: conn.execute("UPDATE sources SET added_at=1 WHERE id=?",
                                                (source_id,)))
        repo.sync_builtin_sources(twitch_drops=False, game_deals=False)
        self.assertEqual(repo.get_source(source_id)["enabled"], 0)
        synced = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        self.assertEqual(synced[platforms.ITCH_SALES_URL], source_id)
        self.assertGreater(repo.get_source(source_id)["added_at"], 1)

    def test_deleting_folder_detaches_builtin_sources_and_deletes_regular_sources(self):
        folder_id = repo.add_folder("Games")
        builtin = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)[
            platforms.ITCH_SALES_URL]
        regular = repo.add_source("rss", "https://example.test/feed", folder_id=folder_id)
        repo.update_source(builtin, folder_id=folder_id)
        kept = insert_new_items(builtin, [{"guid": "kept", "title": "Kept"}])[0]
        removed = insert_new_items(regular, [{"guid": "removed", "title": "Removed"}])[0]
        repo.delete_folder(folder_id, with_sources=True)
        self.assertIsNone(repo.get_source(regular))
        self.assertIsNone(repo.get_item(removed["id"]))
        self.assertIsNone(repo.get_source(builtin)["folder_id"])
        self.assertIsNotNone(repo.get_item(kept["id"]))

    def test_itch_free_feed_wins_duplicates_and_filters_old_or_unsafe_items(self):
        duplicate_url = "https://example.test/game/duplicate"
        entries = [
            itch_entry(url=duplicate_url, title="Duplicate", free=True, price="$0.00",
                       description='<p>Safe</p><script>alert(1)</script>'),
            itch_entry(url="https://example.test/game/sale", title="Sale",
                       expiry="2100-01-01T00:00:00Z"),
            itch_entry(url="https://example.test/game/old", title="Old", updated=2000),
            itch_entry(url="javascript:alert(1)", title="Unsafe"),
            itch_entry(url="https://example.test/game/expired", title="Expired",
                       expiry="1970-01-02T00:00:00Z"),
        ]
        http = FakeHttp([
            response(platforms.ITCH_FREE_URL,
                     itch_feed([entries[0], itch_entry(url=duplicate_url, title="Sale duplicate")]),
                     content_type="application/rss+xml"),
            response(platforms.ITCH_SALES_URL, itch_feed(entries[1:]),
                     content_type="application/rss+xml"),
        ])
        feed = self.run_fetch(platforms.ITCH_SALES_URL, http)
        self.assertEqual([url for url, _ in http.calls],
                         [platforms.ITCH_FREE_URL, platforms.ITCH_SALES_URL])
        self.assertEqual(feed.title, "itch.io — Sales & free games")
        self.assertEqual(len(feed.items), 2)
        free, sale = feed.items
        self.assertEqual(free["guid"], f"game_deals:itch:{duplicate_url}")
        self.assertEqual(free["title"], "Duplicate — free")
        self.assertEqual(free["published"], 3000)
        self.assertIn("Free · Price: $0.00 · Was: $10.00 · Windows, Linux", free["summary"])
        self.assertNotIn("script", free["summary"].lower())
        self.assertEqual(sale["title"], "Sale — 50% off")
        self.assertIn("Sale · Price: $5.00 · Was: $10.00 · 50% off · Windows, Linux",
                      sale["summary"])
        self.assertNotIn("2100", sale["summary"])
        self.assertTrue(all(item["full_text"] == "" for item in feed.items))

    def test_itch_partial_failure_keeps_successful_feed(self):
        valid = itch_entry(url="https://example.test/game", title="Available")
        http = FakeHttp([
            response(platforms.ITCH_FREE_URL, b"", status=500),
            response(platforms.ITCH_SALES_URL, itch_feed([valid]),
                     content_type="application/xml"),
        ])
        self.assertEqual(len(self.run_fetch(platforms.ITCH_SALES_URL, http).items), 1)
        http = FakeHttp([
            response(platforms.ITCH_FREE_URL, b"", status=500),
            response(platforms.ITCH_SALES_URL, b"<rss>", status=500),
        ])
        with self.assertRaisesRegex(game_deals.HandlerError, "HTTP 500"):
            self.run_fetch(platforms.ITCH_SALES_URL, http)

    def test_indiegala_streams_usd_deals_ignores_sentinels_and_rotates_pages(self):
        now = datetime.now(timezone.utc)
        entries = [
            indiegala_item(sku="valid", end=iso_date((now + timedelta(days=2)).timestamp())),
            indiegala_item(sku="sentinel"),
            indiegala_item(sku="dlc", dlc="1"),
            indiegala_item(sku="unavailable", state="unavailable"),
            indiegala_item(sku="expired", end="1970-01-02T00:00:00Z"),
            indiegala_item(sku="full-price", sale="10.00"),
            indiegala_item(sku="old", start=2000),
        ]
        body = indiegala_feed(entries, total_pages=3)
        http = FakeHttp([response(platforms.INDIEGALA_SALES_URL, body,
                                  content_type="application/rss+xml")])
        feed = self.run_fetch(platforms.INDIEGALA_SALES_URL, http)
        self.assertEqual(feed.title, "IndieGala — Sales")
        self.assertEqual([item["guid"] for item in feed.items], [
            "game_deals:indiegala:valid", "game_deals:indiegala:sentinel"])
        self.assertIn("Sale: $4.00 (was $10.00) · 60% off", feed.items[0]["summary"])
        self.assertIn("60% off", feed.items[0]["title"])
        self.assertIn("Windows, Linux", feed.items[0]["summary"])
        end_date = datetime.fromtimestamp(
            (now + timedelta(days=2)).timestamp(), timezone.utc).date().isoformat()
        self.assertIn(f"Ends: {end_date}", feed.items[0]["summary"])
        self.assertNotIn("2050", feed.items[1]["summary"])
        self.assertEqual(game_deals._indiegala_page, 2)
        self.assertEqual(http.calls[0][1]["max_bytes"], game_deals._INDIEGALA_MAX_BYTES)

        http = FakeHttp([response("https://www.indiegala.com/store_games_rss", b"", status=500)])
        with self.assertRaisesRegex(game_deals.HandlerError, "HTTP 500"):
            self.run_fetch(platforms.INDIEGALA_SALES_URL, http)
        self.assertEqual(parse_qs(urlsplit(http.calls[0][0]).query),
                         {"page": ["2"], "sale": ["true"]})

    def test_indiegala_rejects_malformed_feed(self):
        http = FakeHttp([response(platforms.INDIEGALA_SALES_URL, b"<rss><channel>",
                                  content_type="application/xml")])
        with self.assertRaisesRegex(game_deals.HandlerError, "invalid IndieGala feed"):
            self.run_fetch(platforms.INDIEGALA_SALES_URL, http)

    def test_cheapshark_uses_every_store_and_builds_stable_redirects(self):
        stores = [{"storeID": "1", "storeName": "Steam"},
                  {"storeID": "2", "storeName": "GOG"}]
        deals = [
            {"dealID": "abc%2Fdef", "storeID": "1", "title": "Steam deal",
             "isOnSale": "1", "normalPrice": "20.00", "salePrice": "10.00",
             "savings": "50", "lastChange": 3000, "thumb": "https://example.test/a.png"},
            {"dealID": "other", "storeID": "2", "title": "GOG deal",
             "normalPrice": "8.00", "salePrice": "6.00", "savings": "25.0",
             "lastChange": 3500, "thumb": "javascript:alert(1)"},
            {"dealID": "old", "storeID": "1", "title": "Old", "normalPrice": "2",
             "salePrice": "1", "savings": "50", "lastChange": 2000},
            {"dealID": "inactive", "storeID": "1", "title": "Inactive", "isOnSale": "0",
             "normalPrice": "2", "salePrice": "1", "savings": "50", "lastChange": 3000},
        ]
        http = FakeHttp([
            response("https://www.cheapshark.com/api/1.0/stores", stores),
            response(platforms.CHEAPSHARK_DEALS_URL, deals,
                     headers={"X-Total-Page-Count": "1"}),
        ])
        feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(feed.title, "CheapShark — Game deals")
        self.assertEqual(len(feed.items), 2)
        self.assertEqual(feed.items[0]["guid"], "game_deals:cheapshark:1:abc/def")
        self.assertEqual(feed.items[0]["title"], "Steam deal — Steam — 50% off")
        self.assertIn("Sale: $10.00 (was $20.00) · 50% off", feed.items[0]["summary"])
        self.assertEqual(parse_qs(urlsplit(feed.items[0]["url"]).query),
                         {"dealID": ["abc/def"]})
        self.assertNotIn("javascript", feed.items[1]["summary"].lower())
        query = parse_qs(urlsplit(http.calls[1][0]).query)
        self.assertEqual(query, {"pageSize": ["60"], "sortBy": ["Recent"], "pageNumber": ["0"]})
        self.assertNotIn("storeID", query)
        self.assertIn("KoalaNews", http.calls[1][1]["headers"]["User-Agent"])

    def test_cheapshark_filters_to_multiple_selected_stores_server_side(self):
        deals = [
            {"dealID": "steam", "storeID": "1", "title": "Steam deal",
             "normalPrice": "20.00", "salePrice": "10.00", "savings": "50",
             "lastChange": 3000},
            {"dealID": "gog", "storeID": "2", "title": "GOG deal",
             "normalPrice": "8.00", "salePrice": "6.00", "savings": "25",
             "lastChange": 3500},
            {"dealID": "epic", "storeID": "3", "title": "Unselected deal",
             "normalPrice": "8.00", "salePrice": "6.00", "savings": "25",
             "lastChange": 4000},
        ]
        http = FakeHttp([
            response("https://www.cheapshark.com/api/1.0/stores",
                     [{"storeID": "1", "storeName": "Steam"},
                      {"storeID": "2", "storeName": "GOG"}]),
            response(platforms.CHEAPSHARK_DEALS_URL, deals,
                     headers={"X-Total-Page-Count": "1"}),
        ])
        with patch.object(game_deals, "SETTINGS",
                          {"game_deals_cheapshark_stores": ["2", "1"]}):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual([item["guid"] for item in feed.items], [
            "game_deals:cheapshark:1:steam", "game_deals:cheapshark:2:gog"])
        self.assertIn("GOG deal — GOG", feed.items[1]["title"])
        query = parse_qs(urlsplit(http.calls[1][0]).query)
        self.assertEqual(query, {"pageSize": ["60"], "sortBy": ["Recent"],
                                 "pageNumber": ["0"], "storeID": ["1,2"]})

    def test_cheapshark_finds_selected_store_deal_beyond_first_180_global_deals(self):
        selected_deal = {
            "dealID": "selected", "storeID": "2", "title": "Selected store deal",
            "normalPrice": "20.00", "salePrice": "10.00", "savings": "50",
            "lastChange": 3000,
        }
        global_deals = [
            {"dealID": f"global-{number}", "storeID": "1", "title": f"Global {number}",
             "normalPrice": "20.00", "salePrice": "10.00", "savings": "50",
             "lastChange": 3000}
            for number in range(180)
        ] + [selected_deal]

        def deals_response(url, kwargs):
            query = parse_qs(urlsplit(url).query)
            if query.get("storeID") == ["2"]:
                payload = [selected_deal]
                total_pages = "1"
            else:
                page = int(query["pageNumber"][0])
                payload = global_deals[page * 60:(page + 1) * 60]
                total_pages = "4"
            return response(url, payload, headers={"X-Total-Page-Count": total_pages})

        http = FakeHttp([
            response("https://www.cheapshark.com/api/1.0/stores",
                     [{"storeID": "1", "storeName": "Steam"},
                      {"storeID": "2", "storeName": "GOG"}]),
            deals_response,
        ])
        with patch.object(game_deals, "SETTINGS",
                          {"game_deals_cheapshark_stores": ["2"]}):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual([item["guid"] for item in feed.items],
                         ["game_deals:cheapshark:2:selected"])
        self.assertEqual(len(http.calls), 2)
        query = parse_qs(urlsplit(http.calls[1][0]).query)
        self.assertEqual(query, {"pageSize": ["60"], "sortBy": ["Recent"],
                                 "pageNumber": ["0"], "storeID": ["2"]})

    def test_cheapshark_empty_store_selection_makes_no_requests(self):
        http = FakeHttp([])
        with patch.object(game_deals, "SETTINGS",
                          {"game_deals_cheapshark_stores": []}):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(feed.items, [])
        self.assertEqual(http.calls, [])

    def test_cheapshark_paginates_bounds_results_and_deduplicates(self):
        stores = [{"storeID": "1", "storeName": "Store"}]
        pages = []
        for index in range(3):
            deals = [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                      "normalPrice": "10", "salePrice": "5", "savings": "50",
                      "lastChange": 3000 + number} for number in range(index * 2, index * 2 + 2)]
            if index == 1:
                deals[0]["dealID"] = "0"
            pages.append(response(platforms.CHEAPSHARK_DEALS_URL, deals,
                                  headers={"X-Total-Page-Count": "9"}))
        http = FakeHttp([response("https://www.cheapshark.com/api/1.0/stores", stores), *pages])
        with patch.object(game_deals, "_CHEAPSHARK_PAGE_SIZE", 2), \
                patch.object(game_deals, "_MAX_CHEAPSHARK_PAGES", 3):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(len(feed.items), 5)
        self.assertEqual(len({item["guid"] for item in feed.items}), 5)
        self.assertEqual([parse_qs(urlsplit(url).query)["pageNumber"][0]
                          for url, _ in http.calls[1:]], ["0", "1", "2"])

    def test_cheapshark_stops_at_zero_based_reported_page_count(self):
        stores = [{"storeID": "1", "storeName": "Store"}]
        pages = [
            response(platforms.CHEAPSHARK_DEALS_URL,
                     [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                       "normalPrice": "10", "salePrice": "5", "savings": "50",
                       "lastChange": 3000 + number} for number in range(start, start + 2)],
                     headers={"X-Total-Page-Count": "2"})
            for start in (0, 2)
        ]
        http = FakeHttp([response("https://www.cheapshark.com/api/1.0/stores", stores),
                         *pages])
        with patch.object(game_deals, "_CHEAPSHARK_PAGE_SIZE", 2):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual([item["guid"] for item in feed.items], [
            f"game_deals:cheapshark:1:{number}" for number in range(4)])
        self.assertEqual([parse_qs(urlsplit(url).query)["pageNumber"][0]
                          for url, _ in http.calls[1:]], ["0", "1"])

    def test_cheapshark_missing_page_count_stops_on_short_page(self):
        stores = [{"storeID": "1", "storeName": "Store"}]
        pages = [
            response(platforms.CHEAPSHARK_DEALS_URL,
                     [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                       "normalPrice": "10", "salePrice": "5", "savings": "50",
                       "lastChange": 3000 + number} for number in range(start, start + 2)])
            for start in (0, 2)
        ]
        pages[1] = response(platforms.CHEAPSHARK_DEALS_URL, [
            {"dealID": "4", "storeID": "1", "title": "Deal 4",
             "normalPrice": "10", "salePrice": "5", "savings": "50", "lastChange": 3004},
        ])
        http = FakeHttp([response("https://www.cheapshark.com/api/1.0/stores", stores),
                         *pages])
        with patch.object(game_deals, "_CHEAPSHARK_PAGE_SIZE", 2):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(len(feed.items), 3)
        self.assertEqual([parse_qs(urlsplit(url).query)["pageNumber"][0]
                          for url, _ in http.calls[1:]], ["0", "1"])

    def test_cheapshark_missing_page_count_respects_request_limit(self):
        stores = [{"storeID": "1", "storeName": "Store"}]
        pages = [
            response(platforms.CHEAPSHARK_DEALS_URL,
                     [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                       "normalPrice": "10", "salePrice": "5", "savings": "50",
                       "lastChange": 3000 + number} for number in range(start, start + 2)])
            for start in (0, 2)
        ]
        http = FakeHttp([response("https://www.cheapshark.com/api/1.0/stores", stores),
                         *pages])
        with patch.object(game_deals, "_CHEAPSHARK_PAGE_SIZE", 2), \
                patch.object(game_deals, "_MAX_CHEAPSHARK_PAGES", 2):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(len(feed.items), 4)
        self.assertEqual([parse_qs(urlsplit(url).query)["pageNumber"][0]
                          for url, _ in http.calls[1:]], ["0", "1"])

    def test_cheapshark_stops_at_result_limit(self):
        deal = {"dealID": "1", "storeID": "1", "title": "Deal",
                "normalPrice": "10", "salePrice": "5", "savings": "50", "lastChange": 3000}
        deals = [{**deal, "dealID": str(number)} for number in range(3)]
        http = FakeHttp([
            response("https://www.cheapshark.com/api/1.0/stores",
                     [{"storeID": "1", "storeName": "Store"}]),
            response(platforms.CHEAPSHARK_DEALS_URL, deals,
                     headers={"X-Total-Page-Count": "1"}),
        ])
        with patch.object(game_deals, "_MAX_ITEMS", 2):
            feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertEqual(len(feed.items), 2)
        self.assertEqual(len(http.calls), 2)

    def test_cheapshark_store_failure_uses_store_id_fallback(self):
        deal = {"dealID": "1", "storeID": "99", "title": "Deal", "normalPrice": "10",
                "salePrice": "5", "savings": "50", "lastChange": 3000}
        http = FakeHttp([
            response("https://www.cheapshark.com/api/1.0/stores", b"", status=503),
            response(platforms.CHEAPSHARK_DEALS_URL, [deal],
                     headers={"X-Total-Page-Count": "1"}),
        ])
        feed = self.run_fetch(platforms.CHEAPSHARK_DEALS_URL, http)
        self.assertIn("Store 99", feed.items[0]["title"])
        self.assertNotIn("storeID", parse_qs(urlsplit(http.calls[1][0]).query))

    def test_recent_mode_keeps_existing_filter_and_ignores_baseline(self):
        url = platforms.FREE_TO_KEEP_URL
        source = repo.get_source_by_url(url)
        key = f"{repo.GAME_DEALS_BASELINE_PREFIX}{source['id']}"
        self.db.set_meta(key, "invalid baseline")
        offers = {"items": [
            {"id": "recent", "title": "Recent", "publishedAt": iso_date(9000),
             "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/recent"},
            {"id": "old", "title": "Old", "publishedAt": iso_date(2000),
             "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/old"},
        ]}
        feed = self.run_fetch(url, FakeHttp([response(url, offers)]))
        self.assertEqual([item["guid"] for item in feed.items],
                         ["game_deals:freetokeep:recent"])
        self.assertEqual(feed.meta_updates, {})
        self.assertEqual(self.db.get_meta(key), "invalid baseline")

    def test_strict_mode_suppresses_first_snapshot_and_imports_only_later_new_offers(self):
        url = platforms.FREE_TO_KEEP_URL
        old_offer = {"id": "old", "title": "Existing", "publishedAt": iso_date(9000),
                     "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/old"}
        new_offer = {"id": "new", "title": "New", "publishedAt": iso_date(20001),
                     "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/new"}
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, [response(url, {"items": [old_offer]})])
            self.assertEqual((first.status, first.new_items), ("ok", []))
            baseline = json.loads(self.baseline(url))
            self.assertEqual((baseline["checked_at"], baseline["guids"]),
                             (20000, ["game_deals:freetokeep:old"]))

            with patch.object(game_deals.time, "time", return_value=20001):
                second = self.run_check(url, [response(url, {"items": [old_offer, new_offer]})])
            self.assertEqual([item["guid"] for item in second.new_items],
                             ["game_deals:freetokeep:new"])
            baseline = json.loads(self.baseline(url))
            self.assertEqual(baseline["checked_at"], 20001)
            self.assertEqual(set(baseline["guids"]),
                             {"game_deals:freetokeep:old", "game_deals:freetokeep:new"})

    def test_strict_mode_does_not_leak_bulk_updated_cheapshark_deals_at_result_cap(self):
        url = platforms.CHEAPSHARK_DEALS_URL

        def deal(identifier, changed):
            return {"dealID": identifier, "storeID": "1", "title": identifier,
                    "normalPrice": "20", "salePrice": "10", "savings": "50",
                    "lastChange": changed}

        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}), \
                patch.object(game_deals, "_SNAPSHOT_ITEMS", 2):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, self.cheapshark_responses(
                    [deal("old-a", 25000), deal("old-b", 25000)]))
            self.assertEqual(first.new_items, [])

            with patch.object(game_deals.time, "time", return_value=20001):
                second = self.run_check(url, self.cheapshark_responses(
                    [deal("new", 20000.5), deal("old-a", 25000)]))
            self.assertEqual([item["guid"] for item in second.new_items],
                             ["game_deals:cheapshark:1:new"])

            with patch.object(game_deals.time, "time", return_value=20002):
                third = self.run_check(url, self.cheapshark_responses(
                    [deal("old-b", 26000), deal("old-a", 26000)]))
            self.assertEqual(third.new_items, [])

    def test_strict_snapshot_is_not_truncated_by_the_recent_import_limit(self):
        url = platforms.CHEAPSHARK_DEALS_URL
        deals = [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                  "normalPrice": "20", "salePrice": "10", "savings": "50",
                  "lastChange": 25000} for number in range(3)]
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}), \
                patch.object(game_deals, "_MAX_ITEMS", 2), \
                patch.object(game_deals, "_SNAPSHOT_ITEMS", 3):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, self.cheapshark_responses(deals))
            self.assertEqual(first.new_items, [])
            self.assertEqual(len(json.loads(self.baseline(url))["guids"]), 3)

            updated = [{**deal, "lastChange": 26000} for deal in deals]
            with patch.object(game_deals.time, "time", return_value=20001):
                second = self.run_check(url, self.cheapshark_responses(updated))
            self.assertEqual(second.new_items, [])

    def test_strict_mode_suppresses_all_523_initial_cheapshark_offers(self):
        url = platforms.CHEAPSHARK_DEALS_URL
        deals = [{"dealID": str(number), "storeID": "1", "title": f"Deal {number}",
                  "normalPrice": "20", "salePrice": "10", "savings": "50",
                  "lastChange": 25000} for number in range(523)]
        new_deal = {"dealID": "new", "storeID": "1", "title": "New deal",
                    "normalPrice": "20", "salePrice": "10", "savings": "50",
                    "lastChange": 20000.5}
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, self.cheapshark_paginated_responses(deals))
            self.assertEqual(first.new_items, [])
            self.assertEqual(len(json.loads(self.baseline(url))["guids"]), 523)

            updated = [{**deal, "lastChange": 26000} for deal in deals]
            with patch.object(game_deals.time, "time", return_value=20001):
                second = self.run_check(url, self.cheapshark_paginated_responses(
                    [new_deal, *updated]))
            self.assertEqual([item["guid"] for item in second.new_items],
                             ["game_deals:cheapshark:1:new"])

    def test_strict_baseline_resets_after_source_reenable(self):
        url = platforms.FREE_TO_KEEP_URL
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deals_import_mode="new")
        offer = {"id": "existing", "title": "Existing", "publishedAt": iso_date(9000),
                 "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/existing"}
        pending = {"id": "pending", "title": "While disabled", "publishedAt": iso_date(20001),
                   "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/pending"}
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, [response(url, {"items": [offer]})])
            self.assertEqual(first.new_items, [])
            self.assertIsNotNone(self.baseline(url))

            repo.sync_builtin_sources(twitch_drops=False, game_deals=False,
                                      game_deals_import_mode="new")
            repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                      game_deals_import_mode="new")
            self.assertIsNotNone(self.baseline(url))
            with patch.object(game_deals.time, "time", return_value=20002):
                second = self.run_check(url, [response(url, {"items": [offer, pending]})])
            self.assertEqual(second.new_items, [])
            self.assertEqual(set(json.loads(self.baseline(url))["guids"]), {
                "game_deals:freetokeep:existing", "game_deals:freetokeep:pending"})

    def test_strict_baseline_resets_when_cheapshark_store_scope_changes(self):
        url = platforms.CHEAPSHARK_DEALS_URL

        def deal(store_id):
            return {"dealID": "same-sale", "storeID": store_id, "title": "Existing",
                    "normalPrice": "20", "salePrice": "10", "savings": "50",
                    "lastChange": 25000}

        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new",
                                             "game_deals_cheapshark_stores": ["1"]}):
            with patch.object(game_deals.time, "time", return_value=20000):
                first = self.run_check(url, self.cheapshark_responses([deal("1")]))
            self.assertEqual(first.new_items, [])
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new",
                                             "game_deals_cheapshark_stores": ["2"]}):
            with patch.object(game_deals.time, "time", return_value=20001):
                second = self.run_check(url, self.cheapshark_responses([deal("2")]))
            self.assertEqual(second.new_items, [])
            self.assertEqual(json.loads(self.baseline(url))["scope"], ["2"])

    def test_switching_import_modes_invalidates_strict_baseline(self):
        url = platforms.FREE_TO_KEEP_URL
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deals_import_mode="new")
        offer = {"id": "existing", "title": "Existing", "publishedAt": iso_date(9000),
                 "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/existing"}
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20000):
                self.assertEqual(self.run_check(url, [response(url, {"items": [offer]})]).new_items, [])
        self.assertIsNotNone(self.baseline(url))

        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deals_import_mode="recent")
        self.assertIsNone(self.baseline(url))
        feed = self.run_fetch(url, FakeHttp([response(url, {"items": [offer]})]))
        self.assertEqual([item["guid"] for item in feed.items],
                         ["game_deals:freetokeep:existing"])

        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deals_import_mode="new")
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20001):
                self.assertEqual(self.run_check(url, [response(url, {"items": [offer]})]).new_items, [])

    def test_discarded_strict_check_does_not_advance_baseline(self):
        url = platforms.FREE_TO_KEEP_URL
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                  game_deals_import_mode="new")
        offer = {"id": "existing", "title": "Existing", "publishedAt": iso_date(9000),
                 "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/existing"}

        def disable_source(request_url, kwargs):
            repo.sync_builtin_sources(twitch_drops=False, game_deals=False,
                                      game_deals_import_mode="new")
            return response(request_url, {"items": [offer]})

        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}):
            with patch.object(game_deals.time, "time", return_value=20000):
                discarded = self.run_check(url, [disable_source])
            self.assertEqual(discarded.status, "discarded")
            self.assertIsNone(self.baseline(url))

            repo.sync_builtin_sources(twitch_drops=False, game_deals=True,
                                      game_deals_import_mode="new")
            with patch.object(game_deals.time, "time", return_value=20001):
                first = self.run_check(url, [response(url, {"items": [offer]})])
            self.assertEqual(first.new_items, [])

    def test_free_to_keep_filters_expired_items_and_uses_safe_images(self):
        now = datetime.now(timezone.utc)
        offers = {"items": [
            {"id": 1, "title": "Keep me", "storeLabel": "Epic", "originalPrice": "$19.99",
             "startsAt": iso_date(3000), "publishedAt": iso_date(1000),
             "endsAt": iso_date((now + timedelta(days=1)).timestamp()),
             "url": "https://freetokeep.gg/game/1", "imageUrl": "https://example.test/image.png"},
            {"id": 2, "title": "Sentinel", "store": "GOG", "publishedAt": iso_date(3000),
             "endsAt": "2100-01-01T00:00:00Z", "url": "https://example.test/game/2",
             "imageUrl": "javascript:alert(1)"},
            {"id": 3, "title": "Expired", "publishedAt": iso_date(3000),
             "endsAt": "1970-01-02T00:00:00Z", "url": "https://example.test/game/3"},
            {"id": 4, "title": "Unsafe", "publishedAt": iso_date(3000),
             "url": "file:///private"},
        ]}
        http = FakeHttp([response(platforms.FREE_TO_KEEP_URL, offers)])
        feed = self.run_fetch(platforms.FREE_TO_KEEP_URL, http)
        self.assertEqual(feed.title, "Free To Keep — Giveaways")
        self.assertEqual([item["guid"] for item in feed.items],
                         ["game_deals:freetokeep:1", "game_deals:freetokeep:2"])
        self.assertEqual(feed.items[0]["title"], "Keep me — Epic — free to keep")
        self.assertIn("Free to keep · Epic · Regular price: $19.99", feed.items[0]["summary"])
        end_date = datetime.fromtimestamp(
            (now + timedelta(days=1)).timestamp(), timezone.utc).date().isoformat()
        self.assertIn(f"Ends: {end_date}", feed.items[0]["summary"])
        self.assertIn("https://example.test/image.png", feed.items[0]["summary"])
        self.assertNotIn("javascript", feed.items[1]["summary"].lower())
        self.assertNotIn("2100", feed.items[1]["summary"])

    def test_russian_generated_content(self):
        now = datetime.now(timezone.utc)
        end = iso_date((now + timedelta(days=2)).timestamp())
        end_date = datetime.fromtimestamp(
            (now + timedelta(days=2)).timestamp(), timezone.utc).date().isoformat()
        with patch.dict(i18n.SETTINGS, {"language": "ru"}):
            http = FakeHttp([
                response(platforms.ITCH_FREE_URL, itch_feed([
                    itch_entry(url="https://example.test/ru-free", title="Бесплатная игра",
                               free=True, price="$0.00", expiry=end,
                               description="Описание")]),
                    content_type="application/rss+xml"),
                response(platforms.ITCH_SALES_URL, itch_feed([
                    itch_entry(url="https://example.test/ru-sale", title="Игра со скидкой",
                               expiry=end, description="Описание")]),
                    content_type="application/rss+xml"),
            ])
            feed = self.run_fetch(platforms.ITCH_SALES_URL, http)
            self.assertEqual(feed.title, "itch.io — скидки и бесплатные игры")
            free, sale = feed.items
            self.assertEqual(free["title"], "Бесплатная игра — бесплатно")
            self.assertIn("Бесплатно · Цена: $0.00 · Была: $10.00 · "
                          f"Завершается: {end_date} · Windows, Linux", free["summary"])
            self.assertEqual(sale["title"], "Игра со скидкой — скидка 50%")
            self.assertIn("Скидка · Цена: $5.00 · Была: $10.00 · скидка 50% · "
                          f"Завершается: {end_date} · Windows, Linux", sale["summary"])

            indiegala = game_deals._indiegala_item(ElementTree.fromstring(
                indiegala_item(sku="ru", title="Игра", end=end)),
                platforms.INDIEGALA_SALES_URL, since=0)
            self.assertEqual(indiegala["title"], "Игра — скидка 60%")
            self.assertIn("Скидка: $4.00 (была $10.00) · скидка 60% · "
                          f"Завершается: {end_date} · Windows, Linux", indiegala["summary"])

            deal = {"dealID": "ru", "storeID": "1", "title": "Игра",
                    "normalPrice": "20.00", "salePrice": "10.00", "savings": "50",
                    "lastChange": 3000}
            cheapshark = game_deals._cheapshark_item(deal, {"1": "Steam"}, since=0)
            self.assertEqual(cheapshark["title"], "Игра — Steam — скидка 50%")
            self.assertIn("Скидка: $10.00 (была $20.00) · скидка 50%",
                          cheapshark["summary"])
            fallback = game_deals._cheapshark_item(
                {**deal, "dealID": "fallback", "storeID": "99"}, {}, since=0)
            self.assertEqual(fallback["title"], "Игра — Магазин 99 — скидка 50%")

            free_to_keep = game_deals._free_to_keep_item({
                "id": "ru", "title": "Игра", "storeLabel": "Epic",
                "originalPrice": "$19.99", "startsAt": iso_date(3000),
                "endsAt": end, "url": "https://freetokeep.gg/game/ru",
            }, since=0)
            self.assertEqual(free_to_keep["title"], "Игра — Epic — бесплатно навсегда")
            self.assertIn("Бесплатно навсегда · Epic · Обычная цена: $19.99 · "
                          f"Завершается: {end_date}", free_to_keep["summary"])

            ubisoft = game_deals._ubisoft_item(ubisoft_hit(title="Игра"), since=0)
            self.assertEqual(ubisoft["title"], "Игра — скидка 50%")
            self.assertIn("Скидка: $9.99 (была $19.99) · скидка 50% · PC (Digital) · Games",
                          ubisoft["summary"])

    def test_ubisoft_uses_public_catalog_config_and_normalizes_discounted_products(self):
        hits = [
            ubisoft_hit(),
            ubisoft_hit(identifier="old", title="Old", sale_start=2000),
            ubisoft_hit(identifier="dlc-1", title="Expansion", product_type="DLCs"),
            ubisoft_hit(identifier="unsafe-image", title="Unsafe image",
                        image="javascript:alert(1)"),
        ]
        http = FakeHttp([
            response(platforms.UBISOFT_SALES_URL, ubisoft_page(), content_type="text/html"),
            response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog", {"hits": hits}),
        ])
        feed = asyncio.run(game_deals.fetch(http, platforms.UBISOFT_SALES_URL, headers={
            "Authorization": "Basic feed-secret",
            "Cookie": "session=feed-secret",
            "X-Feed-Header": "private",
        }))
        self.assertEqual(feed.title, "Ubisoft — Sales")
        self.assertEqual([item["guid"] for item in feed.items], [
            "game_deals:ubisoft:game-1:20000",
            "game_deals:ubisoft:dlc-1:20000",
            "game_deals:ubisoft:unsafe-image:20000",
        ])
        first = feed.items[0]
        self.assertEqual(first["title"], "Game — 50% off")
        self.assertEqual(first["published"], 20000)
        self.assertIn("Sale: $9.99 (was $19.99) · 50% off", first["summary"])
        self.assertIn("PC (Digital) · Games", first["summary"])
        self.assertIn("https://example.test/game.png", first["summary"])
        self.assertIn("DLC", feed.items[1]["summary"])
        self.assertNotIn("javascript", feed.items[2]["summary"].lower())
        self.assertTrue(all(item["full_text"] == "" for item in feed.items))

        page_url, page_options = http.calls[0]
        api_url, api_options = http.calls[1]
        self.assertEqual(page_url, platforms.UBISOFT_SALES_URL)
        self.assertEqual(page_options["max_bytes"], game_deals._UBISOFT_PAGE_MAX_BYTES)
        self.assertEqual(api_options["max_bytes"], game_deals._UBISOFT_API_MAX_BYTES)
        parts = urlsplit(api_url)
        index = "production__us_ubisoft__products__en_US__best_sellers"
        self.assertEqual(parts.scheme, "https")
        self.assertEqual(parts.hostname, "xely3u4lod-dsn.algolia.net")
        self.assertEqual(parts.path, f"/1/indexes/{index}")
        query = parse_qs(parts.query, keep_blank_values=True)
        self.assertEqual(query["hitsPerPage"], [str(game_deals._UBISOFT_PAGE_SIZE)])
        self.assertEqual(query["numericFilters"], ["promotion_percentage>0"])
        self.assertEqual(query["attributesToHighlight"], [""])
        self.assertEqual(json.loads(query["attributesToRetrieve"][0]),
                         list(game_deals._UBISOFT_FIELDS))
        self.assertEqual(api_options["headers"], {
            "User-Agent": game_deals._USER_AGENT,
            "Accept": "application/json",
            "x-algolia-api-key": "public-search-key-123",
            "x-algolia-application-id": "XELY3U4LOD",
        })

    def test_ubisoft_rejects_missing_or_unsafe_storefront_configuration(self):
        pages = [
            b"<html>No search configuration</html>",
            b"\xff\xfe\x00",
            ubisoft_page(app_id="../invalid"),
            ubisoft_page(public_key="short"),
            ubisoft_page(index="../invalid"),
            (b'{"ALGOLIA_API_ID":"XELY3U4LOD",'
             b'"ALGOLIA_API_KEY":"public-search-key-123",'
             b'"ALGOLIA_INDEXES_V2":"not-json"}'),
        ]
        for page in pages:
            with self.subTest(page=page[:60]):
                http = FakeHttp([response(platforms.UBISOFT_SALES_URL, page,
                                          content_type="text/html")])
                with self.assertRaisesRegex(game_deals.HandlerError,
                                            "invalid Ubisoft storefront configuration"):
                    self.run_fetch(platforms.UBISOFT_SALES_URL, http)
                self.assertEqual(len(http.calls), 1)

    def test_ubisoft_rejects_http_errors_and_malformed_catalog_responses(self):
        cases = [
            ([response(platforms.UBISOFT_SALES_URL, b"", status=500,
                       content_type="text/html")], "HTTP 500"),
            ([response(platforms.UBISOFT_SALES_URL, ubisoft_page(),
                       content_type="text/html"),
              response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                       b"", status=503)], "HTTP 503"),
            ([response(platforms.UBISOFT_SALES_URL, ubisoft_page(),
                       content_type="text/html"),
              response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                       b"not json")], "invalid Ubisoft catalog response"),
            ([response(platforms.UBISOFT_SALES_URL, ubisoft_page(),
                       content_type="text/html"),
              response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                       {"offers": []})], "invalid Ubisoft catalog response"),
        ]
        for responses, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(game_deals.HandlerError, message):
                    self.run_fetch(platforms.UBISOFT_SALES_URL, FakeHttp(responses))
        http = FakeHttp([
            response(platforms.UBISOFT_SALES_URL, ubisoft_page(), content_type="text/html"),
            response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                     {"hits": [None, "bad"]}),
        ])
        self.assertEqual(self.run_fetch(platforms.UBISOFT_SALES_URL, http).items, [])

    def test_ubisoft_skips_incomplete_offers_and_bounds_the_batch(self):
        no_price = ubisoft_hit(identifier="no-price")
        no_price["price"] = {}
        hits = [
            ubisoft_hit(identifier="unsafe", url="javascript:alert(1)"),
            ubisoft_hit(identifier="full-price", sale_price="19.99"),
            ubisoft_hit(identifier="bad-discount", discount="150"),
            ubisoft_hit(identifier="no-date", sale_start=0),
            no_price,
            ubisoft_hit(identifier="valid-1"),
            ubisoft_hit(identifier="valid-2"),
            ubisoft_hit(identifier="valid-3"),
        ]
        http = FakeHttp([
            response(platforms.UBISOFT_SALES_URL, ubisoft_page(), content_type="text/html"),
            response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog", {"hits": hits}),
        ])
        with patch.object(game_deals, "_MAX_ITEMS", 2), \
                patch.object(game_deals, "_UBISOFT_PAGE_SIZE", 2):
            feed = self.run_fetch(platforms.UBISOFT_SALES_URL, http)
        self.assertEqual([item["guid"] for item in feed.items], [
            "game_deals:ubisoft:valid-1:20000", "game_deals:ubisoft:valid-2:20000"])
        query = parse_qs(urlsplit(http.calls[1][0]).query)
        self.assertEqual(query["hitsPerPage"], ["2"])

    def test_strict_ubisoft_snapshot_paginates_within_provider_page_limit(self):
        url = platforms.UBISOFT_SALES_URL
        hits = [ubisoft_hit(identifier=f"game-{number}", sale_start=9000)
                for number in range(3)]
        http_responses = [
            response(url, ubisoft_page(), content_type="text/html"),
            response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                     {"hits": hits[:2]}),
            response("https://xely3u4lod-dsn.algolia.net/1/indexes/catalog",
                     {"hits": hits[2:]}),
        ]
        source = repo.get_source_by_url(url)
        http = FakeHttp(http_responses)
        with patch.dict(game_deals.SETTINGS, {"game_deals_import_mode": "new"}), \
                patch.object(game_deals, "_SNAPSHOT_ITEMS", 3), \
                patch.object(game_deals, "_UBISOFT_MAX_PAGE_SIZE", 2):
            with patch.object(game_deals.time, "time", return_value=20000):
                result = asyncio.run(FeedUpdater(http).check(source["id"]))
        self.assertEqual(result.new_items, [])
        self.assertEqual(len(json.loads(self.baseline(url))["guids"]), 3)
        queries = [parse_qs(urlsplit(call[0]).query) for call in http.calls[1:]]
        self.assertEqual([query["page"] for query in queries], [["0"], ["1"]])
        self.assertEqual([query["hitsPerPage"] for query in queries], [["2"], ["2"]])

    def test_ubisoft_guid_tracks_a_new_sale_and_discount_can_be_derived(self):
        first = game_deals._ubisoft_item(ubisoft_hit(), since=0)
        later = game_deals._ubisoft_item(ubisoft_hit(sale_start=21000), since=0)
        missing_discount = game_deals._ubisoft_item(ubisoft_hit(discount=""), since=0)
        self.assertEqual(first["guid"], "game_deals:ubisoft:game-1:20000")
        self.assertEqual(later["guid"], "game_deals:ubisoft:game-1:21000")
        self.assertNotEqual(first["guid"], later["guid"])
        self.assertEqual(missing_discount["title"], "Game — 50% off")

    def test_malformed_provider_payloads_and_unknown_urls_fail_cleanly(self):
        cases = [
            (platforms.ITCH_SALES_URL, [response(platforms.ITCH_FREE_URL, b"<rss>",
                                                 content_type="application/xml"),
                                        response(platforms.ITCH_SALES_URL, b"<rss>",
                                                 content_type="application/xml")], "invalid itch.io feed"),
            (platforms.CHEAPSHARK_DEALS_URL, [
                response("https://www.cheapshark.com/api/1.0/stores", []),
                response(platforms.CHEAPSHARK_DEALS_URL, b"not json")],
             "invalid game deals API response"),
            (platforms.FREE_TO_KEEP_URL, [response(platforms.FREE_TO_KEEP_URL, {"offers": []})],
             "invalid Free To Keep offer list"),
        ]
        for url, responses, message in cases:
            with self.subTest(url=url):
                with self.assertRaisesRegex(game_deals.HandlerError, message):
                    self.run_fetch(url, FakeHttp(responses))
        http = FakeHttp([])
        with self.assertRaisesRegex(game_deals.HandlerError, "invalid game deals source URL"):
            self.run_fetch("https://example.test/feed", http)
        self.assertEqual(http.calls, [])

    def test_game_deal_errors_are_localized(self):
        cases = [
            ("invalid game deals API response",
             "Некорректный ответ API игровых скидок"),

            ("invalid itch.io feed", "Некорректная лента itch.io"),
            ("invalid IndieGala feed", "Некорректная лента IndieGala"),
            ("invalid CheapShark store list", "Некорректный список магазинов CheapShark"),
            ("invalid CheapShark deal list", "Некорректный список скидок CheapShark"),
            ("invalid Free To Keep offer list",
             "Некорректный список предложений Free To Keep"),
            ("invalid Ubisoft storefront configuration",
             "Некорректная конфигурация магазина Ubisoft"),
            ("invalid Ubisoft catalog response", "Некорректный ответ каталога Ubisoft"),
            ("invalid game deals source URL",
             "Некорректная ссылка на источник игровых скидок"),
        ]
        for raw, russian in cases:
            with self.subTest(error=raw):
                self.assertEqual(i18n.error_text(raw), raw)
                with patch.dict(i18n.SETTINGS, {"language": "ru"}):
                    self.assertEqual(i18n.error_text(raw), russian)
        raw = "invalid feed credentials"
        self.assertEqual(i18n.error_text(raw), "Unable to decrypt feed credentials. Sign in again.")
        with patch.dict(i18n.SETTINGS, {"language": "ru"}):
            self.assertEqual(i18n.error_text(raw),
                             "Не удалось расшифровать учётные данные ленты. Повторите вход.")

    def test_notification_claim_supports_only_enabled_game_deal_category(self):
        source_id = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)[
            platforms.ITCH_SALES_URL]
        ordinary_id = repo.add_source("rss", "https://example.test/feed")
        deal = insert_new_items(source_id, [{"guid": "deal", "title": "Deal"}])[0]
        ordinary = insert_new_items(ordinary_id, [{"guid": "news", "title": "News"}])[0]
        claimed = repo.claim_items_for_notification({deal["id"], ordinary["id"]},
                                                    new_records=False, game_deals=True)
        self.assertEqual([item["id"] for item in claimed], [deal["id"]])
        self.assertEqual(repo.get_item(ordinary["id"])["notified"], 0)
        self.assertEqual(repo.claim_items_for_notification({deal["id"]}, new_records=False), [])


if __name__ == "__main__":
    unittest.main()
