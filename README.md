# Mind the Mint starter

A compact pre-trade filter for Solana bots. It calls the same check the
[Mind the Mint](https://mindthemint.com) website runs, then allows or blocks a
mint against your risk thresholds.

This is a heuristic screen, not financial advice, and not a buy or sell signal.

## New to Solana rug checks?

If you are not sure what the flags mean, the [Solana rug check guide](https://mindthemint.com/solana-rug-check)
explains each signal in plain English: mint authority, freeze authority, top holder concentration, split or bundled
supply, liquidity, pair age, LP lock and Token-2022 extensions. It also has a free checker you can use without an
account, and it says plainly what a score cannot tell you.

The guide links to the [miss/hit ledger](https://mindthemint.com/ledger), which lists the rugs the score missed first.
Treat a score as one input, not as a verdict.

## Free options

Website checks at [mindthemint.com](https://mindthemint.com) stay free, with no
signup. The HTTP API has two free ways in.

### Open-source project? No key needed

Name your project in a header and the API checks for free, with no signup and
nothing to store. The free checks are capped per network and per day, and there
is one daily total shared by every keyless caller. When a cap is reached your
check is unavailable until the reset, so plan for it (see below).

```bash
export MINDTHEMINT_INTEGRATION="your-project-name"   # put your own project name
python python/check_token.py JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN
```

Or with curl:

```bash
curl -s -H "X-MTM-Integration: your-project-name" \
  https://mindthemint.com/v1/check/JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN
```

The name is 3 to 40 characters: letters, digits, dot, dash or underscore,
starting with a letter or digit. Uppercase is lowercased (`MyBot` is counted as
`mybot`). Placeholder names such as `your-project-name` are refused with `400`,
so put your own. If an API key is set, the key is used instead and the free
tier is not.

Free responses carry the same score and flags as a paid call; the `summary` is
the short rules sentence. Successful responses carry
`X-MTM-Free-Checks-Left-Today`, the checks left today for your own network.
When a cap is reached the API answers `429` with `Retry-After`, the header
`X-MTM-Free-Tier: capped`, and a JSON body with `"error": "free_tier_capped"`.
The full rules are at
[mindthemint.com/docs#free-tier](https://mindthemint.com/docs#free-tier).

Treat a `429`, a timeout, or an incomplete answer as "check unavailable" and
skip the trade. An answer is incomplete when `solana_rpc` or `market_data` in
`sources` is not `ok` (or missing), when another source is not `ok`, when a flag
ends in `_UNAVAILABLE` or is malformed, when an authority was not checked, or
when `holder_clustering.status` is `unchecked`. One exception: `holder_data` is
an optional third-party holder report, so it may be down when Mind the Mint's
own holder data is present (`data.holders_source` starts with `solana_rpc`).
The filter below, the pre-buy module and the docs snippet all use this same
rule. The filter does this for you and exits 1.

### Free API key

1. Get a free 100-check trial key (one key per IP every 30 days):
   - Click **Get free 100-check key** at [mindthemint.com/docs](https://mindthemint.com/docs), or
   - Run a web check on [mindthemint.com](https://mindthemint.com) and issue a key from the API card, or
   - `curl -X POST https://mindthemint.com/v1/trial-key`
2. Export it in your shell. Do not commit the key.

```bash
export MTM_API_KEY="YOUR_API_KEY"   # MINDTHEMINT_API_KEY is still read too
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
| 1 | Check unavailable: no key and no integration name, HTTP 400/401/402/429, a network failure, incomplete data, or an answer for another mint. Do not trade |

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

### pumpfun-bonkfun-bot: drop-in pre-buy check

For bots built on the open-source pumpfun-bonkfun-bot, a ready `PreBuyCheck`
module plugs into its check pipeline. Copy
[`integrations/pumpfun-bonkfun-bot/mindthemint_check.py`](integrations/pumpfun-bonkfun-bot/mindthemint_check.py)
next to your `bots/` folder and add it to your bot YAML:

```yaml
filters:
  checks:
    - module: mindthemint_check:MindTheMintCheck
      required: true       # skip the buy when the check is unavailable
      max_risk_score: 60   # skip at or above this score
      timeout: 10.0        # seconds; a first check of a new mint can take several seconds
      budget: 11.0         # keep above timeout
```

It skips a coin when the score is at or above `max_risk_score` and gives the
top flags as the reason. When the check is unavailable (timeout, error, a free
tier cap, or incomplete data) it raises, and the bot's own `required` setting
decides: `required: true` (the default for this check) skips the buy,
`required: false` lets the coin through unchecked. Choose `required: false`
only if you accept buying unchecked coins. When a free tier cap is reached the
module logs one ERROR line with the reset time and stops calling the API until
then. Set `MTM_API_KEY` to use a key instead of the free tier.

The first check of a mint takes longer than a repeat check. In a 30-check
sample on 2 December 2026 (keyed path, well-known mints), first checks took
3.2 s median and 7.8 s at p95, with a slowest of 9.8 s; repeats took about
1 s. Some brand new mints can still hit the 10 s timeout and be skipped. Lower
`timeout` and `budget` only if your entries cannot wait, and expect more skips.

How often brand new coins are skipped as incomplete: about 1 in 6 (5 of 30 checks
across two samples). On 20 saved live answers for pump.fun coins under 6 minutes
old (28 November 2026, re-scored with the current scorer), 3 were incomplete. On
10 live free-tier checks of fresh pump.fun coins under 6 minutes old (3 December
2026), 2 were incomplete. In all 5, every visible holder account was the bonding
curve, so there were no wallet holders to assess yet. The other 25 were complete.
These samples are small and do not include timeouts, so measure your own skip
rate in your logs.

### Any other bot

Call the filter before you send a swap. Trade only when the process exits 0.
Exit 2 means blocked, exit 1 means the check was unavailable. In code, both
functions raise `CheckError` when the check is unavailable or incomplete.

```python
import os
from check_token import CheckError, fetch_check, evaluate

mint = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
try:
    payload = fetch_check(mint, os.environ.get("MTM_API_KEY", ""),
                          integration="your-project-name")  # put your own project name
    decision = evaluate(payload)
except CheckError as exc:
    print("skip trade, check unavailable:", exc.message)
    raise SystemExit(1)
if not decision["passed"]:
    print("skip trade:", "; ".join(decision["reasons"]))
    raise SystemExit(2)
# continue with your swap
```

Same idea in TypeScript:

```ts
import { fetchCheck, evaluate } from "./checkToken.ts";

let decision;
try {
  const payload = await fetchCheck(mint, process.env.MTM_API_KEY ?? "", undefined, "your-project-name");
  decision = evaluate(payload, { maxRiskScore: 25, blockMint: true, blockFreeze: true, maxTop10Pct: 80 });
} catch (err) {
  console.log("skip trade, check unavailable:", (err as Error).message);
  process.exit(1);
}
if (!decision.passed) {
  console.log("skip trade:", decision.reasons.join("; "));
  process.exit(2);
}
```

## API contract

From [mindthemint.com/docs](https://mindthemint.com/docs) and `/openapi.json`. The
keyed check and its response shape were checked against a real JUP check on
27 November 2026.

- Check: `GET https://mindthemint.com/v1/check/{mint}`
- Auth header: `X-API-Key: YOUR_API_KEY` (Authorization Bearer is not accepted)
- Keyless open-source tier: `X-MTM-Integration: your-project-name` (or the
  User-Agent token `mtm-integration/your-project-name`), capped per network and
  per day, with one daily total shared by all keyless callers
- Trial key: `POST https://mindthemint.com/v1/trial-key`
- Credits: `GET https://mindthemint.com/v1/credits` (also requires `X-API-Key`)

A successful check returns JSON with `mint`, `symbol`, `name`, `risk_score`
(0 to 100), `risk_level`, `flags[]` (`code`, `severity`, `points`, `detail`),
`heuristics` (`mint_authority_active`, `freeze_authority_active`,
`top10_holder_pct`, `liquidity_usd`, `pair_age_hours`, `lp_locked_pct`,
`token_program`, `dangerous_extensions`), `data`, `sources`, `checked_at`,
`payment`, and `summary`.

Error bodies use FastAPI's `{"detail": "..."}` shape:

- `402 Payment Required` on `/v1/check/{mint}` when no key and no integration
  name is sent
- `401 Unauthorized` on `/v1/check/{mint}` when the key is unknown or revoked (an
  unknown key never falls back to the free tier), and on `/v1/credits` without
  `X-API-Key`
- `400 Bad Request` when the integration name is not valid or is a placeholder,
  or the header and User-Agent names disagree
- `429 Too Many Requests` when a client is asked to slow down, or a free tier
  cap is reached (`Retry-After`, `X-MTM-Free-Tier: capped`, and
  `"error": "free_tier_capped"` in the body)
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
node --experimental-strip-types --test tests/checkToken.test.ts
```

## License

MIT, Copyright (c) 2026 Erik Hill. Built by Erik Hill. Not financial advice.
