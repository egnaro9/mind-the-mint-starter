"""Mind the Mint pre-buy check for pumpfun-bonkfun-bot (community module, opt-in).

Save this file next to your bots/ folder and list it under filters.checks:

    filters:
      checks:
        - module: mindthemint_check:MindTheMintCheck
          max_risk_score: 60     # skip coins scoring at or above this (0 to 100)
          timeout: 6.0           # seconds; keep it under the entry budget
          budget: 7.0            # a first check of a new mint can take a few seconds

Auth, in this order:
  1. MTM_API_KEY in the environment (or api_key_env pointing at another variable):
     paid or free trial key, sent as X-API-Key.
  2. No key: the capped free tier for open-source integrations, sent with
     X-MTM-Integration: <integration> (default "pumpfun-bonkfun-bot").

Fail open: if Mind the Mint is slow, down, rate limited, out of credits, or returns
something unexpected, the coin is let through and a warning is logged. The bot is
never blocked by this check unless you set fail_open: false.

The score is a heuristic risk screen, not financial advice and not a buy signal.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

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

__version__ = "0.1.0"

log = logging.getLogger("mindthemint_check")

_DEFAULT_BASE = "https://mindthemint.com"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
_FLAG_RE = re.compile(r"[^A-Z0-9_]")
_B58 = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def _clean_flag(code: Any) -> str:
    """Flag codes go into a log line; keep them short and plain."""
    return _FLAG_RE.sub("", str(code).upper())[:40] or "FLAG"


class MindTheMintCheck(PreBuyCheck):
    """Skip a coin when its Mind the Mint risk score is at or above `max_risk_score`."""

    name = "mindthemint"
    reads_chain = True  # makes a network call, so it runs once, just before the buy
    required_by_default = False

    def __init__(
        self,
        max_risk_score: int = 60,
        timeout: float = 6.0,
        api_key_env: str = "MTM_API_KEY",
        integration: str = "pumpfun-bonkfun-bot",
        base_url: str = _DEFAULT_BASE,
        fail_open: bool = True,
        max_flags_in_reason: int = 4,
    ) -> None:
        if isinstance(max_risk_score, bool) or not isinstance(max_risk_score, int) or not 1 <= max_risk_score <= 100:
            raise ValueError(f"max_risk_score must be a whole number from 1 to 100, not {max_risk_score!r}")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.1 <= timeout <= 30:
            raise ValueError(f"timeout must be seconds between 0.1 and 30, not {timeout!r}")
        if not _NAME_RE.fullmatch(str(integration)):
            raise ValueError("integration must be 3 to 40 chars: lowercase letters, digits, dot, dash, underscore")
        if not str(base_url).startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ValueError("base_url must be https (http is allowed only for localhost testing)")
        self.max_risk = max_risk_score
        self.timeout = float(timeout)
        self.api_key_env = api_key_env
        self.integration = integration
        self.base_url = str(base_url).rstrip("/")
        self.fail_open = bool(fail_open)
        self.max_flags = max(0, int(max_flags_in_reason))
        self.last_result: dict[str, Any] | None = None  # for logging or tests; never holds the key

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": f"mindthemint-check/{__version__}"}
        key = os.environ.get(self.api_key_env, "").strip()
        if key:
            headers["X-API-Key"] = key
        else:
            headers["X-MTM-Integration"] = self.integration
            headers["User-Agent"] += f" mtm-integration/{self.integration}"
        return headers

    async def fetch(self, mint: str) -> dict[str, Any]:
        """One check. Raises CheckUnavailable on anything but a well-formed 200."""
        if not (32 <= len(mint) <= 48) or not set(mint) <= _B58:
            raise CheckUnavailable("not a base58 mint")
        url = f"{self.base_url}/v1/check/{mint}"
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=self._headers(), allow_redirects=False) as res:
                    if res.status != 200:
                        raise CheckUnavailable(f"HTTP {res.status}")
                    if res.content_length is not None and res.content_length > 1_000_000:
                        raise CheckUnavailable("response too large")
                    data = await res.json(content_type=None)
        except CheckUnavailable:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise CheckUnavailable("timeout") from None
        except Exception as exc:  # noqa: BLE001
            raise CheckUnavailable(type(exc).__name__) from None
        return self.validate(data, mint)

    @staticmethod
    def validate(data: Any, mint: str | None = None) -> dict[str, Any]:
        """Accept only a JSON object with an integer risk_score from 0 to 100, for the mint we asked about."""
        score = data.get("risk_score") if isinstance(data, dict) else None
        if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 100:
            raise CheckUnavailable("unexpected response")
        if mint is not None and data.get("mint") != mint:
            raise CheckUnavailable("response is for a different mint")
        return data

    def decide(self, data: Any, mint: str | None = None) -> str | None:
        """Offline decision on a response body, exactly as check() makes it (fail open on a bad body)."""
        try:
            return self.reason_for(self.validate(data, mint))
        except CheckUnavailable:
            if self.fail_open:
                return None
            raise

    def reason_for(self, data: dict[str, Any]) -> str | None:
        score = data["risk_score"]
        if score < self.max_risk:
            return None
        flags = data.get("flags") if isinstance(data.get("flags"), list) else []
        parts = []
        for f in flags[: self.max_flags]:
            if isinstance(f, dict):
                pts = f.get("points")
                pts_s = f" +{int(pts)}" if isinstance(pts, (int, float)) and not isinstance(pts, bool) else ""
                parts.append(f"{_clean_flag(f.get('code'))}{pts_s}")
        version = str(data.get("scorer_version") or "")[:40]
        version = re.sub(r"[^A-Za-z0-9./_-]", "", version)
        why = ", ".join(parts) if parts else "no flags listed"
        return f"risk {score}/100 at or above {self.max_risk} ({why}) [{version or 'unknown scorer'}]"

    async def check(self, coin: Any, ctx: CheckContext) -> str | None:  # noqa: ARG002
        mint = str(getattr(coin, "mint", "") or "")
        try:
            data = await asyncio.wait_for(self.fetch(mint), timeout=self.timeout + 0.25)
        except (CheckUnavailable, asyncio.TimeoutError, TimeoutError) as exc:
            self.last_result = None
            if self.fail_open:
                log.warning("mindthemint: check unavailable (%s); letting the coin through", exc or "timeout")
                return None
            raise CheckUnavailable(str(exc) or "timeout") from None
        except Exception as exc:  # noqa: BLE001  # never stop the trader
            self.last_result = None
            if self.fail_open:
                log.warning("mindthemint: check failed (%s); letting the coin through", type(exc).__name__)
                return None
            raise CheckUnavailable(type(exc).__name__) from None
        self.last_result = {"risk_score": data["risk_score"], "scorer_version": data.get("scorer_version")}
        return self.reason_for(data)
