"""Mind the Mint pre-buy check for pumpfun-bonkfun-bot (community module, opt-in).

Save this file next to your bots/ folder and list it under filters.checks:

    filters:
      checks:
        - module: mindthemint_check:MindTheMintCheck
          required: true         # skip the buy when the check is unavailable (default)
          max_risk_score: 60     # skip coins scoring at or above this (0 to 100)
          timeout: 10.0          # seconds; a first check of a new mint can take several seconds
          budget: 11.0           # keep above timeout

Auth, in this order:
  1. MTM_API_KEY in the environment (or api_key_env pointing at another variable):
     paid or free trial key, sent as X-API-Key.
  2. No key: the capped free tier for open-source integrations, sent with
     X-MTM-Integration: <integration> (default "pumpfun-bonkfun-bot").

When the check cannot answer, it raises CheckUnavailable and the bot's own
`required` setting decides:
  required: true  (default here)  the coin is skipped ("could not decide").
  required: false                 the coin goes through with no check (fail open).
"Cannot answer" means: timeout, network error, any non 200 status, the free tier
cap (429, logged loudly with the reset time), a malformed body, a response for a
different mint, or INCOMPLETE DATA (solana_rpc or market_data not "ok" or missing,
any other source not "ok", a *_UNAVAILABLE or malformed flag, mint or freeze
authority not checked, holder clustering unchecked). An incomplete response is
never treated as a pass. One exception: "holder_data" is the optional third-party
holder report and may be down when Mind the Mint's own holder data is present
(data.holders_source starts with "solana_rpc"). gate.py and the starter clients
use the same rule.

Skip rate on brand new coins: about 1 in 6 (5 of 30 checks across two samples).
On 20 saved live answers for pump.fun coins under 6 minutes old (28 Nov 2026,
re-scored with the current scorer), 3 were incomplete. On 10 live free-tier
checks of fresh pump.fun coins under 6 minutes old (3 Dec 2026), 2 were
incomplete. In all 5, every visible holder was the bonding curve. Timeouts are
extra. Watch your own logs.

The score is a heuristic risk screen, not financial advice and not a buy signal.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import aiohttp

try:  # inside the bot
    from trading.checks import CheckContext, CheckUnavailable, PreBuyCheck
except ImportError:  # standalone use and tests outside the bot tree
    class CheckUnavailable(Exception):  # type: ignore[no-redef]  # noqa: N818
        pass

    class PreBuyCheck:  # type: ignore[no-redef]
        name = ""
        reads_chain = False
        required_by_default = True

    CheckContext = Any  # type: ignore[misc,assignment]

__version__ = "0.2.1"

log = logging.getLogger("mindthemint_check")

_DEFAULT_BASE = "https://mindthemint.com"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
_FLAG_RE = re.compile(r"[^A-Z0-9_]")
_B58 = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_MAX_BODY = 1_000_000
_MAX_COOLDOWN = 86_400


def _clean_flag(code: Any) -> str:
    """Flag codes go into a log line; keep them short and plain."""
    return _FLAG_RE.sub("", str(code).upper())[:40] or "FLAG"


def _check_base_url(base_url: Any) -> str:
    raw = str(base_url).rstrip("/")
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        port = parts.port  # raises on a bad port
    except ValueError:
        raise ValueError("base_url is not a valid URL") from None
    del port
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("base_url must not contain user info")
    if parts.query or parts.fragment or parts.path not in ("",):
        raise ValueError("base_url must be scheme://host[:port] only")
    if parts.scheme == "https" and host:
        return raw
    if parts.scheme == "http" and host in _LOCAL_HOSTS:
        return raw
    raise ValueError("base_url must be https (http is allowed only for 127.0.0.1, ::1 or localhost testing)")


# One shared rule for "incomplete data" (also in gate.py and both starter clients; keep them in step).
# Required sources: every key in "sources" must be "ok", and solana_rpc and market_data must be there.
# One exception: "holder_data" is the optional third-party holder report. It is not required when Mind
# the Mint's own holder data is present (data.holders_source starts with "solana_rpc"). If our own
# holder data is missing, the server also adds HOLDER_DATA_UNAVAILABLE, which is incomplete anyway.
REQUIRED_SOURCES = ("solana_rpc", "market_data")
OPTIONAL_SOURCE = "holder_data"


def _own_holder_data(data: dict[str, Any]) -> bool:
    d = data.get("data")
    src = d.get("holders_source") if isinstance(d, dict) else None
    return isinstance(src, str) and src.startswith("solana_rpc")


def incomplete_reasons(data: dict[str, Any]) -> list[str]:
    """Why a 200 body is not a complete answer. Empty list means complete."""
    bad: list[str] = []
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        bad.append("sources missing")
    else:
        own = _own_holder_data(data)
        for k, v in sources.items():
            if v != "ok" and not (k == OPTIONAL_SOURCE and own):
                bad.append(f"source {_clean_flag(k).lower()} not ok")
        bad += [f"source {k} missing" for k in REQUIRED_SOURCES if k not in sources]
    flags = data.get("flags")
    if not isinstance(flags, list):
        bad.append("flags missing")
    else:
        for f in flags:
            code = f.get("code") if isinstance(f, dict) else None
            if not isinstance(code, str):
                bad.append("flag malformed")
            elif code.upper().endswith("_UNAVAILABLE"):
                bad.append(_clean_flag(code))
    h = data.get("heuristics")
    if (not isinstance(h, dict) or not isinstance(h.get("mint_authority_active"), bool)
            or not isinstance(h.get("freeze_authority_active"), bool)):
        bad.append("authority not checked")
    hc = data.get("holder_clustering")
    if hc is not None and (not isinstance(hc, dict) or hc.get("status") == "unchecked"):
        bad.append("holder clustering unchecked")
    return bad


class MindTheMintCheck(PreBuyCheck):
    """Skip a coin when its Mind the Mint risk score is at or above `max_risk_score`."""

    name = "mindthemint"
    reads_chain = True  # makes a network call, so it runs once, just before the buy
    required_by_default = True  # an unavailable check skips the buy unless the YAML says required: false

    def __init__(
        self,
        max_risk_score: int = 60,
        timeout: float = 10.0,
        api_key_env: str = "MTM_API_KEY",
        integration: str = "pumpfun-bonkfun-bot",
        base_url: str = _DEFAULT_BASE,
        max_flags_in_reason: int = 4,
        **removed: Any,
    ) -> None:
        if "fail_open" in removed:
            raise ValueError("fail_open was removed in 0.2.0: use the bot's required: false to let coins through "
                             "when the check is unavailable (required: true, the default, skips them)")
        if removed:
            raise ValueError(f"unknown option(s): {', '.join(sorted(removed))}")
        if isinstance(max_risk_score, bool) or not isinstance(max_risk_score, int) or not 1 <= max_risk_score <= 100:
            raise ValueError(f"max_risk_score must be a whole number from 1 to 100, not {max_risk_score!r}")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.1 <= timeout <= 30:
            raise ValueError(f"timeout must be seconds between 0.1 and 30, not {timeout!r}")
        if not _NAME_RE.fullmatch(str(integration)):
            raise ValueError("integration must be 3 to 40 chars: lowercase letters, digits, dot, dash, underscore")
        self.max_risk = max_risk_score
        self.timeout = float(timeout)
        self.api_key_env = api_key_env
        self.integration = integration
        self.base_url = _check_base_url(base_url)
        self.max_flags = max(0, int(max_flags_in_reason))
        self.last_result: dict[str, Any] | None = None  # for logging or tests; never holds the key
        self._capped_until = 0.0  # monotonic time; free tier cap cooldown
        self._capped_label = ""

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": f"mindthemint-check/{__version__}"}
        key = os.environ.get(self.api_key_env, "").strip()
        if key:
            headers["X-API-Key"] = key
        else:
            headers["X-MTM-Integration"] = self.integration
            headers["User-Agent"] += f" mtm-integration/{self.integration}"
        return headers

    def _note_cap(self, retry_after: Any, body: Any) -> str:
        try:
            wait = int(float(retry_after))
        except (TypeError, ValueError):
            wait = 60
        wait = min(max(wait, 1), _MAX_COOLDOWN)
        self._capped_until = time.monotonic() + wait
        cap = body.get("cap") if isinstance(body, dict) else None
        cap = re.sub(r"[^a-z_]", "", str(cap or "unknown"))[:40]
        until = datetime.fromtimestamp(time.time() + wait, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        self._capped_label = f"free tier cap reached ({cap}) until {until}"
        log.error(
            "mindthemint: %s. The check is unavailable until then: with required: true (default) buys are "
            "SKIPPED, with required: false coins go through UNCHECKED. Set MTM_API_KEY for more volume.",
            self._capped_label,
        )
        return self._capped_label

    async def fetch(self, mint: str) -> dict[str, Any]:
        """One check. Raises CheckUnavailable unless it gets a complete 200 answer for this mint."""
        if not (32 <= len(mint) <= 48) or not set(mint) <= _B58:
            raise CheckUnavailable("not a base58 mint")
        if time.monotonic() < self._capped_until:
            raise CheckUnavailable(self._capped_label)
        url = f"{self.base_url}/v1/check/{mint}"
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=self._headers(), allow_redirects=False) as res:
                    if res.content_length is not None and res.content_length > _MAX_BODY:
                        raise CheckUnavailable("response too large")
                    raw = await res.content.read(_MAX_BODY + 1)
                    if len(raw) > _MAX_BODY:
                        raise CheckUnavailable("response too large")
                    if res.status == 429:
                        body = None
                        try:
                            body = json.loads(raw)
                        except ValueError:
                            pass
                        if res.headers.get("X-MTM-Free-Tier") == "capped" or (
                            isinstance(body, dict) and body.get("error") == "free_tier_capped"
                        ):
                            raise CheckUnavailable(self._note_cap(res.headers.get("Retry-After"), body))
                        raise CheckUnavailable("HTTP 429 rate limited")
                    if res.status != 200:
                        raise CheckUnavailable(f"HTTP {res.status}")
                    try:
                        data = json.loads(raw)
                    except ValueError:
                        raise CheckUnavailable("response is not JSON") from None
        except CheckUnavailable:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise CheckUnavailable(f"timeout after {self.timeout:g}s") from None
        except Exception as exc:  # noqa: BLE001
            raise CheckUnavailable(type(exc).__name__) from None
        return self.validate(data, mint)

    @staticmethod
    def validate(data: Any, mint: str | None = None) -> dict[str, Any]:
        """Accept only a complete answer: a finite risk_score 0 to 100, for this mint, with every source ok."""
        if not isinstance(data, dict):
            raise CheckUnavailable("unexpected response")
        score = data.get("risk_score")
        if (isinstance(score, bool) or not isinstance(score, (int, float))
                or not math.isfinite(score) or not 0 <= score <= 100):
            raise CheckUnavailable("unexpected risk_score")
        if mint is not None and data.get("mint") != mint:
            raise CheckUnavailable("response is for a different mint")
        bad = incomplete_reasons(data)
        if bad:
            raise CheckUnavailable("incomplete data: " + ", ".join(bad[:6]))
        return data

    def decide(self, data: Any, mint: str | None = None) -> str | None:
        """Offline decision on a response body, as check() makes it. Raises CheckUnavailable on an unusable body."""
        return self.reason_for(self.validate(data, mint))

    def reason_for(self, data: dict[str, Any]) -> str | None:
        score = data["risk_score"]
        if score < self.max_risk:
            return None
        flags = data.get("flags") if isinstance(data.get("flags"), list) else []
        parts = []
        for f in flags[: self.max_flags]:
            if isinstance(f, dict):
                pts = f.get("points")
                pts_s = (f" +{int(pts)}" if isinstance(pts, (int, float)) and not isinstance(pts, bool)
                         and math.isfinite(pts) else "")
                parts.append(f"{_clean_flag(f.get('code'))}{pts_s}")
        version = str(data.get("scorer_version") or "")[:40]
        version = re.sub(r"[^A-Za-z0-9./_-]", "", version)
        why = ", ".join(parts) if parts else "no flags listed"
        shown = int(score) if float(score).is_integer() else round(float(score), 1)
        return f"risk {shown}/100 at or above {self.max_risk} ({why}) [{version or 'unknown scorer'}]"

    async def check(self, coin: Any, ctx: CheckContext) -> str | None:  # noqa: ARG002
        mint = str(getattr(coin, "mint", "") or "")
        self.last_result = None
        try:
            data = await asyncio.wait_for(self.fetch(mint), timeout=self.timeout + 0.25)
        except CheckUnavailable as exc:
            if not str(exc).startswith("free tier cap reached"):
                log.warning("mindthemint: check unavailable (%s)", exc)
            raise
        except (asyncio.TimeoutError, TimeoutError):
            log.warning("mindthemint: check unavailable (timeout after %ss)", self.timeout)
            raise CheckUnavailable(f"timeout after {self.timeout:g}s") from None
        except Exception as exc:  # noqa: BLE001
            log.warning("mindthemint: check unavailable (%s)", type(exc).__name__)
            raise CheckUnavailable(type(exc).__name__) from None
        self.last_result = {"risk_score": data["risk_score"], "scorer_version": data.get("scorer_version")}
        return self.reason_for(data)
