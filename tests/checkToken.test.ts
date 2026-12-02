// node --experimental-strip-types --test tests/checkToken.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { evaluate, fetchCheck, CheckError, checkBaseUrl, main, incompleteReasons } from "../typescript/checkToken.ts";

const JUP = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN";
const T = { maxRiskScore: 25, blockMint: true, blockFreeze: true, maxTop10Pct: 80 };
const pass = () => JSON.parse(readFileSync(new URL("./fixtures/jup_pass.json", import.meta.url), "utf8"));

test("fixture passes", () => assert.equal(evaluate(pass(), T).passed, true));

test("critic H1: degraded body throws, never passes", () => {
  const d = JSON.parse(readFileSync(new URL("./fixtures/degraded_body.json", import.meta.url), "utf8"));
  assert.throws(() => evaluate(d, T), CheckError);
});

test("critic H1: each incomplete signal throws", () => {
  for (const mut of [
    (p: any) => (p.sources.market_data = "error"),
    (p: any) => (p.heuristics.mint_authority_active = null),
    (p: any) => p.flags.push({ code: "HOLDER_DATA_UNAVAILABLE", points: 0 }),
    (p: any) => (p.sources = null),
  ]) {
    const p = pass();
    mut(p);
    assert.throws(() => evaluate(p, T), CheckError);
  }
});

test("score types", () => {
  const p = pass();
  p.risk_score = 85.0;
  assert.equal(evaluate(p, T).passed, false);
  for (const bad of ["85", null, true, 150]) {
    const q = pass();
    q.risk_score = bad;
    assert.throws(() => evaluate(q, T), CheckError);
  }
});

test("critic H2: capped 429 is marked capped; other mint rejected", async () => {
  let mode = "capped";
  const srv = createServer((_req, res) => {
    if (mode === "capped") {
      res.writeHead(429, { "Content-Type": "application/json", "X-MTM-Free-Tier": "capped", "Retry-After": "60" });
      res.end(JSON.stringify({ detail: "cap", error: "free_tier_capped" }));
    } else {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ...pass(), mint: "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263" }));
    }
  });
  await new Promise<void>((r) => srv.listen(0, "127.0.0.1", () => r()));
  const base = `http://127.0.0.1:${(srv.address() as any).port}`;
  try {
    await assert.rejects(fetchCheck(JUP, "", base, "my-bot"), (e: any) => e instanceof CheckError && e.status === 429 && e.capped);
    mode = "other";
    await assert.rejects(fetchCheck(JUP, "", base, "my-bot"), CheckError);
  } finally {
    srv.close();
  }
});

const PARITY = JSON.parse(readFileSync(new URL("./fixtures/parity_corpus.json", import.meta.url), "utf8"));
const LOOSE = { maxRiskScore: 101, blockMint: false, blockFreeze: false, maxTop10Pct: 101 };

test("critic N1/N5: shared incomplete rule, same corpus as the module and gate.py", () => {
  for (const c of PARITY) {
    if (c.expect === "complete") assert.doesNotThrow(() => evaluate(c.body, LOOSE), c.name);
    else assert.throws(() => evaluate(c.body, LOOSE), CheckError, c.name);
  }
});

test("critic N1: fresh pump.fun body with own holder data passes at 60", () => {
  const b = PARITY[0].body;
  assert.equal(b.sources.holder_data, "http_400");
  assert.equal(evaluate(b, { ...LOOSE, maxRiskScore: 60 }).passed, true);
});

test("critic N5: redirect refused", async () => {
  const srv = createServer((_req, res) => {
    res.writeHead(302, { Location: "http://127.0.0.1:9/v1/check/x" });
    res.end();
  });
  await new Promise<void>((r) => srv.listen(0, "127.0.0.1", () => r()));
  try {
    const base = `http://127.0.0.1:${(srv.address() as any).port}`;
    await assert.rejects(fetchCheck(JUP, "", base, "my-bot"), (e: any) => e instanceof CheckError && /redirect/.test(e.message));
  } finally {
    srv.close();
  }
});

test("critic N5: strict base_url", () => {
  for (const bad of ["http://evil.example", "https://u@mtm.invalid", "https://mtm.invalid/x", "https://mtm.invalid?x=1",
    "file:///etc/passwd", "https://mtm.invalid#f", "ftp://mtm.invalid"]) {
    assert.throws(() => checkBaseUrl(bad), (e: any) => e instanceof CheckError && /base_url/.test(e.message), bad);
  }
  assert.equal(checkBaseUrl("https://mindthemint.com/"), "https://mindthemint.com");
  assert.equal(checkBaseUrl("http://127.0.0.1:8080"), "http://127.0.0.1:8080");
});

test("critic N5: evaluate throws only CheckError", () => {
  for (const top of ["abc", Number.NaN, -1]) {
    const p = pass();
    p.heuristics.top10_holder_pct = top;
    assert.throws(() => evaluate(p, T), CheckError);
  }
  assert.throws(() => evaluate(null as any, T), CheckError);
});

test("critic N9: MTM_API_KEY is read", async () => {
  const saved = { ...process.env };
  const srv = createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ...pass(), seenKey: req.headers["x-api-key"] }));
  });
  await new Promise<void>((r) => srv.listen(0, "127.0.0.1", () => r()));
  const log = console.log;
  try {
    delete process.env.MINDTHEMINT_API_KEY;
    process.env.MTM_API_KEY = "test-key-not-real";
    console.log = () => {};
    const code = await main([JUP, "--base-url", `http://127.0.0.1:${(srv.address() as any).port}`]);
    assert.equal(code, 0);
  } finally {
    console.log = log;
    process.env = saved;
    srv.close();
  }
});

test("critic R3 L4: holders_source as an array or object is not own holder data (same as Python)", () => {
  const base = PARITY[0].body;
  assert.equal(base.sources.holder_data, "http_400");
  for (const hs of [["solana_rpc_getTokenLargestAccounts"], [["solana_rpc"]], { solana_rpc: true }]) {
    const b = structuredClone(base);
    b.data = { ...b.data, holders_source: hs };
    assert.deepEqual(incompleteReasons(b), ["holder_data http_400"], JSON.stringify(hs));
    assert.throws(() => evaluate(b, LOOSE), CheckError, JSON.stringify(hs));
  }
  const ok = structuredClone(base);
  assert.deepEqual(incompleteReasons(ok), [], "string solana_rpc label still counts");
});
