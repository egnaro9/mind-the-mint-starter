// node --experimental-strip-types --test tests/checkToken.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { evaluate, fetchCheck, CheckError } from "../typescript/checkToken.ts";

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
