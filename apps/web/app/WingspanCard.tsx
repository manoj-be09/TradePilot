"use client";

import { useEffect, useState } from "react";

const LABEL = "Simulated statistical estimate for research. Not investment advice.";

type Coverage = { hits: number; count: number; coverage: number; interval: [number, number] | null; sessions: number } | null;
type Outputs = {
  previous_session: string;
  previous: { close: number };
  quantiles: Record<"open" | "high" | "low" | "close" | "range", number[]>;
  expected_range: number;
  expected_range_pct: number;
  probabilities: { close_up: number; break_high: number; break_low: number };
  vix_implied_move_points?: number;
  vix_implied_move_pct?: number;
};
type Recent = { target_session: string; status: string; outcome: string | null; close_in_80: boolean | null; close_in_95: boolean | null };
type IndexView = {
  index: string;
  unavailable: string | null;
  latest: { target_session: string; status: string; abstention_reason: string | null; issued_at: string; outputs: Outputs } | null;
  scorecard: { sessions: number; stage: string; coverage_80: Coverage; coverage_95: Coverage; rolling_coverage_80: Coverage };
  recent: Recent[];
};
type Overview = { label: string; models: { model: string; indices: IndexView[] }[] };

const NAMES: Record<string, string> = { NIFTY: "NIFTY 50", SENSEX: "SENSEX" };
const points = (value: number) => Math.round(value).toLocaleString("en-IN");
const percent = (value: number) => `${Math.round(100 * value)}%`;
const day = (value: string) => new Date(`${value}T00:00:00+05:30`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" });

function coverageText(value: Coverage, nominal: string): string {
  if (!value) return `${nominal} band: no scored sessions yet`;
  const interval = value.interval ? ` (95% interval ${percent(value.interval[0])}–${percent(value.interval[1])})` : "";
  return `${nominal} band held ${percent(value.coverage)} of ${value.count} checks${interval}`;
}

function IndexBlock({ item }: { item: IndexView }) {
  const name = NAMES[item.index] ?? item.index;
  const latest = item.latest;
  if (item.unavailable || !latest || latest.status !== "ISSUED") {
    return <li><div><strong>{name}</strong><small>Unavailable: {item.unavailable ?? "no forecast issued yet"}</small></div></li>;
  }
  const q = latest.outputs.quantiles;
  const card = item.scorecard;
  return <li className="wingspan-index">
    <div>
      <strong>{name} · {day(latest.target_session)}</strong>
      <small>Close 80% band {points(q.close[1])} – {points(q.close[5])} (95%: {points(q.close[0])} – {points(q.close[6])}); middle {points(q.close[3])}</small>
      <small>High 80% up to {points(q.high[5])} · low 80% down to {points(q.low[1])} · expected range {points(latest.outputs.expected_range)} pts ({latest.outputs.expected_range_pct.toFixed(2)}%)
        {latest.outputs.vix_implied_move_points !== undefined ? ` · VIX-implied move ${points(latest.outputs.vix_implied_move_points)} pts` : ""}</small>
      <small>Above previous high {percent(latest.outputs.probabilities.break_high)} · below previous low {percent(latest.outputs.probabilities.break_low)} · close up: no reliable edge</small>
      <small>Track record ({card.sessions} scored, {card.stage}): {coverageText(card.coverage_80, "80%")}; {coverageText(card.coverage_95, "95%")}</small>
    </div>
  </li>;
}

/** Owner-only Home card: Wingspan's next-session research bands and its forward record.
 *  The API answers 403 to anyone but the owner; the card then renders nothing. */
export function WingspanCard({ token, apiUrl }: { token: string; apiUrl: string }) {
  const [data, setData] = useState<Overview | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "hidden" | "failed">("loading");

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${apiUrl}/analytics/wingspan`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (response.status === 401 || response.status === 403) { setState("hidden"); return; }
        if (!response.ok) throw new Error(String(response.status));
        setData(await response.json() as Overview);
        setState("ready");
      })
      .catch((error: unknown) => { if (!(error instanceof DOMException && error.name === "AbortError")) setState("failed"); });
    return () => controller.abort();
  }, [token, apiUrl]);

  if (state === "hidden") return null;
  return <section className="home-card wingspan-card" aria-label="Wingspan research forecast">
    <div className="home-card-heading"><h3>Next session ranges (research)</h3></div>
    <p className="home-muted wingspan-label"><strong>{LABEL}</strong></p>
    {state === "loading" ? <p className="home-muted">Loading…</p> : null}
    {state === "failed" ? <p className="home-muted" role="alert">Wingspan forecasts are unavailable right now.</p> : null}
    {data?.models.map((model) => <div key={model.model}>
      <p className="home-muted">Model {model.model}</p>
      <ul className="home-list">{model.indices.map((item) => <IndexBlock item={item} key={item.index} />)}</ul>
      {model.indices[0]?.recent.length ? <p className="home-muted">Recent {NAMES[model.indices[0].index]} sessions: {model.indices[0].recent.slice(0, 5).map((row) =>
        `${day(row.target_session)} ${row.status !== "ISSUED" ? "abstained" : row.close_in_80 === null ? "pending" : row.close_in_80 ? "close inside 80%" : row.close_in_95 ? "inside 95% only" : "outside 95%"}`).join(" · ")}</p> : null}
    </div>)}
  </section>;
}
