# Mind the Mint starter

A compact pre-trade filter for Solana bots. It calls the same check the
[Mind the Mint](https://mindthemint.com) website runs, then allows or blocks a
mint against your risk thresholds.

This is a heuristic screen, not financial advice, and not a buy or sell signal.

Suggested GitHub repo name: `mind-the-mint-starter`.

## Get a free API key

Website checks at [mindthemint.com](https://mindthemint.com) stay free and
unlimited, with no signup. The HTTP API is for bots and needs a key.

1. Get a free 100-check trial key (one key per network every 30 days):
   - Click **Get free 100-check key** at [mindthemint.com/docs](https://mindthemint.com/docs), or
   - Run a web check on [mindthemint.com](https://mindthemint.com) and issue a key from the API card, or
   - `curl -X POST https://mindthemint.com/v1/trial-key`
2. Export it in your shell. Do not commit the key.

```bash
export MINDTHEMINT_API_KEY="your_trial_key"
```

## Run the filter

Python 3.10+, standard library only:

```bash
python python/check_token.py JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN
```

TypeScript on Node 18+ (Node 22+ can run the `.ts` file directly):

```bash
cd typescript
node --experimental-strip-types checkToken.ts JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN
```

Dry run against a saved check body, with no API key and no credit use:

```bash
python python/check_token.py --fixture tests/fixtures/jup_pass.json
```

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Token passed your thresholds |
| 2 | Token was blocked |
| 1 | Error (missing key, HTTP 401/402/429, or a network failure) |

### Thresholds

Defaults match a cautious bot guard. Override with flags or env vars.

| Threshold | Default | Flag | Env var |
|-----------|---------|------|---------|
| Block when `risk_score` is at or above | 25 | `--max-risk-score` | `MINDTHEMINT_MAX_RISK_SCORE` |
| Block when mint authority is active | on | `--allow-mint-authority` | `MINDTHEMINT_BLOCK_MINT_AUTHORITY=0` |
| Block when freeze authority is active | on | `--allow-freeze-authority` | `MINDTHEMINT_BLOCK_FREEZE_AUTHORITY=0` |
| Block when top-10 holder % is above | 80 | `--max-top10-pct` | `MINDTHEMINT_MAX_TOP10_PCT` |

`MINDTHEMINT_BASE_URL` (or `--base-url`) defaults to `https://mindthemint.com`.

## Wire it into a Solana bot

Call the filter before you send a swap. Skip the trade when the process exits 2
(or when `decision["passed"]` is false).

```python
import os
from check_token import fetch_check, evaluate

mint = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
payload = fetch_check(mint, os.environ["MINDTHEMINT_API_KEY"])
decision = evaluate(payload)
if not decision["passed"]:
    print("skip trade:", "; ".join(decision["reasons"]))
    raise SystemExit(2)
# continue with your swap
```

Same idea in TypeScript:

```ts
import { fetchCheck, evaluate } from "./checkToken.ts";

const payload = await fetchCheck(mint, process.env.MINDTHEMINT_API_KEY!);
const decision = evaluate(payload, {
  maxRiskScore: 25,
  blockMint: true,
  blockFreeze: true,
  maxTop10Pct: 80,
});
if (!decision.passed) {
  console.log("skip trade:", decision.reasons.join("; "));
  process.exit(2);
}
```

## API contract

Verified from the live docs at [mindthemint.com/docs](https://mindthemint.com/docs),
`/openapi.json`, and a real JUP check captured on 27 November 2026.

- Check: `GET https://mindthemint.com/v1/check/{mint}`
- Auth header: `X-API-Key: YOUR_KEY` (Authorization Bearer is not accepted)
- Trial key: `POST https://mindthemint.com/v1/trial-key`
- Credits: `GET https://mindthemint.com/v1/credits` (also requires `X-API-Key`)

A successful check returns JSON with `mint`, `symbol`, `name`, `risk_score`
(0 to 100), `risk_level`, `flags[]` (`code`, `severity`, `points`, `detail`),
`heuristics` (`mint_authority_active`, `freeze_authority_active`,
`top10_holder_pct`, `liquidity_usd`, `pair_age_hours`, `lp_locked_pct`,
`token_program`, `dangerous_extensions`), `data`, `sources`, `checked_at`,
`payment`, and `summary`.

Error bodies use FastAPI's `{"detail": "..."}` shape:

- `402 Payment Required` on `/v1/check/{mint}` when the key is missing or unknown
- `401 Unauthorized` when `/v1/credits` is called without `X-API-Key`
- `429 Too Many Requests` when a client is asked to slow down
- `422` when the mint path parameter is the wrong length

## Captured dry-run output

Fixture `tests/fixtures/jup_pass.json` is shaped like a live API check of JUP
from 27 November 2026 (website result, with the API-key `payment` block). No
live key was used for this run:

```text
$ python python/check_token.py --fixture tests/fixtures/jup_pass.json
PASS  JUP (JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN)
  risk_score        23 low  (block at 25+)
  mint_authority    inactive
  freeze_authority  inactive
  top10_holder_pct  64.61  (max 80)
  credits_remaining 99
  summary: Top holders look like one entity split across wallets accounting for 64.61% of supply, and top 10 holders control 64.61%. Mint and freeze authorities are inactive, liquidity is 3.54 million USD, and pair age is 24744.19 hours. This is not a buy signal. The score does not cover the team, social channels, off-chain custody, or later changes to the mint.
```

A blocked dry run against the same schema, with a high score, active mint and
freeze authorities, and concentrated holders, exits 2:

```text
BLOCKED  JUP (JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN)
  risk_score        72 high  (block at 25+)
  mint_authority    active
  freeze_authority  active
  top10_holder_pct  91.20  (max 80)
  credits_remaining 99
  reasons:
    - risk_score 72 is at or above max 25
    - mint authority is active
    - freeze authority is active
    - top10_holder_pct 91.20 exceeds max 80
```

## Tests

```bash
python -m unittest tests.test_check_token -v
```

## License

MIT, Copyright (c) 2026 Erik Hill. Built by Erik Hill. Not financial advice.
