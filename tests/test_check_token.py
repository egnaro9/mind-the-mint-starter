#!/usr/bin/env python3
"""Unit tests for the Mind the Mint pre-trade filter, using live API response shapes."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
# Offline guard: a request that escapes a mock goes to a dead proxy, never to the live API.
os.environ.update(HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost")
sys.path.insert(0, str(ROOT / "python"))

import check_token as ct  # noqa: E402

JUP = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
FIXTURE = ROOT / "tests" / "fixtures" / "jup_pass.json"
SCORE_INTERPRETATION = (
    "0 = fewer on-chain/market risk signals, 100 = more risk signals. "
    "This is a heuristic screen, not financial advice and not a buy signal."
)


def sample(**overrides):
    """A CheckResponse-shaped body, matching live GET /v1/check/{mint} JSON."""
    body = {
        "mint": JUP,
        "symbol": "JUP",
        "name": "Jupiter",
        "risk_score": 23,
        "risk_level": "low",
        "score_interpretation": SCORE_INTERPRETATION,
        "flags": [
            {
                "code": "MINT_AUTHORITY_REVOKED",
                "severity": "info",
                "points": 0,
                "detail": "Mint authority is null; supply cannot be increased via the mint authority.",
            },
            {
                "code": "FREEZE_AUTHORITY_REVOKED",
                "severity": "info",
                "points": 0,
                "detail": "Freeze authority is null; holders cannot be frozen via the freeze authority.",
            },
        ],
        "heuristics": {
            "mint_authority_active": False,
            "freeze_authority_active": False,
            "top10_holder_pct": 64.61111522508793,
            "pool_or_curve_pct": 0.0,
            "liquidity_usd": 3542157.68,
            "pair_age_hours": 24744.18534056593,
            "lp_locked_pct": None,
            "token_program": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "dangerous_extensions": [],
        },
        "data": {
            "mint_authority": None,
            "freeze_authority": None,
            "supply_raw": "6861485609826921",
            "decimals": 6,
            "token_program": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "top10_holder_pct": 64.61111522508793,
            "liquidity_usd": 3542157.68,
        },
        "sources": {"solana_rpc": "ok", "market_data": "ok", "holder_data": "ok"},
        "checked_at": "2026-11-27T15:11:07.998566+00:00",
        "payment": {
            "gating": "key",
            "charged": True,
            "credits_remaining": 99,
            "trial": True,
            "credits_expire_at": None,
            "plan": None,
        },
        "summary": "Mint and freeze authorities are inactive. This is not a buy signal.",
        "summary_source": "ai",
        "holder_clustering": {"status": "bundled", "signals": ["near_identical_balances"]},
        "score_history": {"previous_score": 30, "change": -7},
    }
    for key, value in overrides.items():
        if key in {"heuristics", "data", "payment", "sources"} and isinstance(value, dict):
            merged = dict(body[key])
            merged.update(value)
            body[key] = merged
        else:
            body[key] = value
    return body


def _clean_env(**extra):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("MINDTHEMINT_") and key != "MTM_API_KEY"
    }
    env.update(extra)
    return env


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args) -> bool:
        return False


def urlopen_ok(payload):
    body = json.dumps(payload).encode()

    def opener(req, timeout=None):
        return FakeResponse(body)

    return opener


def urlopen_http(status: int, payload, headers=None):
    raw = json.dumps(payload).encode()

    def opener(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, status, "error", headers or {}, io.BytesIO(raw))

    return opener


class EvaluateTests(unittest.TestCase):
    def test_clean_pass(self):
        decision = ct.evaluate(sample())
        self.assertTrue(decision["passed"])
        self.assertEqual(decision["reasons"], [])
        self.assertEqual(decision["risk_score"], 23)
        self.assertEqual(decision["credits_remaining"], 99)

    def test_high_risk_score_block(self):
        decision = ct.evaluate(sample(risk_score=72, risk_level="high"))
        self.assertFalse(decision["passed"])
        self.assertTrue(any("risk_score 72" in r for r in decision["reasons"]))

    def test_active_mint_authority_block(self):
        decision = ct.evaluate(sample(heuristics={"mint_authority_active": True}))
        self.assertFalse(decision["passed"])
        self.assertIn("mint authority is active", decision["reasons"])

    def test_active_freeze_authority_block(self):
        decision = ct.evaluate(sample(heuristics={"freeze_authority_active": True}))
        self.assertFalse(decision["passed"])
        self.assertIn("freeze authority is active", decision["reasons"])

    def test_top10_concentration_block(self):
        decision = ct.evaluate(sample(heuristics={"top10_holder_pct": 91.2}))
        self.assertFalse(decision["passed"])
        self.assertTrue(any("top10_holder_pct" in r for r in decision["reasons"]))

    def test_score_at_threshold_is_blocked(self):
        decision = ct.evaluate(sample(risk_score=25), max_risk_score=25)
        self.assertFalse(decision["passed"])

    def test_allow_flags_skip_authority_blocks(self):
        payload = sample(heuristics={"mint_authority_active": True, "freeze_authority_active": True})
        decision = ct.evaluate(payload, block_mint=False, block_freeze=False)
        self.assertTrue(decision["passed"])


class FetchAndCliTests(unittest.TestCase):
    def test_fetch_sends_x_api_key_and_path(self):
        captured = {}
        payload = sample()

        def opener(req, timeout=None):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            return FakeResponse(json.dumps(payload).encode())

        with mock.patch.object(ct, "_urlopen", opener):
            body = ct.fetch_check(JUP, "test-key-not-real")
        self.assertEqual(captured["url"], f"https://mindthemint.com/v1/check/{JUP}")
        self.assertEqual(captured["headers"].get("x-api-key"), "test-key-not-real")
        self.assertEqual(body["risk_score"], 23)
        self.assertIn("heuristics", body)
        self.assertIn("mint_authority_active", body["heuristics"])

    def _capture(self, **kw):
        captured = {}

        def opener(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            return FakeResponse(json.dumps(sample()).encode())

        with mock.patch.object(ct, "_urlopen", opener):
            ct.fetch_check(JUP, **kw)
        return captured["headers"]

    def test_keyless_sends_integration_header_only(self):
        h = self._capture(api_key="", integration="my-bot")
        self.assertEqual(h.get("x-mtm-integration"), "my-bot")
        self.assertNotIn("x-api-key", h)

    def test_key_wins_over_integration(self):
        h = self._capture(api_key="test-key-not-real", integration="my-bot")
        self.assertEqual(h.get("x-api-key"), "test-key-not-real")
        self.assertNotIn("x-mtm-integration", h)

    def test_cli_keyless_with_integration_env(self):
        env = dict(_clean_env(), MINDTHEMINT_INTEGRATION="my-bot")
        seen = {}

        def fake_fetch(mint, key, base_url=ct.BASE, integration=None):
            seen.update(key=key, integration=integration)
            return sample()

        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(ct, "fetch_check", fake_fetch), \
                mock.patch("sys.stdout", new=io.StringIO()):
            code = ct.main([JUP])
        self.assertEqual(code, 0)
        self.assertEqual(seen, {"key": "", "integration": "my-bot"})

    def test_missing_api_key_error(self):
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            with mock.patch("sys.stderr", new=io.StringIO()):
                code = ct.main([JUP])
        self.assertEqual(code, 1)

    def test_missing_api_key_message(self):
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            with mock.patch("sys.stderr", new=io.StringIO()) as err:
                ct.main([JUP])
        text = err.getvalue()
        self.assertIn("missing MTM_API_KEY", text)
        self.assertIn("https://mindthemint.com/docs", text)
        self.assertIn("POST /v1/trial-key", text)

    def test_http_401_handling(self):
        # Live /v1/credits returns 401 {"detail":"X-API-Key header required."}
        # The filter treats 401 on /v1/check the same way.
        opener = urlopen_http(401, {"detail": "X-API-Key header required."})
        with mock.patch.object(ct, "_urlopen", opener):
            with self.assertRaises(ct.CheckError) as ctx:
                ct.fetch_check(JUP, "test-key-not-real")
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(ctx.exception.message, "X-API-Key header required.")

        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_API_KEY="test-key-not-real"), clear=True):
            with mock.patch.object(ct, "_urlopen", opener):
                with mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", err.getvalue())
        self.assertIn("X-API-Key header required.", err.getvalue())

    def test_http_429_handling(self):
        opener = urlopen_http(429, {
            "detail": "You are checking a lot right now. Please slow down and try again in a little while. Website checks stay free."
        })
        with mock.patch.object(ct, "_urlopen", opener):
            with self.assertRaises(ct.CheckError) as ctx:
                ct.fetch_check(JUP, "test-key-not-real")
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("slow down", ctx.exception.message)

        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_API_KEY="test-key-not-real"), clear=True):
            with mock.patch.object(ct, "_urlopen", opener):
                with mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 429", err.getvalue())
        self.assertIn("slow down", err.getvalue())

    def test_http_402_on_check_without_key(self):
        # Live GET /v1/check/{mint} returns 402 when no key is sent and no integration name.
        opener = urlopen_http(402, {"detail": "The API requires a prepaid API key with credits."})
        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_INTEGRATION="my-bot"), clear=True):
            with mock.patch.object(ct, "_urlopen", opener):
                with mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 402", err.getvalue())

    def test_critic_l12_unknown_key_is_401(self):
        # Live GET /v1/check/{mint} returns 401 for an unknown key (critic L12), not 402.
        opener = urlopen_http(401, {"detail": "Unknown API key."})
        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_API_KEY="test-key-not-real"), clear=True):
            with mock.patch.object(ct, "_urlopen", opener):
                with mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", err.getvalue())
        self.assertIn("Unknown API key", err.getvalue())

    def _cli(self, payload, **env):
        env = _clean_env(**(env or {"MINDTHEMINT_INTEGRATION": "my-bot"}))
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(ct, "_urlopen", urlopen_ok(payload)):
                with mock.patch("sys.stdout", new=io.StringIO()) as out, mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        return code, out.getvalue(), err.getvalue()

    def test_critic_h1_degraded_body_is_not_a_pass(self):
        d = json.loads((ROOT / "tests" / "fixtures" / "degraded_body.json").read_text())
        d["mint"] = JUP
        code, out, err = self._cli(d)
        self.assertEqual(code, 1)
        self.assertNotIn("PASS", out)
        self.assertIn("incomplete data", err)

    def test_critic_h1_each_incomplete_signal(self):
        for over in (
            {"sources": {"market_data": "error"}},
            {"sources": {"holder_data": "skipped"}},
            {"heuristics": {"mint_authority_active": None}},
            {"flags": [{"code": "HOLDER_DATA_UNAVAILABLE", "points": 0}]},
        ):
            with self.subTest(over=over):
                with self.assertRaises(ct.CheckError):
                    ct.evaluate(sample(risk_score=5, **over))
                self.assertEqual(self._cli(sample(risk_score=5, **over))[0], 1)

    def test_critic_score_types(self):
        self.assertFalse(ct.evaluate(sample(risk_score=85.0))["passed"])
        self.assertTrue(ct.evaluate(sample(risk_score=24.9))["passed"])
        for bad in ("85", None, True, 150, float("nan")):
            with self.subTest(bad=bad), self.assertRaises(ct.CheckError):
                ct.evaluate(sample(risk_score=bad))

    def test_other_mint_is_not_a_pass(self):
        self.assertEqual(self._cli(sample(risk_score=5, mint="DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"))[0], 1)

    def test_critic_h2_capped_429_is_named(self):
        opener = urlopen_http(429, {"detail": "Free tier: daily cap reached.", "error": "free_tier_capped", "cap": "global_day"},
                              headers={"X-MTM-Free-Tier": "capped", "Retry-After": "60"})
        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_INTEGRATION="my-bot"), clear=True):
            with mock.patch.object(ct, "_urlopen", opener):
                with mock.patch("sys.stderr", new=io.StringIO()) as err:
                    code = ct.main([JUP])
        self.assertEqual(code, 1)
        self.assertIn("daily cap was reached", err.getvalue())
        self.assertIn("Do not trade unchecked", err.getvalue())

    def test_cli_pass_and_block_with_mocked_http(self):
        with mock.patch.dict(os.environ, _clean_env(MTM_API_KEY="test-key-not-real"), clear=True):
            with mock.patch.object(ct, "_urlopen", urlopen_ok(sample())):
                with mock.patch("sys.stdout", new=io.StringIO()) as out:
                    code = ct.main([JUP])
        self.assertEqual(code, 0)
        self.assertIn("PASS", out.getvalue())
        self.assertIn("23", out.getvalue())

        with mock.patch.dict(os.environ, _clean_env(MINDTHEMINT_API_KEY="test-key-not-real"), clear=True):
            with mock.patch.object(ct, "_urlopen", urlopen_ok(sample(risk_score=88, risk_level="critical"))):
                with mock.patch("sys.stdout", new=io.StringIO()) as out:
                    code = ct.main([JUP])
        self.assertEqual(code, 2)
        self.assertIn("BLOCKED", out.getvalue())

    def test_fixture_dry_run_pass(self):
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            with mock.patch("sys.stdout", new=io.StringIO()) as out:
                code = ct.main(["--fixture", str(FIXTURE)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("PASS", text)
        self.assertIn("JUP", text)
        self.assertIn("23", text)

    def test_live_fixture_matches_expected_schema_keys(self):
        payload = json.loads(FIXTURE.read_text())
        for key in (
            "mint", "symbol", "name", "risk_score", "risk_level", "score_interpretation",
            "flags", "heuristics", "data", "sources", "checked_at", "payment", "summary",
        ):
            self.assertIn(key, payload)
        for key in (
            "mint_authority_active", "freeze_authority_active", "top10_holder_pct",
            "liquidity_usd", "pair_age_hours", "lp_locked_pct", "token_program",
            "dangerous_extensions",
        ):
            self.assertIn(key, payload["heuristics"])
        flag = payload["flags"][0]
        self.assertEqual(set(flag), {"code", "severity", "points", "detail"})



PARITY = json.loads((ROOT / "tests" / "fixtures" / "parity_corpus.json").read_text())


class CriticRound2Tests(unittest.TestCase):
    def test_n1_n5_shared_incomplete_rule(self):
        """Same corpus and verdicts as the pre-buy module and gate.py."""
        for case in PARITY:
            with self.subTest(case["name"]):
                if case["expect"] == "complete":
                    ct.evaluate(case["body"], 101, False, False, 101.0)
                else:
                    with self.assertRaises(ct.CheckError):
                        ct.evaluate(case["body"], 101, False, False, 101.0)

    def test_n1_fresh_pumpfun_own_holders_passes(self):
        body = PARITY[0]["body"]
        self.assertEqual(body["sources"]["holder_data"], "http_400")
        self.assertTrue(ct.evaluate(body, 60, True, True, 101.0)["passed"])

    def test_n5_redirect_refused(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Redir(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/v1/check/x")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Redir)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(ct.CheckError) as ctx:
                ct.fetch_check(JUP, "", base_url=f"http://127.0.0.1:{srv.server_port}", integration="my-bot")
            self.assertIn("redirect", ctx.exception.message)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_n5_strict_base_url(self):
        for bad in ["http://evil.example", "https://u@mtm.invalid", "https://mtm.invalid/x", "https://mtm.invalid?x=1",
                    "file:///etc/passwd", "https://mtm.invalid#f", "ftp://mtm.invalid", "https://mtm.invalid:99999"]:
            with self.subTest(bad), mock.patch.object(ct, "_urlopen", side_effect=AssertionError("no request")):
                with self.assertRaises(ct.CheckError) as ctx:
                    ct.fetch_check(JUP, "k", base_url=bad)
                self.assertIn("base_url", ctx.exception.message)
        self.assertEqual(ct.check_base_url("https://mindthemint.com/"), "https://mindthemint.com")
        self.assertEqual(ct.check_base_url("http://127.0.0.1:8080"), "http://127.0.0.1:8080")

    def test_n5_evaluate_raises_checkerror_only(self):
        for over in ({"heuristics": {"mint_authority_active": False, "freeze_authority_active": False, "top10_holder_pct": "abc"}},
                     {"heuristics": {"mint_authority_active": False, "freeze_authority_active": False, "top10_holder_pct": float("nan")}},
                     {"payment": "x"}):
            with self.subTest(over):
                with self.assertRaises(ct.CheckError):
                    ct.evaluate(sample(**over))
        with self.assertRaises(ct.CheckError):
            ct.evaluate(["not", "a", "dict"])

    def test_n9_mtm_api_key_is_read(self):
        seen = {}

        def fake_fetch(mint, key, base_url=ct.BASE, integration=None):
            seen["key"] = key
            return sample()

        for name in ("MTM_API_KEY", "MINDTHEMINT_API_KEY"):
            with self.subTest(name), mock.patch.dict(os.environ, _clean_env(**{name: "test-key-not-real"}), clear=True), \
                    mock.patch.object(ct, "fetch_check", fake_fetch), mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(ct.main([JUP]), 0)
                self.assertEqual(seen["key"], "test-key-not-real")

if __name__ == "__main__":
    unittest.main()
