#!/usr/bin/env python3
"""Pre-trade Solana filter: GET /v1/check/{mint} with X-API-Key, or keyless as a named open-source integration. Exit 0 pass, 2 blocked."""
from __future__ import annotations

import argparse, json, math, os, sys, urllib.error, urllib.request
from urllib.parse import urlsplit
from pathlib import Path

BASE, MAX_SCORE, MAX_TOP10 = "https://mindthemint.com", 25, 80.0

class CheckError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message

def _detail(body):
    try:
        detail = json.loads(body).get("detail", body)
    except json.JSONDecodeError:
        return body.strip() or "request failed"
    if isinstance(detail, list):
        return "; ".join(i.get("msg") if isinstance(i, dict) else str(i) for i in detail)
    return str(detail)

def incomplete_reasons(payload):
    """Why a 200 body is not a full check. Treat any reason as "check unavailable", never as a pass.

    Same rule as the pre-buy module and gate.py. "holder_data" is the optional third-party holder
    report: it is not required when Mind the Mint's own holder data is present.
    """
    if not isinstance(payload, dict):
        return ["not a JSON object"]
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    own = str(data.get("holders_source") or "").startswith("solana_rpc")
    out = []
    sources = payload.get("sources")
    if not isinstance(sources, dict) or not sources:
        out.append("sources missing")
    else:
        out += [f"{k} {v}" for k, v in sources.items() if v != "ok" and not (k == "holder_data" and own)]
        out += [f"{k} missing" for k in ("solana_rpc", "market_data") if k not in sources]
    flags = payload.get("flags")
    if not isinstance(flags, list):
        out.append("flags missing")
    else:
        for f in flags:
            code = f.get("code") if isinstance(f, dict) else None
            if not isinstance(code, str):
                out.append("flag malformed")
            elif code.upper().endswith("_UNAVAILABLE"):
                out.append(code)
    h = payload.get("heuristics") if isinstance(payload.get("heuristics"), dict) else {}
    if not isinstance(h.get("mint_authority_active"), bool) or not isinstance(h.get("freeze_authority_active"), bool):
        out.append("authority not checked")
    hc = payload.get("holder_clustering")
    if hc is not None and (not isinstance(hc, dict) or hc.get("status") == "unchecked"):
        out.append("holder clustering unchecked")
    return out

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

def check_base_url(base_url):
    """https://host[:port] only (http only for local testing). Raises CheckError otherwise."""
    raw = str(base_url or "").rstrip("/")
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        parts.port  # raises on a bad port
    except ValueError:
        raise CheckError(None, "base_url is not a valid URL") from None
    if parts.username or parts.password or "@" in parts.netloc:
        raise CheckError(None, "base_url must not contain user info")
    if parts.path or parts.query or parts.fragment:
        raise CheckError(None, "base_url must be scheme://host[:port] only")
    if (parts.scheme == "https" and host) or (parts.scheme == "http" and host in _LOCAL_HOSTS):
        return raw
    raise CheckError(None, "base_url must be https (http only for 127.0.0.1, ::1 or localhost)")

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise CheckError(code, "redirect refused: the check URL must answer directly")

def _urlopen(req, timeout):
    """urlopen that never follows a redirect (an https to http downgrade is refused)."""
    return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)

def fetch_check(mint, api_key, base_url=BASE, integration=None):
    """With api_key, a paid or trial check. Without it, integration names your project for the capped free tier."""
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    elif integration:
        headers["X-MTM-Integration"] = integration
    req = urllib.request.Request(f"{check_base_url(base_url)}/v1/check/{mint}", headers=headers)
    try:
        with _urlopen(req, timeout=60) as res:
            payload = json.loads(res.read(1_000_000).decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read(65_536).decode(errors="replace")
        err = CheckError(exc.code, _detail(raw))
        err.capped = exc.code == 429 and ((exc.headers or {}).get("X-MTM-Free-Tier") == "capped" or "free_tier_capped" in raw)
        raise err from exc
    except CheckError:
        raise
    except urllib.error.URLError as exc:
        raise CheckError(None, f"could not reach Mind the Mint: {exc.reason}") from exc
    except (ValueError, OSError) as exc:
        raise CheckError(None, f"bad response from Mind the Mint: {type(exc).__name__}") from exc
    if not isinstance(payload, dict) or payload.get("mint") != mint:
        raise CheckError(None, "check unavailable: response is not for this mint")
    return payload

def evaluate(payload, max_risk_score=MAX_SCORE, block_mint=True, block_freeze=True, max_top10_pct=MAX_TOP10):
    """Raises CheckError (never another error) when the body is unusable: do not trade on it."""
    try:
        return _evaluate(payload, max_risk_score, block_mint, block_freeze, max_top10_pct)
    except CheckError:
        raise
    except Exception as exc:  # any malformed body is "check unavailable"
        raise CheckError(None, f"check unavailable: malformed response ({type(exc).__name__})") from None

def _evaluate(payload, max_risk_score, block_mint, block_freeze, max_top10_pct):
    if not isinstance(payload, dict):
        raise CheckError(None, "check unavailable: response is not a JSON object")
    raw = payload.get("risk_score")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or not 0 <= raw <= 100:
        raise CheckError(None, "check unavailable: risk_score is not a number from 0 to 100")
    missing = incomplete_reasons(payload)
    if missing:
        raise CheckError(None, "check unavailable: incomplete data (" + ", ".join(missing[:4]) + ")")
    h = payload.get("heuristics") or {}
    score = int(raw) if float(raw).is_integer() else raw
    mint_a, freeze_a = h.get("mint_authority_active"), h.get("freeze_authority_active")
    top10 = h.get("top10_holder_pct")
    if top10 is not None:
        if isinstance(top10, bool) or not isinstance(top10, (int, float)) or not math.isfinite(top10) or not 0 <= top10 <= 100:
            raise CheckError(None, "check unavailable: top10_holder_pct is not a number from 0 to 100")
        top10 = float(top10)
    reasons = []
    if score >= max_risk_score:
        reasons.append(f"risk_score {score} is at or above max {max_risk_score}")
    if block_mint and mint_a is True:
        reasons.append("mint authority is active")
    if block_freeze and freeze_a is True:
        reasons.append("freeze authority is active")
    if top10 is not None and top10 > max_top10_pct:
        reasons.append(f"top10_holder_pct {top10:.2f} exceeds max {max_top10_pct:g}")
    pay = payload.get("payment") or {}
    return {
        "passed": not reasons, "reasons": reasons, "mint": payload.get("mint"),
        "symbol": payload.get("symbol"), "name": payload.get("name"), "risk_score": score,
        "risk_level": payload.get("risk_level"), "mint_authority_active": mint_a,
        "freeze_authority_active": freeze_a, "top10_holder_pct": top10,
        "credits_remaining": pay.get("credits_remaining"), "summary": payload.get("summary"),
    }

def format_decision(d, max_risk_score=MAX_SCORE, max_top10_pct=MAX_TOP10):
    def auth(v):
        return "active" if v is True else "inactive" if v is False else "unknown"
    label = (d.get("symbol") or d.get("name") or "token").strip()
    top = "unknown" if d["top10_holder_pct"] is None else f"{d['top10_holder_pct']:.2f}"
    lines = [
        f"{'PASS' if d['passed'] else 'BLOCKED'}  {label} ({d.get('mint')})",
        f"  risk_score        {d['risk_score']} {d.get('risk_level') or ''}  (block at {max_risk_score}+)",
        f"  mint_authority    {auth(d['mint_authority_active'])}",
        f"  freeze_authority  {auth(d['freeze_authority_active'])}",
        f"  top10_holder_pct  {top}  (max {max_top10_pct:g})",
    ]
    if d.get("credits_remaining") is not None:
        lines.append(f"  credits_remaining {d['credits_remaining']}")
    if d["reasons"]:
        lines += ["  reasons:"] + [f"    - {r}" for r in d["reasons"]]
    if d.get("summary"):
        lines.append(f"  summary: {d['summary']}")
    return "\n".join(lines)

def _env_bool(name, default):
    raw = os.environ.get(name)
    return default if not (raw or "").strip() else raw.strip().lower() in {"1", "true", "yes", "on"}

def main(argv=None):
    p = argparse.ArgumentParser(description="Pre-trade filter for GET https://mindthemint.com/v1/check/{mint}")
    p.add_argument("mint", nargs="?")
    p.add_argument("--max-risk-score", type=int, default=int(os.environ.get("MINDTHEMINT_MAX_RISK_SCORE") or MAX_SCORE))
    p.add_argument("--max-top10-pct", type=float, default=float(os.environ.get("MINDTHEMINT_MAX_TOP10_PCT") or MAX_TOP10))
    p.add_argument("--allow-mint-authority", action="store_true", default=not _env_bool("MINDTHEMINT_BLOCK_MINT_AUTHORITY", True))
    p.add_argument("--allow-freeze-authority", action="store_true", default=not _env_bool("MINDTHEMINT_BLOCK_FREEZE_AUTHORITY", True))
    p.add_argument("--base-url", default=os.environ.get("MINDTHEMINT_BASE_URL") or BASE)
    p.add_argument("--integration", default=os.environ.get("MINDTHEMINT_INTEGRATION") or "",
                   help="Project name for the keyless free tier, used only when no API key is set")
    p.add_argument("--fixture", help="Saved check JSON (dry run, no API call)")
    a = p.parse_args(argv)
    if a.fixture:
        payload = json.loads(Path(a.fixture).read_text())
    else:
        key = (os.environ.get("MTM_API_KEY") or os.environ.get("MINDTHEMINT_API_KEY") or "").strip()
        integration = (a.integration or "").strip()
        if not a.mint:
            print("error: mint is required unless --fixture is set", file=sys.stderr)
            return 1
        if not key and not integration:
            print("error: missing MTM_API_KEY (or set MINDTHEMINT_INTEGRATION for the capped free tier). "
                  "Get a free 100-check trial key at https://mindthemint.com/docs (POST /v1/trial-key) "
                  "or inside a web check on https://mindthemint.com.", file=sys.stderr)
            return 1
        try:
            payload = fetch_check(a.mint, key, base_url=a.base_url, integration=integration)
        except CheckError as exc:
            hint = ""
            if exc.status in {401, 402}:
                hint = " Check MTM_API_KEY, or get a free trial key at https://mindthemint.com/docs."
            elif exc.status == 429:
                hint = (" The free tier daily cap was reached. Do not trade unchecked: retry after the reset or use an API key."
                        if getattr(exc, "capped", False) else " The API asked you to slow down. Retry in a little while.")
            status = f"HTTP {exc.status} " if exc.status is not None else ""
            print(f"error: {status}{exc.message}{hint}", file=sys.stderr)
            return 1
    try:
        d = evaluate(payload, a.max_risk_score, not a.allow_mint_authority, not a.allow_freeze_authority, a.max_top10_pct)
    except CheckError as exc:
        print(f"error: {exc.message}. Treat the token as not checked.", file=sys.stderr)
        return 1
    print(format_decision(d, a.max_risk_score, a.max_top10_pct))
    return 0 if d["passed"] else 2

if __name__ == "__main__":
    sys.exit(main())
