import asyncio
import os
import socket
import threading
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web

from app.services.http_client import (FetchResult, HttpClient, _DaemonResolver,
                                      _PublicResolver, _resolve_addresses,
                                      basic_auth_headers)


class HttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_reachability_accepts_any_reachable_endpoint_without_body_reads(self):
        calls, closed = [], []

        @asynccontextmanager
        async def head(url, **kwargs):
            calls.append((url, kwargs))
            try:
                if "gstatic" in url:
                    raise OSError("unavailable")
                yield SimpleNamespace(status=204)
            finally:
                closed.append(url)

        http = HttpClient()
        with patch.object(http, "session", new_callable=AsyncMock,
                          return_value=SimpleNamespace(head=head)):
            self.assertTrue(await http.reachable())
        self.assertEqual(len(calls), 3)
        self.assertCountEqual(closed, [url for url, _ in calls])
        self.assertTrue(all(kwargs["allow_redirects"] is False for _, kwargs in calls))
        self.assertTrue(all(url.startswith("https://") for url, _ in calls))
        self.assertTrue(all("proxy" in kwargs and "proxy_headers" in kwargs
                            for _, kwargs in calls))

    async def test_reachability_status_policy_does_not_follow_redirects(self):
        http = HttpClient()
        for status in (200, 204, 301, 302, 307, 403, 404, 500, 503):
            @asynccontextmanager
            async def head(url, **kwargs):
                yield SimpleNamespace(status=status)

            with self.subTest(status=status), patch.object(
                    http, "session", new_callable=AsyncMock,
                    return_value=SimpleNamespace(head=head)):
                self.assertEqual(await http.reachable(), status in (200, 204, 403, 404))

    async def test_reachability_all_transport_errors_return_false(self):
        @asynccontextmanager
        async def head(url, **kwargs):
            raise OSError("offline")
            yield

        http = HttpClient()
        with patch.object(http, "session", new_callable=AsyncMock,
                          return_value=SimpleNamespace(head=head)):
            self.assertFalse(await http.reachable())

    async def test_reachability_has_one_deadline_and_cleans_up_all_attempts(self):
        closed = []

        @asynccontextmanager
        async def head(url, **kwargs):
            try:
                await asyncio.Event().wait()
                yield
            finally:
                closed.append(url)

        http = HttpClient()
        before = asyncio.get_running_loop().time()
        with patch.object(http, "session", new_callable=AsyncMock,
                          return_value=SimpleNamespace(head=head)):
            self.assertFalse(await http.reachable(timeout=0.02))
        self.assertLess(asyncio.get_running_loop().time() - before, 0.5)
        self.assertEqual(len(closed), 3)

    async def test_reachability_success_cancels_slow_endpoints(self):
        closed = []

        @asynccontextmanager
        async def head(url, **kwargs):
            try:
                if "cloudflare" not in url:
                    await asyncio.Event().wait()
                yield SimpleNamespace(status=200)
            finally:
                closed.append(url)

        http = HttpClient()
        with patch.object(http, "session", new_callable=AsyncMock,
                          return_value=SimpleNamespace(head=head)):
            self.assertTrue(await asyncio.wait_for(http.reachable(), 0.5))
        self.assertEqual(len(closed), 3)

    async def test_reachability_cancellation_is_not_offline_result(self):
        arrived = asyncio.Event()
        closed = []

        @asynccontextmanager
        async def head(url, **kwargs):
            try:
                arrived.set()
                await asyncio.Event().wait()
                yield
            finally:
                closed.append(url)

        http = HttpClient()
        with patch.object(http, "session", new_callable=AsyncMock,
                          return_value=SimpleNamespace(head=head)):
            task = asyncio.create_task(http.reachable())
            await arrived.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(closed), 3)

    async def test_response_size_limit(self):
        async def feed(request):
            return web.Response(body=b"123456")

        app = web.Application()
        app.router.add_get("/feed", feed)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        result = await http.fetch(f"http://127.0.0.1:{port}/feed", max_bytes=5)
        self.assertEqual(result.error, "response too large")
        self.assertEqual(result.body, b"")

    async def test_retries_transient_status_with_retry_after_then_succeeds(self):
        hits = []

        async def feed(request):
            hits.append(request.path)
            if len(hits) < 3:
                return web.Response(status=503, headers={"Retry-After": "0"})
            return web.Response(body=b"ok")

        app = web.Application()
        app.router.add_get("/feed", feed)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        with patch("app.services.http_client.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await http.fetch(f"http://127.0.0.1:{port}/feed")
        self.assertTrue(result.ok)
        self.assertEqual(result.body, b"ok")
        self.assertEqual(len(hits), 3)
        self.assertEqual(sleep.await_count, 2)

    async def test_article_redirect_resolves_relative_location_and_keeps_charset_header(self):
        calls = []

        async def first(request):
            calls.append(request.path)
            raise web.HTTPFound(location="article")

        async def article(request):
            calls.append(request.path)
            return web.Response(text="<html><body>Текст</body></html>", content_type="text/html", charset="utf-8")

        app = web.Application()
        app.router.add_get("/first", first)
        app.router.add_get("/article", article)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        result = await http.fetch_text(base + "/first")
        self.assertTrue(result.ok)
        self.assertEqual(result.url, base + "/article")
        self.assertEqual(calls, ["/first", "/article"])
        self.assertIn("charset=utf-8", result.headers["content-type"])
        self.assertIn("Текст", result.body.decode("utf-8"))

    async def test_redirect_keeps_conditional_headers_for_retries(self):
        seen = []
        article_hits = 0

        async def first(request):
            seen.append((request.path, request.headers.get("If-None-Match"),
                         request.headers.get("If-Modified-Since")))
            raise web.HTTPFound(location="article")

        async def article(request):
            nonlocal article_hits
            article_hits += 1
            if article_hits == 1:
                return web.Response(status=503)
            return web.Response(text="ok")

        application = web.Application()
        application.router.add_get("/first", first)
        application.router.add_get("/article", article)
        runner = web.AppRunner(application)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        etag = '"v1"'
        modified = "Mon, 01 Jan 2024 00:00:00 GMT"
        with patch("app.services.http_client.asyncio.sleep", new_callable=AsyncMock):
            result = await http.fetch(base + "/first", etag=etag,
                                      last_modified=modified)
        self.assertTrue(result.ok)
        first_hits = [entry for entry in seen if entry[0] == "/first"]
        self.assertEqual(len(first_hits), 2)
        self.assertTrue(all(entry[1] == etag and entry[2] == modified
                            for entry in first_hits))

    async def test_authorization_is_dropped_on_cross_origin_redirect(self):
        seen = []

        async def first(request):
            seen.append(request.headers.get("Authorization"))
            raise web.HTTPFound(location=f"http://127.0.0.1:{self._other_port}/final")

        async def final(request):
            seen.append(request.headers.get("Authorization"))
            return web.Response(text="ok")

        first_app, second_app = web.Application(), web.Application()
        first_app.router.add_get("/first", first)
        second_app.router.add_get("/final", final)
        runners = [web.AppRunner(first_app), web.AppRunner(second_app)]
        sites = []
        for runner in runners:
            await runner.setup()
            self.addAsyncCleanup(runner.cleanup)
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            sites.append(site)
        self._other_port = sites[1]._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{sites[0]._server.sockets[0].getsockname()[1]}"
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        token = basic_auth_headers("user", "secret")["Authorization"]
        result = await http.fetch(base + "/first", headers={"Authorization": token})
        self.assertTrue(result.ok)
        self.assertEqual(seen, [token, None])

    async def test_fetch_text_sends_headers_to_initial_origin(self):
        seen = []

        async def article(request):
            seen.append(request.headers.get("Authorization"))
            return web.Response(text="<html><body>ok</body></html>")

        application = web.Application()
        application.router.add_get("/article", article)
        runner = web.AppRunner(application)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        token = basic_auth_headers("user", "secret")["Authorization"]
        result = await http.fetch_text(base + "/article", headers={"Authorization": token})
        self.assertTrue(result.ok)
        self.assertEqual(seen, [token])

    async def test_article_unsafe_urls_and_redirects_never_reach_http(self):
        http = HttpClient(allow_private_hosts=True)
        for url in ("file:///secret", "https://user:secret@example.test/", "https://@example.test/",
                    "https://example.test:99999/", "https://example.test/a b", "https://"):
            with self.subTest(url=url), patch.object(http, "fetch", new_callable=AsyncMock) as fetch:
                result = await http.fetch_text(url)
                self.assertEqual(result.error, "invalid article URL")
                fetch.assert_not_called()
        for location in ("file:///secret", "https://user:secret@example.test/private", "javascript:bad()"):
            with self.subTest(location=location), patch.object(http, "fetch", new_callable=AsyncMock) as fetch:
                fetch.return_value = FetchResult(url="https://example.test/start", status=302,
                                                 headers={"location": location})
                result = await http.fetch_text("https://example.test/start")
                self.assertEqual(result.error, "invalid article URL")
                self.assertEqual(fetch.await_count, 1)

    async def test_article_redirect_count_and_entire_request_time_are_bounded(self):
        http = HttpClient(allow_private_hosts=True)
        response = FetchResult(url="https://example.test/loop", status=302, headers={"location": "/loop"})
        with patch.object(http, "fetch", new_callable=AsyncMock, return_value=response) as fetch:
            result = await http.fetch_text("https://example.test/loop")
            self.assertIsNotNone(result.error)
            self.assertEqual(fetch.await_count, 6)

        async def slow_fetch(*args, **kwargs):
            await asyncio.sleep(1)

        with patch.object(http, "fetch", side_effect=slow_fetch):
            result = await http.fetch_text("https://example.test/slow", timeout=0.01)
            self.assertEqual(result.error, "article request timed out")

    async def test_fetch_has_one_deadline_across_retries(self):
        calls = 0

        async def slow_once(*args, **kwargs):
            nonlocal calls
            calls += 1
            await asyncio.sleep(1)
            return FetchResult(url=args[0], status=503, headers={"retry-after": "1"})

        http = HttpClient(allow_private_hosts=True)
        with patch.object(http, "_fetch_once", side_effect=slow_once):
            before = asyncio.get_running_loop().time()
            result = await http.fetch("https://example.test/feed", timeout=0.03)
        self.assertEqual(result.error, "request timed out")
        self.assertLess(asyncio.get_running_loop().time() - before, 0.5)
        self.assertEqual(calls, 1)

    async def test_fetch_external_cancellation_propagates(self):
        started = asyncio.Event()

        async def blocked_once(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        http = HttpClient(allow_private_hosts=True)
        with patch.object(http, "_fetch_once", side_effect=blocked_once):
            task = asyncio.create_task(http.fetch("https://example.test/feed", timeout=10))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_public_resolver_accepts_aiohttp_resolve_results(self):
        class FakeResolver:
            def __init__(self, host):
                self.host = host

            async def resolve(self, host, port=0, family=socket.AF_INET):
                return [{"hostname": host, "host": self.host, "port": port,
                         "family": family, "proto": socket.SOCK_STREAM, "flags": 0}]

            async def close(self):
                pass

        resolver = _PublicResolver(FakeResolver("93.184.216.34"))
        infos = await resolver.resolve("example.test")
        self.assertEqual(infos[0]["host"], "93.184.216.34")
        await resolver.close()

        resolver = _PublicResolver(FakeResolver("127.0.0.1"))
        with self.assertRaises(OSError):
            await resolver.resolve("example.test")
        await resolver.close()

    async def test_connector_uses_daemon_resolver_result_contract(self):
        resolver = _DaemonResolver()
        connector = aiohttp.TCPConnector(resolver=resolver)
        self.addAsyncCleanup(connector.close)
        infos = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                  ("93.184.216.34", 443))]
        with patch("app.services.http_client.socket.getaddrinfo", return_value=infos):
            hosts = await connector._resolve_host("example.test", 443)
        self.assertEqual(len(hosts), 1)
        self.assertEqual(hosts[0]["hostname"], "example.test")
        self.assertEqual(hosts[0]["host"], "93.184.216.34")
        self.assertEqual(hosts[0]["port"], 443)

    async def test_dns_timeout_does_not_wait_for_blocked_resolver_thread(self):
        started = threading.Event()
        release = threading.Event()
        resolver_thread = []

        def blocked_resolver(*args, **kwargs):
            resolver_thread.append(threading.current_thread())
            started.set()
            release.wait(5)
            return []

        with patch("app.services.http_client.socket.getaddrinfo", side_effect=blocked_resolver):
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(_resolve_addresses("example.test", 443), 0.02)
            finally:
                release.set()
        self.assertTrue(started.is_set())
        self.assertTrue(resolver_thread[0].daemon)

    async def test_private_and_local_targets_are_blocked_by_default(self):
        with patch.dict(os.environ, {"KOALA_ALLOW_PRIVATE_HTTP": "0"}):
            http = HttpClient()
            self.addAsyncCleanup(http.close)
            result = await http.fetch("http://169.254.169.254/latest/meta-data/")
            self.assertEqual(result.error, "blocked or invalid URL")
            result = await http.post_json("http://127.0.0.1/internal", {})
            self.assertEqual(result.error, "blocked or invalid URL")

    def test_basic_auth_headers_are_locally_generated(self):
        self.assertEqual(basic_auth_headers("user", "secret"),
                         {"Authorization": "Basic dXNlcjpzZWNyZXQ="})
        self.assertEqual(basic_auth_headers("", "secret"), {})

    async def test_offline_mode_blocks_requests_and_connectivity_probe(self):
        settings = Mock()
        settings.get.side_effect = lambda key, default=None: (
            True if key == "offline_mode" else default)
        with patch("app.services.http_client.SETTINGS", settings):
            http = HttpClient()
            self.addAsyncCleanup(http.close)
            result = await http.fetch("https://example.test/feed")
            self.assertEqual(result.error, "offline mode")
            result = await http.post_json("https://example.test/api", {})
            self.assertEqual(result.error, "offline mode")

            with patch.object(http, "session", new_callable=AsyncMock) as session:
                self.assertFalse(await http.reachable())
                session.assert_not_awaited()

    async def test_proxy_and_custom_user_agent_are_applied(self):
        values = {
            "proxy_enabled": True, "proxy_url": "http://proxy.test:8080",
            "proxy_username": "user", "proxy_password": "secret",
            "custom_user_agent": "KoalaTest/1.0",
        }
        settings = Mock()
        settings.get.side_effect = lambda key, default=None: values.get(key, default)
        with patch("app.services.http_client.SETTINGS", settings):
            http = HttpClient()
            self.addAsyncCleanup(http.close)
            self.assertEqual(http._user_agent, "KoalaTest/1.0")
            self.assertEqual(http._proxy_url, "http://proxy.test:8080")
            self.assertEqual(http._proxy_auth, "Basic dXNlcjpzZWNyZXQ=")
            session = await http.session()
            self.assertEqual(session.headers["User-Agent"], "KoalaTest/1.0")
            options = http._request_options()
            self.assertEqual(options["proxy"], "http://proxy.test:8080")
            self.assertEqual(options["proxy_headers"],
                             {"Proxy-Authorization": "Basic dXNlcjpzZWNyZXQ="})


if __name__ == "__main__":
    unittest.main()
