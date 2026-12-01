"""Render Wingspan's study outputs as Markdown tables (for the summary report).

Usage: .venv/bin/python -I scripts/wingspan-report.py [--work work/wingspan] > tables.md

Reads the private QA, design-trial log, frozen manifest and holdout results under --work and
prints aggregate tables only; it prints no daily forecasts beyond the 20 worst misses.
"""

import argparse
import json
from pathlib import Path
from typing import Any

METHOD_NAMES = {"wingspan": "Wingspan", "random_walk": "Flat random walk", "atr": "ATR(14)",
                "pivots": "Classic pivots", "vix": "VIX/sqrt(252)", "ewma": "EWMA(0.94)"}
METHODS = tuple(METHOD_NAMES)
PRICES = ("open", "high", "low", "close")
QUANTITIES = (*PRICES, "range")


def fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def pvalue(value: float | None) -> str:
    if value is None:
        return "n/a"
    return "<0.001" if value < 0.001 else f"{value:.3f}"


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def qa_tables(qa: dict[str, Any]) -> str:
    parts = ["### Source reconciliation (2008-01-01 to 2026-11-30)\n"]
    statuses = ["verified", "cross_checked", "minor_difference", "primary_only",
                "official_fallback", "disputed", "rejected"]
    rows = [[code, *[str(qa[code]["status_counts"].get(name, 0)) for name in statuses]]
            for code in ("NIFTY", "SENSEX", "VIX")]
    parts.append(table(["Series", *statuses], rows))
    rows = []
    for code in ("NIFTY", "SENSEX", "VIX"):
        coverage = qa[code]["coverage"]
        rows.append([code, *[" to ".join(coverage[source]) if coverage[source] else "none"
                             for source in ("upstox", "nse", "yahoo")],
                     str(len(qa[code]["primary_conflicts"])),
                     str(qa[code]["suspect_timestamps"]), str(qa[code]["yahoo_unusable_rows"]),
                     str(len(qa[code]["nse_invalid_files"]))])
    parts.append("\nCoverage by source, primary dates with two bars, oddly stamped primary bars, "
                 "unusable Yahoo rows and NSE files that failed parsing.\n")
    parts.append(table(["Series", "Upstox", "NSE archive", "Yahoo", "Two bars", "Odd stamps",
                        "Yahoo unusable", "NSE invalid"], rows))
    rows = []
    for code in ("NIFTY", "SENSEX", "VIX"):
        by_year = qa[code]["status_by_year"]
        for year, counts in by_year.items():
            bad = counts.get("disputed", 0) + counts.get("rejected", 0)
            minor = counts.get("minor_difference", 0)
            if bad or minor:
                rows.append([code, year, str(counts.get("disputed", 0)),
                             str(counts.get("rejected", 0)), str(minor)])
    parts.append("\nYears with excluded or minor-difference dates.\n")
    parts.append(table(["Series", "Year", "Disputed", "Rejected", "Minor difference"], rows))
    for code in ("NIFTY", "SENSEX", "VIX"):
        bad = [row for row in qa[code]["not_accepted"] if row["day"] >= "2016-12-01"]
        if bad:
            parts.append(f"\n**{code}: dates not accepted from Dec 2016**\n")
            parts.append(table(["Date", "Status", "Differences / note"], [
                [row["day"], row["status"],
                 "; ".join(f"{src}: {', '.join(f'{k} {v}' for k, v in diff.items())}"
                           for src, diff in row["differences"].items()) or row["note"]]
                for row in bad]))
    special = qa["NIFTY"]["special_sessions"]
    checks = {row["day"]: row for row in qa["NIFTY"]["muhurat_checks"]}
    sensex = {row["day"]: row for row in qa["SENSEX"]["muhurat_checks"]}
    parts.append("\n**Special sessions flagged (never treated as normal days)**\n")
    parts.append(table(["Date", "Weekday", "Reason", "NIFTY range / 20-day median",
                        "SENSEX range / 20-day median"], [
        [row["day"], date_name(row["day"]), row["reason"],
         fmt(checks.get(row["day"], {}).get("range_vs_recent_median"), 2),
         fmt(sensex.get(row["day"], {}).get("range_vs_recent_median"), 2)]
        for row in special]))
    return "\n".join(parts)


def date_name(text: str) -> str:
    from datetime import date

    return date.fromisoformat(text).strftime("%a")


def trials_table(entries: list[dict[str, Any]]) -> str:
    rows = []
    for entry in entries:
        head = entry["headline"]
        cells = [str(entry["trial"]), entry["name"], fmt(head["selection_loss"], 4),
                 fmt(head["selection_qlike"], 4), "yes" if head["eligible"] else "no"]
        for code in ("NIFTY", "SENSEX"):
            row = head[code]
            best = row["best_baseline_pinball"]
            cells.append(f"{row['pinball_prices']:.4f} vs {best['baseline']:.4f} "
                         f"({best['best_baseline']}, p={pvalue(best['dm_p'])})")
            cells.append(fmt(row["coverage"]["close@0.95"]))
        rows.append(cells)
    return table(["#", "Variant", "Mean pinball", "Range QLIKE", "Eligible",
                  "NIFTY pinball vs best baseline", "NIFTY cov95 close",
                  "SENSEX pinball vs best baseline", "SENSEX cov95 close"], rows)


def headline_tables(code: str, report: dict[str, Any]) -> str:
    overall = report["overall"]
    means = overall["means"]
    parts = [f"#### {code}: {overall['count']} scored sessions, {overall['first']} to "
             f"{overall['last']}\n",
             f"Abstained: {report['abstained'] or 'none'}; left out of the common sample: "
             f"{report['left_out'] or 'none'}.\n"]
    rows = []
    for method in METHODS:
        m = means[method]
        rows.append([METHOD_NAMES[method], fmt(m["pinball_prices"], 4),
                     *[fmt(m[f"pinball_{name}"], 4) for name in QUANTITIES],
                     fmt(m["qlike_range"], 4)])
    parts.append("Pinball loss (percent of prior close, mean of 7 quantile levels) and range "
                 "QLIKE; lower is better.\n")
    parts.append(table(["Method", "Prices (O/H/L/C)", "Open", "High", "Low", "Close", "Range",
                        "Range QLIKE"], rows))
    rows = []
    for method in METHODS:
        m = means[method]
        rows.append([METHOD_NAMES[method],
                     *[f"{m[f'ae_{name}']:.1f} / {m[f'ape_{name}']:.3f}%" for name in QUANTITIES]])
    parts.append("\nMean absolute error of the point forecast, points / percent of prior "
                 "close (Wingspan and band baselines: median; flat random walk: prior close; "
                 "pivots: P, R1, S1).\n")
    parts.append(table(["Method", "Open", "High", "Low", "Close", "Range"], rows))
    rows = []
    for name in QUANTITIES:
        for level in ("0.50", "0.80", "0.95"):
            cell = overall["coverage"]["wingspan"][name][level]
            best = min((m for m in METHODS if m != "wingspan"),
                       key=lambda m: abs(overall["coverage"][m][name][level]["coverage"]
                                         - float(level)))
            closest = overall["coverage"][best][name][level]["coverage"]
            rows.append([name, level, fmt(cell["coverage"]), pvalue(cell["kupiec_p"]),
                         pvalue(cell["christoffersen_p"]), fmt(cell["mean_width_pct"], 2),
                         f"{METHOD_NAMES[best]} {closest:.3f}"])
    parts.append("\nWingspan band coverage with Kupiec (unconditional) and Christoffersen "
                 "(independence) p-values; width is the mean band width in percent of prior "
                 "close.\n")
    parts.append(table(["Quantity", "Nominal", "Coverage", "Kupiec p", "Christoffersen p",
                        "Width %", "Closest baseline"], rows))
    rows = []
    for key, value in overall["vs_best_baseline"].items():
        interval = value.get("change_interval")
        rows.append([key, value["best_baseline"], fmt(value["wingspan"], 4),
                     fmt(value["baseline"], 4),
                     fmt(None if value["relative_change"] is None
                         else 100 * value["relative_change"], 1) + "%",
                     "n/a" if interval is None else
                     f"{100 * interval[0]:+.1f}% to {100 * interval[1]:+.1f}%",
                     fmt(value["dm_t"], 2), pvalue(value["dm_p"])])
    parts.append("\nDiebold-Mariano test against the baseline with the lowest mean loss on the "
                 "same sessions (negative t favours Wingspan; Newey-West variance).\n")
    parts.append(table(["Loss", "Best baseline", "Wingspan", "Baseline", "Change",
                        "95% block-bootstrap interval", "DM t", "p"], rows))
    rows = []
    for name in ("close_up", "break_high", "break_low"):
        cell = overall["probability_skill"]["wingspan"][name]
        interval = cell.get("skill_interval")
        rows.append([name, fmt(cell["event_rate"]), fmt(cell["mean_probability"]),
                     fmt(cell["brier"], 4), fmt(cell["climatology_brier"], 4),
                     fmt(None if cell["skill"] is None else 100 * cell["skill"], 1) + "%",
                     "n/a" if interval is None else
                     f"{100 * interval[0]:+.1f}% to {100 * interval[1]:+.1f}%",
                     pvalue(cell["dm_p"])])
    parts.append("\nProbabilities: Brier skill against trailing 1,000-session climatology "
                 "(DM p on squared errors).\n")
    parts.append(table(["Event", "Event rate", "Mean forecast", "Brier", "Climatology Brier",
                        "Skill", "95% interval", "DM p"], rows))
    return "\n".join(parts)


def breakdown_table(title: str, groups: dict[str, Any]) -> str:
    rows = []
    for label, cell in groups.items():
        if "pinball_prices" not in cell:
            rows.append([label, str(cell["count"])] + ["n/a"] * 8)
            continue
        best = cell["best_pinball_baseline"]
        rows.append([label, str(cell["count"]), fmt(cell["pinball_prices"]["wingspan"], 4),
                     f"{fmt(cell['pinball_prices'][best], 4)} ({best})",
                     pvalue(cell["pinball_dm_p"]), fmt(cell["qlike_range"]["wingspan"], 3),
                     fmt(min(cell["qlike_range"][m] for m in METHODS if m != "wingspan"), 3),
                     fmt(cell["coverage95_close"]), fmt(cell["coverage95_high"]),
                     fmt(cell["coverage95_low"])])
    return f"\n{title}\n\n" + table(
        ["Group", "n", "Pinball", "Best baseline", "DM p", "QLIKE", "Best baseline QLIKE",
         "Cov95 close", "Cov95 high", "Cov95 low"], rows)


def misses_table(rows: list[dict[str, Any]]) -> str:
    return table(["Date", "Part", "Error %", "VIX", "Median", "Actual", "Outside 95%"], [
        [row["day"], row["worst_part"], f"{row['error_pct']:+.2f}", fmt(row["vix"], 1),
         f"{row['median'][row['worst_part']]:.1f}", f"{row['actual'][row['worst_part']]:.1f}",
         ", ".join(row["outside_95"]) or "none"] for row in rows])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("work/wingspan"))
    arguments = parser.parse_args()
    work = arguments.work
    output: list[str] = []
    qa_path = work / "dataset" / "qa.json"
    if qa_path.exists():
        output.append(qa_tables(json.loads(qa_path.read_text(encoding="utf-8"))))
    log = work / "design" / "trials.jsonl"
    if log.exists():
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        output.append("\n### Design trials (Dec 2016 - Dec 2022)\n")
        output.append(trials_table(entries))
    results_path = work / "holdout" / "results.json"
    if results_path.exists():
        results = json.loads(results_path.read_text(encoding="utf-8"))
        for period, title in (("holdout", "Holdout (Jan 2023 - Nov 2026)"),
                              ("full", "Whole backtest (Dec 2016 - Nov 2026)")):
            output.append(f"\n### {title}\n")
            for code, report in results[period].items():
                output.append(headline_tables(code, report))
                output.append(breakdown_table(f"{code} by year", report["by_year"]))
                output.append(breakdown_table(f"{code} by prior-day India VIX", report["by_vix"]))
                if period == "holdout":
                    output.append(f"\n{code}: 20 worst misses (largest median error, percent "
                                  "of prior close)\n")
                    output.append(misses_table(report["worst_misses"]))
    print("\n".join(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
