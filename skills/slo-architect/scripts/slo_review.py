#!/usr/bin/env python3
"""Audit existing SLO definitions for the common bugs.

Reads markdown or JSON SLO docs and reports:
  FAIL — invalid or missing required definitions
  WARN — choices that need contextual review

Use as a pre-merge gate before SLOs go live.
"""
import argparse
import json
import os
import re
import sys

from error_budget_calculator import budget_fraction

CPU_AS_SLI_PATTERNS = [
    r"\bcpu_usage\b",
    r"\bcpu_utilization\b",
    r"\bmemory_usage\b",
    r"\bmem_used\b",
    r"\bdisk_usage\b",
    r"\bdisk_full\b",
]

def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _field(text, label):
    # Accept the handoff's YAML fields and the designer's Markdown bullets.
    plain = text.replace("**", "")
    match = re.search(rf"^\s*(?:-\s+)?(?:{label}):[ \t]*(.*)$", plain, re.IGNORECASE | re.MULTILINE)
    if match:
        return match.group(1).split(" # ", 1)[0].strip(" `\"'")
    return None


def _definitions(text):
    if text.lstrip().startswith("{"):
        data = json.loads(text)
        sli = data.get("sli")
        budget = data.get("error_budget")
        return (
            data.get("target_percent"),
            data.get("window_days"),
            data.get("target_rationale"),
            sli.get("numerator") if isinstance(sli, dict) else None,
            sli.get("denominator") if isinstance(sli, dict) else None,
            budget.get("policy_doc") if isinstance(budget, dict) else None,
        )
    target = _field(text, r"target(?:[ _-]percent)?")
    window = _field(text, r"window(?:[ _-]days?)?")
    if target:
        parts = re.split(r"\s+over\s+", target, maxsplit=1, flags=re.IGNORECASE)
        target = parts[0].rstrip("% ").strip()
        if window is None and len(parts) == 2:
            window = parts[1]
    if window:
        window = re.sub(r"\s*days?\s*$", "", window, flags=re.IGNORECASE)
    policy = _field(text, r"(?:error[ _-]budget[ _-])?policy(?:[ _-]doc)?")
    if policy is None:
        heading = re.search(r"^#+ Error Budget Policy\s*\n([^#]+)", text, re.IGNORECASE | re.MULTILINE)
        policy = heading.group(1).strip() if heading else None
    return (
        target, window, _field(text, r"target[ _-]rationale"),
        _field(text, "numerator"), _field(text, "denominator"), policy,
    )


def _defined(value):
    return isinstance(value, str) and bool(value.strip()) and not value.lstrip().startswith("<")


# Embedded sample SLO doc — intentionally flawed (target lacks rationale, CPU-as-SLI,
# no error budget policy) so --sample exercises several finding paths.
SAMPLE_SLO_DOC = """# Checkout API SLO
target: 99.995%
window_days: 28
sli: cpu_usage below 80%
"""


def audit_text(text):
    findings = []
    try:
        target, window_days, rationale, numerator, denominator, policy = _definitions(text)
    except json.JSONDecodeError as error:
        return [("FAIL", "invalid_json", f"could not read the SLO definition: {error.msg}")]

    if target is None:
        findings.append(("FAIL", "no_target", "no SLO target (X%) found in document"))
    else:
        try:
            target = float(target) if isinstance(target, str) else target
            budget_fraction(target, 1)
        except ValueError:
            findings.append(("FAIL", "invalid_target", "target must be a finite percentage between 50 and 100"))
        else:
            if target == 100:
                findings.append(("WARN", "zero_budget", "100% allows no bad outcomes and has no ordinary burn-rate calculation"))
            if target >= 99.99 and not _defined(rationale):
                findings.append(("WARN", "target_rationale_missing",
                                 f"explain the user need and aggregate evidence or reliability investment for {target}%"))
            elif target <= 99.0:
                findings.append(("WARN", "target_too_low", f"review whether {target}% meets user needs"))

    if window_days is None:
        findings.append(("FAIL", "no_window", "no reporting window found"))
    else:
        try:
            window_days = int(window_days) if isinstance(window_days, str) else window_days
            if type(window_days) is not int:
                raise ValueError
            budget_fraction(99.9, window_days)
        except ValueError:
            findings.append(("FAIL", "invalid_window", "window must be a supported positive whole number of days"))
        else:
            if window_days < 7:
                findings.append(("WARN", "window_too_short",
                                 f"check whether a {window_days}d window has enough observations"))
            elif window_days > 90:
                findings.append(("WARN", "window_too_long",
                                 f"check whether a {window_days}d window gives timely feedback"))

    if not (_defined(numerator) and _defined(denominator)):
        findings.append(("FAIL", "no_sli_definition",
                         "no SLI definition (numerator/denominator) found"))
    if not _defined(policy):
        findings.append(("FAIL", "no_error_budget_policy",
                         "no error budget policy reference found"))
    sli = f"{numerator or ''} {denominator or ''} {_field(text, 'sli') or ''}"
    if any(re.search(pattern, sli, re.IGNORECASE) for pattern in CPU_AS_SLI_PATTERNS):
        findings.append(("WARN", "cpu_as_sli", "explain how this resource metric represents a user-visible outcome"))

    return findings


def audit_one(path):
    return audit_text(_read(path))


def _walk(target):
    if os.path.isfile(target):
        yield target
        return
    for r, _, files in os.walk(target):
        for f in files:
            if f.endswith((".md", ".json", ".yaml", ".yml")):
                yield os.path.join(r, f)


def audit(target):
    results = []
    for path in _walk(target):
        findings = audit_one(path)
        if findings:
            results.append({"path": path, "findings": findings})
    return results


def render_text(results):
    fails = sum(1 for r in results for f in r["findings"] if f[0] == "FAIL")
    warns = sum(1 for r in results for f in r["findings"] if f[0] == "WARN")
    print(f"SLO Review — {len(results)} doc(s) with findings, {fails} FAIL, {warns} WARN")
    print("")
    if not results:
        print("PASS: no issues detected.")
        return 0
    for r in results:
        print(f"== {r['path']}")
        for level, key, msg in r["findings"]:
            print(f"   [{level}] {key}: {msg}")
        print("")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slo-doc", help="Path to SLO doc or directory of docs")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--sample", action="store_true", help="Audit an embedded sample SLO doc")
    args = ap.parse_args()

    if args.sample:
        results = [{"path": "<embedded sample>", "findings": audit_text(SAMPLE_SLO_DOC)}]
    else:
        if not args.slo_doc:
            ap.error("--slo-doc is required (or use --sample)")
        if not os.path.exists(args.slo_doc):
            print(f"ERROR: not found: {args.slo_doc}", file=sys.stderr)
            return 2
        results = audit(args.slo_doc)
    if args.format == "json":
        print(json.dumps(results, indent=2))
        return 1 if any(f[0] == "FAIL" for r in results for f in r["findings"]) else 0
    return render_text(results)


if __name__ == "__main__":
    sys.exit(main())
