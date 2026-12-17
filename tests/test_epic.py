import asyncio
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.i18n import tr
from app.parsers.handlers import HandlerError, epic
from app.services.http_client import FetchResult

NOW = 1_700_000_000.0


def stamp(offset: float) -> str:
    return (datetime.fromtimestamp(NOW + offset, timezone.utc)
            .isoformat().replace("+00:00", "Z"))


def offer(start: float, end: float, discount: int = 0) -> dict:
    return {"startDate": stamp(start), "endDate": stamp(end),
            "discountSetting": {"discountPercentage": discount}}


def promotion(current: list | None = None, upcoming: list | None = None) -> dict:
    return {"promotionalOffers": [{"promotionalOffers": current or []}],
            "upcomingPromotionalOffers": [{"promotionalOffers": upcoming or []}]}


def element(identifier: str, title: str, slug: str, *, current=None, upcoming=None,
            description: str = "") -> dict:
    return {"id": identifier, "title": title, "productSlug": slug,
            "description": description or f"{title} description",
            "viewableDate": stamp(-86_400),
            "promotions": promotion(current, upcoming)}


def payload(elements: list) -> dict:
    return {"data": {"Catalog": {"searchStore": {"elements": elements}}}}


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def response(url: str, body: object, status: int = 200) -> FetchResult:
    data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    return FetchResult(url, status=status, body=data,
                       headers={"Content-Type": "application/json"})


class EpicHandlerTests(unittest.TestCase):
    def run_fetch(self, http, url=None, headers=None):
        return asyncio.run(epic.fetch(http, url or epic.EPIC_URL, headers=headers))

    def test_current_and_upcoming_giveaways_are_normalized(self):
        current_start = -3_600.0
        upcoming_start = 2 * 86_400.0
        elements = [
            element("current", "Current Game", "current-game",
                    current=[offer(current_start, 86_400.0)],
                    description="Current giveaway"),
            element("upcoming", "Upcoming Game", "upcoming-game",
                    upcoming=[offer(upcoming_start, 9 * 86_400.0)],
                    description="Upcoming giveaway"),
            element("paid", "Paid Game", "paid-game",
                    current=[offer(-3_600.0, 86_400.0, discount=40)]),
            element("ended", "Ended Game", "ended-game",
                    current=[offer(-172_800.0, -86_400.0)]),
        ]
        http = FakeHttp([response(epic.EPIC_URL, payload(elements))])
        with patch.object(epic.time, "time", return_value=NOW):
            feed = self.run_fetch(http)

        self.assertEqual(feed.title, tr("source_type_epic"))
        self.assertEqual([item["title"] for item in feed.items], [
            f"Current Game - {tr('game_deals_free')}",
            f"Upcoming Game - {tr('game_deals_free')}",
        ])
        first, second = feed.items
        self.assertEqual(first["guid"], f"epic:free:current:{int(NOW + current_start)}")
        self.assertEqual(first["published"], NOW + current_start)
        self.assertIn(f"/p/current-game", first["url"])
        self.assertTrue(first["url"].startswith(
            f"https://store.epicgames.com/{epic._locale()}/"))
        self.assertIn("Current giveaway", first["summary"])
        self.assertIn(
            tr("epic_free_until", date=datetime.fromtimestamp(
                NOW + 86_400.0, timezone.utc).date().isoformat()),
            first["summary"])
        self.assertEqual(second["guid"], f"epic:free:upcoming:{int(NOW + upcoming_start)}")
        self.assertIn(
            tr("epic_free_between",
               start=datetime.fromtimestamp(NOW + upcoming_start, timezone.utc).date().isoformat(),
               end=datetime.fromtimestamp(NOW + 9 * 86_400.0, timezone.utc).date().isoformat()),
            second["summary"])

        url, options = http.calls[0]
        parts = urlsplit(url)
        self.assertEqual(parts.hostname, "store-site-backend-static-ipv4.ak.epicgames.com")
        query = parse_qs(parts.query)
        self.assertEqual(query["country"], ["US"])
        self.assertEqual(query["allowCountries"], ["US"])
        self.assertEqual(query["locale"], [epic._locale()])
        self.assertEqual(options["headers"]["Accept"], "application/json")

    def test_invalid_product_slug_falls_back_to_url_slug_or_free_games_page(self):
        with patch.object(epic, "_locale", return_value="en-US"):
            self.assertEqual(
                epic._store_url({"productSlug": "[]",
                                 "urlSlug": "holidaysale-mysterygame-2026"}),
                "https://store.epicgames.com/en-US/p/holidaysale-mysterygame-2026")
            self.assertEqual(
                epic._store_url({"productSlug": "fortnite/home"}),
                "https://store.epicgames.com/en-US/p/fortnite")
            self.assertEqual(
                epic._store_url({"productSlug": "[]", "urlSlug": "[]"}),
                "https://store.epicgames.com/en-US/free-games")

    def test_invalid_payload_and_source_are_reported_with_stable_errors(self):
        http = FakeHttp([response(epic.EPIC_URL, {"data": {}})])
        with self.assertRaises(HandlerError) as raised:
            self.run_fetch(http)
        self.assertEqual(str(raised.exception), "invalid Epic API response")

        with self.assertRaises(HandlerError) as raised:
            self.run_fetch(FakeHttp([]), url="https://example.test/feed")
        self.assertEqual(str(raised.exception), "invalid Epic source URL")

    def test_http_failure_is_reported_by_the_shared_checker(self):
        http = FakeHttp([response(epic.EPIC_URL, b"", status=503)])
        with self.assertRaises(HandlerError) as raised:
            self.run_fetch(http)
        self.assertEqual(str(raised.exception), "HTTP 503")


if __name__ == "__main__":
    unittest.main()
