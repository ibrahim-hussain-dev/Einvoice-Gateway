import os
import threading
from types import SimpleNamespace
from unittest import mock, skipUnless

from django.core.cache import cache
from django.core.checks import run_checks
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from api import throttling
from api.auth import ApiPrincipal
from tests.helpers import make_unit, payload, with_key
from units.models import ApiKey

LIMITS = dict(RATE_LIMIT_READ_PER_MINUTE=5, RATE_LIMIT_WRITE_PER_MINUTE=3)
T0 = 1_800_000_000 - (1_800_000_000 % 60)  # the start of a window, so the arithmetic below is easy to read


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter", **LIMITS)
class RateLimitApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.clock = Clock(T0 + 10)
        patcher = mock.patch("api.throttling._now", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.unit = make_unit("A")
        _, self.raw = ApiKey.create_for(self.unit, "one")
        self.http = APIClient()
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}

    def post(self, n, auth=None):
        return self.http.post("/v1/invoices", payload(f"INV-{n}"), format="json", HTTP_IDEMPOTENCY_KEY=f"k-{n}", **(auth or self.auth))

    def get(self, auth=None):
        return self.http.get("/v1/invoices", **(auth or self.auth))

    def test_requests_under_the_limit_pass_and_say_how_much_is_left(self):
        first = self.post(1)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first["X-RateLimit-Limit"], "3")
        self.assertEqual(first["X-RateLimit-Remaining"], "2")
        self.assertEqual(first["X-RateLimit-Reset"], "50")  # 10 seconds into the window
        self.assertEqual(self.post(2)["X-RateLimit-Remaining"], "1")
        self.assertEqual(self.post(3)["X-RateLimit-Remaining"], "0")

    def test_the_request_over_the_limit_gets_429_with_retry_after_and_the_usual_error_shape(self):
        for n in range(1, 4):
            self.assertEqual(self.post(n).status_code, 201)
        over = self.post(4)
        self.assertEqual(over.status_code, 429)
        self.assertEqual(over["Retry-After"], "50")
        self.assertEqual(over["X-RateLimit-Remaining"], "0")
        body = over.json()["error"]
        self.assertEqual(body["code"], "throttled")
        self.assertIn("50 seconds", body["message"])
        self.assertEqual(body["details"], [])

    def test_a_rejected_request_does_nothing(self):
        for n in range(1, 4):
            self.post(n)
        self.post(4)
        self.assertEqual(self.get().json()["count"], 3)

    def test_the_window_resets(self):
        for n in range(1, 5):
            self.post(n)
        self.clock.now = T0 + 59.5
        self.assertEqual(self.post(5).status_code, 429)
        self.clock.now = T0 + 60
        again = self.post(5)
        self.assertEqual(again.status_code, 201)
        self.assertEqual(again["X-RateLimit-Remaining"], "2")

    def test_retry_after_is_at_least_one_second_and_never_zero(self):
        self.clock.now = T0 + 59.9
        for n in range(1, 5):
            last = self.post(n)
        self.assertEqual(last.status_code, 429)
        self.assertEqual(last["Retry-After"], "1")

    def test_each_key_has_its_own_budget(self):
        _, other = ApiKey.create_for(self.unit, "two")  # same unit, different key
        other_auth = {"HTTP_AUTHORIZATION": f"Bearer {other}"}
        for n in range(1, 5):
            self.post(n)
        self.assertEqual(self.post(5).status_code, 429)
        self.assertEqual(self.post(6, auth=other_auth).status_code, 201)

    def test_reads_and_writes_have_separate_budgets(self):
        for n in range(1, 5):
            self.post(n)
        self.assertEqual(self.post(5).status_code, 429)
        for _ in range(5):
            self.assertEqual(self.get().status_code, 200)
        self.assertEqual(self.get().status_code, 429)
        self.assertEqual(self.post(99, auth=None).status_code, 429)

    def test_an_idempotent_replay_uses_the_budget_like_any_other_request(self):
        self.post(1)
        replay = self.post(1)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay["X-RateLimit-Remaining"], "1")

    def test_a_limit_of_zero_turns_it_off(self):
        with override_settings(RATE_LIMIT_WRITE_PER_MINUTE=0):
            for n in range(1, 8):
                response = self.post(n)
                self.assertEqual(response.status_code, 201)
            self.assertNotIn("X-RateLimit-Limit", response)

    def test_a_cache_outage_lets_requests_through_and_logs_it(self):
        with mock.patch("api.throttling.cache.add", side_effect=ConnectionError("redis is down")):
            with self.assertLogs("api.throttling", level="WARNING") as logs:
                for n in range(1, 7):
                    self.assertEqual(self.post(n).status_code, 201)
        self.assertIn("redis is down", logs.output[0])

    def test_a_counter_that_expires_between_add_and_incr_is_started_again(self):
        real_incr = cache.incr
        calls = []

        def incr(key, delta=1):
            calls.append(key)
            if len(calls) == 1:
                raise ValueError("Key not found")
            return real_incr(key, delta)

        with mock.patch("api.throttling.cache.incr", side_effect=incr):
            self.assertEqual(self.post(1).status_code, 201)
        self.assertEqual(len(calls), 2)

    def test_requests_without_a_valid_key_are_not_counted_and_get_no_headers(self):
        for _ in range(10):
            response = self.http.get("/v1/invoices", HTTP_AUTHORIZATION="Bearer egw_wrong")
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("X-RateLimit-Limit", response)

    def test_health_checks_are_not_limited(self):
        for _ in range(20):
            self.assertEqual(self.http.get("/healthz").status_code, 200)

    def test_webhook_endpoints_share_the_same_limits(self):
        for _ in range(5):
            self.assertEqual(self.http.get("/v1/webhooks", **self.auth).status_code, 200)
        self.assertEqual(self.http.get("/v1/webhooks", **self.auth).status_code, 429)


class RateLimitCheckTests(SimpleTestCase):
    def test_warns_when_limits_would_be_counted_per_process(self):
        with override_settings(DEBUG=False, **LIMITS):
            ids = [m.id for m in run_checks()]
        self.assertIn("api.W001", ids)

    def test_quiet_in_development_with_a_shared_cache_or_with_limits_off(self):
        with override_settings(DEBUG=True, **LIMITS):
            self.assertNotIn("api.W001", [m.id for m in run_checks()])
        with override_settings(DEBUG=False, RATE_LIMIT_READ_PER_MINUTE=0, RATE_LIMIT_WRITE_PER_MINUTE=0, RATE_LIMIT_PDF_PER_MINUTE=0):
            self.assertNotIn("api.W001", [m.id for m in run_checks()])
        shared = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": "redis://localhost:1/0"}}
        with override_settings(DEBUG=False, CACHES=shared, **LIMITS):
            self.assertNotIn("api.W001", [m.id for m in run_checks()])


@skipUnless(os.environ.get("TEST_REDIS_URL"), "set TEST_REDIS_URL (a throwaway Redis database, it is flushed) to run this")
class RedisRateLimitTests(SimpleTestCase):
    """The same limiter against a real Redis, with many threads at once. CI runs this."""

    def setUp(self):
        redis = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": os.environ["TEST_REDIS_URL"]}}
        override = override_settings(CACHES=redis, RATE_LIMIT_WRITE_PER_MINUTE=10, RATE_LIMIT_READ_PER_MINUTE=10)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("api.throttling._now", Clock(T0 + 1))
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_request(self, method="POST", key_hash="a" * 64):
        principal = ApiPrincipal(unit=None, api_key=SimpleNamespace(key_hash=key_hash))
        return SimpleNamespace(user=principal, method=method, _request=SimpleNamespace())

    def test_parallel_requests_never_get_more_than_the_limit(self):
        results, lock = [], threading.Lock()

        def hit():
            allowed = throttling.ApiKeyRateThrottle().allow_request(self.fake_request(), None)
            with lock:
                results.append(allowed)

        threads = [threading.Thread(target=hit) for _ in range(60)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 60)
        self.assertEqual(results.count(True), 10)

    def test_counters_of_different_keys_and_scopes_are_separate(self):
        throttle = throttling.ApiKeyRateThrottle
        for _ in range(10):
            self.assertTrue(throttle().allow_request(self.fake_request("POST", "a" * 64), None))
        self.assertFalse(throttle().allow_request(self.fake_request("POST", "a" * 64), None))
        self.assertTrue(throttle().allow_request(self.fake_request("POST", "b" * 64), None))
        self.assertTrue(throttle().allow_request(self.fake_request("GET", "a" * 64), None))
