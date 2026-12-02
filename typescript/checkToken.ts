#!/usr/bin/env node
/**
 * Pre-trade Solana filter: GET /v1/check/{mint} with X-API-Key, or keyless as a named open-source integration.
 * Exit 0 if the token passes your thresholds, 2 if it is blocked.
 */
import { parseArgs } from "node:util";
import { readFileSync } from "node:fs";

export const BASE = "https://mindthemint.com";
export const MAX_SCORE = 25;
export const MAX_TOP10 = 80.0;

export class CheckError extends Error {
  status: number | null;
  capped: boolean;
  constructor(status: number | null, message: string, capped = false) {
    super(message);
    this.status = status;
    this.capped = capped;
  }
}

/** Why a 200 body is not a full check. Treat any reason as "check unavailable", never as a pass. */
export function incompleteReasons(payload: Record<string, unknown>): string[] {
  const out: string[] = [];
  const sources = payload.sources as Record<string, unknown> | null | undefined;
  if (!sources || typeof sources !== "object" || Object.keys(sources).length === 0) out.push("sources missing");
  else for (const [k, v] of Object.entries(sources)) if (v !== "ok") out.push(`${k} ${String(v)}`);
  const flags = payload.flags;
  if (!Array.isArray(flags)) out.push("flags missing");
  else
    for (const f of flags)
      if (f && typeof f === "object" && String((f as Record<string, unknown>).code ?? "").endsWith("_UNAVAILABLE"))
        out.push(String((f as Record<string, unknown>).code));
  const h = (payload.heuristics as Record<string, unknown> | null) || {};
  if (h.mint_authority_active == null || h.freeze_authority_active == null) out.push("authority not checked");
  return out;
}

export type Thresholds = {
  maxRiskScore: number;
  blockMint: boolean;
  blockFreeze: boolean;
  maxTop10Pct: number;
};

export type Decision = {
  passed: boolean;
  reasons: string[];
  mint: string | undefined;
  symbol: string | undefined;
  name: string | undefined;
  risk_score: number;
  risk_level: string | undefined;
  mint_authority_active: boolean | null;
  freeze_authority_active: boolean | null;
  top10_holder_pct: number | null;
  credits_remaining: number | undefined;
  summary: string | undefined;
};

function detail(body: string): string {
  try {
    const parsed = JSON.parse(body);
    const value = parsed.detail ?? body;
    if (Array.isArray(value)) {
      return value.map((item) => (item && item.msg) || String(item)).join("; ");
    }
    return String(value);
  } catch {
    return body.trim() || "request failed";
  }
}

export async function fetchCheck(
  mint: string,
  apiKey: string,
  baseUrl = BASE,
  integration = "",
): Promise<Record<string, unknown>> {
  const url = `${baseUrl.replace(/\/$/, "")}/v1/check/${mint}`;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  else if (integration) headers["X-MTM-Integration"] = integration;
  let res: Response;
  try {
    res = await fetch(url, { headers });
  } catch (err) {
    const reason = err instanceof Error ? err.message : String(err);
    throw new CheckError(null, `could not reach Mind the Mint: ${reason}`);
  }
  const body = await res.text();
  if (!res.ok) {
    const capped = res.status === 429 && (res.headers.get("X-MTM-Free-Tier") === "capped" || body.includes("free_tier_capped"));
    throw new CheckError(res.status, detail(body), capped);
  }
  let payload: Record<string, unknown>;
  try {
    payload = JSON.parse(body) as Record<string, unknown>;
  } catch {
    throw new CheckError(null, "bad response from Mind the Mint");
  }
  if (!payload || payload.mint !== mint) throw new CheckError(null, "check unavailable: response is not for this mint");
  return payload;
}

/** Throws CheckError when the body is incomplete or the score is not a number: do not trade on it. */
export function evaluate(payload: Record<string, unknown>, thresholds: Thresholds): Decision {
  const raw = payload.risk_score;
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0 || raw > 100) {
    throw new CheckError(null, "check unavailable: risk_score is not a number from 0 to 100");
  }
  const missing = incompleteReasons(payload);
  if (missing.length) throw new CheckError(null, `check unavailable: incomplete data (${missing.slice(0, 4).join(", ")})`);
  const heuristics = (payload.heuristics as Record<string, unknown>) || {};
  const score = raw;
  const mintActive = (heuristics.mint_authority_active as boolean | null | undefined) ?? null;
  const freezeActive = (heuristics.freeze_authority_active as boolean | null | undefined) ?? null;
  const rawTop10 = heuristics.top10_holder_pct;
  const top10 = rawTop10 == null ? null : Number(rawTop10);
  const reasons: string[] = [];
  if (score >= thresholds.maxRiskScore) {
    reasons.push(`risk_score ${score} is at or above max ${thresholds.maxRiskScore}`);
  }
  if (thresholds.blockMint && mintActive === true) reasons.push("mint authority is active");
  if (thresholds.blockFreeze && freezeActive === true) reasons.push("freeze authority is active");
  if (top10 != null && top10 > thresholds.maxTop10Pct) {
    reasons.push(`top10_holder_pct ${top10.toFixed(2)} exceeds max ${thresholds.maxTop10Pct}`);
  }
  const payment = (payload.payment as Record<string, unknown>) || {};
  return {
    passed: reasons.length === 0,
    reasons,
    mint: payload.mint as string | undefined,
    symbol: payload.symbol as string | undefined,
    name: payload.name as string | undefined,
    risk_score: score,
    risk_level: payload.risk_level as string | undefined,
    mint_authority_active: mintActive,
    freeze_authority_active: freezeActive,
    top10_holder_pct: top10,
    credits_remaining: payment.credits_remaining as number | undefined,
    summary: payload.summary as string | undefined,
  };
}

function authLabel(value: boolean | null): string {
  return value === true ? "active" : value === false ? "inactive" : "unknown";
}

export function formatDecision(d: Decision, maxRiskScore = MAX_SCORE, maxTop10Pct = MAX_TOP10): string {
  const label = String(d.symbol || d.name || "token").trim();
  const top = d.top10_holder_pct == null ? "unknown" : d.top10_holder_pct.toFixed(2);
  const lines = [
    `${d.passed ? "PASS" : "BLOCKED"}  ${label} (${d.mint ?? ""})`,
    `  risk_score        ${d.risk_score} ${d.risk_level ?? ""}  (block at ${maxRiskScore}+)`,
    `  mint_authority    ${authLabel(d.mint_authority_active)}`,
    `  freeze_authority  ${authLabel(d.freeze_authority_active)}`,
    `  top10_holder_pct  ${top}  (max ${maxTop10Pct})`,
  ];
  if (d.credits_remaining != null) lines.push(`  credits_remaining ${d.credits_remaining}`);
  if (d.reasons.length) lines.push("  reasons:", ...d.reasons.map((r) => `    - ${r}`));
  if (d.summary) lines.push(`  summary: ${d.summary}`);
  return lines.join("\n");
}

function envBool(name: string, fallback: boolean): boolean {
  const raw = process.env[name];
  if (!raw || !raw.trim()) return fallback;
  return ["1", "true", "yes", "on"].includes(raw.trim().toLowerCase());
}

export async function main(argv = process.argv.slice(2)): Promise<number> {
  const { values, positionals } = parseArgs({
    args: argv,
    allowPositionals: true,
    options: {
      "max-risk-score": { type: "string" },
      "max-top10-pct": { type: "string" },
      "allow-mint-authority": { type: "boolean", default: false },
      "allow-freeze-authority": { type: "boolean", default: false },
      "base-url": { type: "string" },
      fixture: { type: "string" },
    },
  });
  const maxRiskScore = Number(values["max-risk-score"] ?? process.env.MINDTHEMINT_MAX_RISK_SCORE ?? MAX_SCORE);
  const maxTop10Pct = Number(values["max-top10-pct"] ?? process.env.MINDTHEMINT_MAX_TOP10_PCT ?? MAX_TOP10);
  const blockMint = !(values["allow-mint-authority"] || !envBool("MINDTHEMINT_BLOCK_MINT_AUTHORITY", true));
  const blockFreeze = !(values["allow-freeze-authority"] || !envBool("MINDTHEMINT_BLOCK_FREEZE_AUTHORITY", true));
  const baseUrl = String(values["base-url"] ?? process.env.MINDTHEMINT_BASE_URL ?? BASE);
  const mint = positionals[0];
  let payload: Record<string, unknown>;
  if (typeof values.fixture === "string") {
    payload = JSON.parse(readFileSync(values.fixture, "utf8")) as Record<string, unknown>;
  } else {
    const apiKey = (process.env.MINDTHEMINT_API_KEY || "").trim();
    const integration = (process.env.MINDTHEMINT_INTEGRATION || "").trim();
    if (!mint) {
      console.error("error: mint is required unless --fixture is set");
      return 1;
    }
    if (!apiKey && !integration) {
      console.error(
        "error: missing MINDTHEMINT_API_KEY (or set MINDTHEMINT_INTEGRATION for the capped free tier). " +
          "Get a free 100-check trial key at " +
          "https://mindthemint.com/docs (POST /v1/trial-key) or inside a web check on " +
          "https://mindthemint.com.",
      );
      return 1;
    }
    try {
      payload = await fetchCheck(mint, apiKey, baseUrl, integration);
    } catch (err) {
      const exc = err instanceof CheckError ? err : new CheckError(null, err instanceof Error ? err.message : String(err));
      let hint = "";
      if (exc.status === 401 || exc.status === 402) {
        hint = " Check MINDTHEMINT_API_KEY, or get a free trial key at https://mindthemint.com/docs.";
      } else if (exc.status === 429) {
        hint = exc.capped
          ? " The free tier daily cap was reached. Do not trade unchecked: retry after the reset or use an API key."
          : " The API asked you to slow down. Retry in a little while.";
      }
      const status = exc.status != null ? `HTTP ${exc.status} ` : "";
      console.error(`error: ${status}${exc.message}${hint}`);
      return 1;
    }
  }
  let decision: Decision;
  try {
    decision = evaluate(payload, { maxRiskScore, blockMint, blockFreeze, maxTop10Pct });
  } catch (err) {
    console.error(`error: ${err instanceof Error ? err.message : String(err)}. Treat the token as not checked.`);
    return 1;
  }
  console.log(formatDecision(decision, maxRiskScore, maxTop10Pct));
  return decision.passed ? 0 : 2;
}

const entry = process.argv[1] || "";
if (entry.endsWith("checkToken.ts") || entry.endsWith("checkToken.js")) {
  main().then((code) => process.exit(code));
}
