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

/**
 * Why a 200 body is not a full check. Treat any reason as "check unavailable", never as a pass.
 * Same rule as the pre-buy module and gate.py. "holder_data" is the optional third-party holder
 * report: it is not required when Mind the Mint's own holder data is present.
 */
export function incompleteReasons(payload: unknown): string[] {
  if (!isObj(payload)) return ["not a JSON object"];
  const data = isObj(payload.data) ? payload.data : {};
  // Only a string label counts (an array or object never does), exactly like the Python clients.
  const own = typeof data.holders_source === "string" && data.holders_source.startsWith("solana_rpc");
  const out: string[] = [];
  const sources = payload.sources;
  if (!isObj(sources) || Object.keys(sources).length === 0) out.push("sources missing");
  else {
    for (const [k, v] of Object.entries(sources))
      if (v !== "ok" && !(k === "holder_data" && own)) out.push(`${k} ${String(v)}`);
    for (const k of ["solana_rpc", "market_data"]) if (!(k in sources)) out.push(`${k} missing`);
  }
  const flags = payload.flags;
  if (!Array.isArray(flags)) out.push("flags missing");
  else
    for (const f of flags) {
      const code = isObj(f) ? f.code : undefined;
      if (typeof code !== "string") out.push("flag malformed");
      else if (code.toUpperCase().endsWith("_UNAVAILABLE")) out.push(code);
    }
  const h = isObj(payload.heuristics) ? payload.heuristics : {};
  if (typeof h.mint_authority_active !== "boolean" || typeof h.freeze_authority_active !== "boolean")
    out.push("authority not checked");
  const hc = payload.holder_clustering;
  if (hc != null && (!isObj(hc) || hc.status === "unchecked")) out.push("holder clustering unchecked");
  return out;
}

function isObj(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

const LOCAL_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

/** https://host[:port] only (http only for local testing). Throws CheckError otherwise. */
export function checkBaseUrl(baseUrl: string): string {
  const raw = String(baseUrl ?? "").replace(/\/+$/, "");
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    throw new CheckError(null, "base_url is not a valid URL");
  }
  if (u.username || u.password || raw.split("//")[1]?.split("/")[0]?.includes("@"))
    throw new CheckError(null, "base_url must not contain user info");
  if ((u.pathname && u.pathname !== "/") || u.search || u.hash || /[?#]/.test(raw))
    throw new CheckError(null, "base_url must be scheme://host[:port] only");
  if ((u.protocol === "https:" && u.hostname) || (u.protocol === "http:" && LOCAL_HOSTS.has(u.hostname)))
    return `${u.protocol}//${u.host}`;
  throw new CheckError(null, "base_url must be https (http only for 127.0.0.1, ::1 or localhost)");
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
  const url = `${checkBaseUrl(baseUrl)}/v1/check/${mint}`;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  else if (integration) headers["X-MTM-Integration"] = integration;
  let res: Response;
  try {
    res = await fetch(url, { headers, redirect: "manual" });
  } catch (err) {
    const reason = err instanceof Error ? err.message : String(err);
    throw new CheckError(null, `could not reach Mind the Mint: ${reason}`);
  }
  if ((res.status >= 300 && res.status < 400) || res.type === "opaqueredirect")
    throw new CheckError(res.status || null, "redirect refused: the check URL must answer directly");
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
  if (!isObj(payload) || payload.mint !== mint) throw new CheckError(null, "check unavailable: response is not for this mint");
  return payload;
}

/** Throws CheckError (never another error) when the body is unusable: do not trade on it. */
export function evaluate(payload: Record<string, unknown>, thresholds: Thresholds): Decision {
  try {
    return evaluateInner(payload, thresholds);
  } catch (err) {
    if (err instanceof CheckError) throw err;
    throw new CheckError(null, `check unavailable: malformed response (${err instanceof Error ? err.name : "error"})`);
  }
}

function evaluateInner(payload: Record<string, unknown>, thresholds: Thresholds): Decision {
  if (!isObj(payload)) throw new CheckError(null, "check unavailable: response is not a JSON object");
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
  if (rawTop10 != null && (typeof rawTop10 !== "number" || !Number.isFinite(rawTop10) || rawTop10 < 0 || rawTop10 > 100))
    throw new CheckError(null, "check unavailable: top10_holder_pct is not a number from 0 to 100");
  const top10 = rawTop10 == null ? null : rawTop10;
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
    const apiKey = (process.env.MTM_API_KEY || process.env.MINDTHEMINT_API_KEY || "").trim();
    const integration = (process.env.MINDTHEMINT_INTEGRATION || "").trim();
    if (!mint) {
      console.error("error: mint is required unless --fixture is set");
      return 1;
    }
    if (!apiKey && !integration) {
      console.error(
        "error: missing MTM_API_KEY (or set MINDTHEMINT_INTEGRATION for the capped free tier). " +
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
        hint = " Check MTM_API_KEY, or get a free trial key at https://mindthemint.com/docs.";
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
