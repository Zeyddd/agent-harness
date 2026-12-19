#!/usr/bin/env python3
"""Compute error budget and multi-window burn-rate alert thresholds.

Per Google SRE Workbook (Chapter 5: Alerting on SLOs), reliable burn-rate
alerting pairs a long and a short window at a shared threshold. The fast,
slow and ticket templates use different pairs.

Outputs:
  - Allowed bad-event fraction and its time-based downtime equivalent
  - Burn-rate thresholds for fast/slow/ticket alert windows
  - PromQL templates to bind to real bad-event ratio recording rules

References:
  https://sre.google/workbook/alerting-on-slos/
"""
import argparse
import json
import sys

# Per Google SRE Workbook Chapter 5: Table 5-3 recommended thresholds
# (severity, percent_of_reporting_window_budget, long_window, short_window)
DEFAULT_BURN_RATE_RULES = [
    {
        "name": "fast_burn",
        "severity": "page",
        "long_window_hours": 1,
        "short_window_hours": 1 / 12,
        "budget_pct_consumed": 2.0,
        "rationale": "2% of the reporting-window budget in 1h",
    },
    {
        "name": "slow_burn",
        "severity": "page",
        "long_window_hours": 6,
        "short_window_hours": 0.5,
        "budget_pct_consumed": 5.0,
        "rationale": "5% of the reporting-window budget in 6h",
    },
    {
        "name": "ticket_burn",
        "severity": "ticket",
        "long_window_hours": 72,
        "short_window_hours": 6,
        "budget_pct_consumed": 10.0,
        "rationale": "10% of the reporting-window budget in 3d",
    },
]


def budget_fraction(target_percent, window_days):
    if type(target_percent) not in (int, float) or not 50 <= target_percent <= 100:
        raise ValueError("target must be a finite percentage between 50 and 100")
    if type(window_days) not in (int, float) or not 1 <= window_days <= sys.float_info.max / 1440:
        raise ValueError("window-days must be finite, at least 1, and convertible to minutes")
    return (100 - target_percent) / 100


def compute(target_percent, window_days):
    bad_fraction = budget_fraction(target_percent, window_days)
    if bad_fraction == 0:
        raise ValueError("a 100% target has zero error budget, so its burn rate is undefined")
    budget_minutes = bad_fraction * float(window_days) * 1440
    rules = []
    for rule in DEFAULT_BURN_RATE_RULES:
        burn_rate_threshold = (
            rule["budget_pct_consumed"] * (float(window_days) * 24)
            / (100 * rule["long_window_hours"])
        )
        bad_event_ratio_threshold = burn_rate_threshold * bad_fraction
        rules.append({
            "name": rule["name"],
            "severity": rule["severity"],
            "long_window": _fmt_hours(rule["long_window_hours"]),
            "short_window": _fmt_hours(rule["short_window_hours"]),
            "budget_pct_consumed": rule["budget_pct_consumed"],
            "burn_rate_threshold": burn_rate_threshold,
            "bad_event_ratio_threshold": bad_event_ratio_threshold,
            "rationale": rule["rationale"],
            "promql": _promql_template(rule, burn_rate_threshold, bad_event_ratio_threshold),
        })
    return {
        "target_percent": target_percent,
        "window_days": window_days,
        "bad_fraction": bad_fraction,
        "budget_minutes": budget_minutes,
        "budget_hours": budget_minutes / 60,
        "budget_minutes_basis": "Equivalent for a time-based SLI only",
        "alert_rules_status": "Template: bind both windows to real bad-event ratio metrics",
        "alert_rules": rules,
    }


def _fmt_hours(hours):
    if hours < 1:
        return f"{int(round(hours * 60))}m"
    if hours < 24:
        return f"{int(round(hours))}h"
    return f"{int(round(hours / 24))}d"


def _promql_template(rule, burn_rate, bad_event_ratio_threshold):
    long_w = _fmt_hours(rule["long_window_hours"])
    short_w = _fmt_hours(rule["short_window_hours"])
    return (
        f"# TEMPLATE: {rule['name']} ({rule['severity']})\n"
        f"# Bind each placeholder to the real bad-event ratio for its window.\n"
        f"# Burn rate threshold (display): {burn_rate:.6g}\n"
        f"(\n"
        f"  placeholder:bad_event_ratio_{long_w} > {bad_event_ratio_threshold}\n"
        f"  and\n"
        f"  placeholder:bad_event_ratio_{short_w} > {bad_event_ratio_threshold}\n"
        f")"
    )


def render_text(result):
    print(f"Error Budget — target={result['target_percent']}%, window={result['window_days']}d")
    print("=" * 60)
    print(f"Allowed bad events:   {result['bad_fraction'] * 100:.6g}% of eligible events")
    print(f"Time-based equivalent: {result['budget_minutes']:.6g} min ({result['budget_hours']:.6g} hours)")
    print("")
    print("Multi-window burn-rate alerts (Google SRE Workbook):")
    print("")
    for r in result["alert_rules"]:
        print(f"  [{r['severity'].upper():6}]  {r['name']}")
        print(f"           windows:        {r['long_window']} long / {r['short_window']} short")
        print(f"           burn rate:      {r['burn_rate_threshold']:.6g}")
        print(f"           consumed:       {r['budget_pct_consumed']}% of reporting-window budget")
        print(f"           rationale:      {r['rationale']}")
        print("")
    print("PromQL templates:")
    print("")
    for r in result["alert_rules"]:
        print(r["promql"])
        print("")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", type=float, help="Target percent (e.g., 99.9)")
    ap.add_argument("--window-days", type=int, default=28, help="Window in days (default: 28)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--sample", action="store_true", help="Run with embedded sample inputs (99.9%% / 28d)")
    args = ap.parse_args()

    if args.sample:
        target, window_days = 99.9, 28
    elif args.target is not None:
        target, window_days = args.target, args.window_days
    else:
        ap.error("--target is required (or use --sample)")

    try:
        result = compute(target, window_days)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        render_text(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
