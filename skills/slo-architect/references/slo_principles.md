# SLO principles

The Google SRE Workbook canon, distilled to what matters in practice.

## SLI vs SLO vs SLA

| Term | What it is | Audience | Stakes |
|---|---|---|---|
| **SLI** (Service Level Indicator) | A measurable signal of user-perceived health (e.g., HTTP success rate) | Engineering | None directly — it's the input |
| **SLO** (Service Level Objective) | A target value or range for the SLI over a window (e.g., 99.9% over 28 days) | Engineering, internal | Engineering action when burning budget |
| **SLA** (Service Level Agreement) | A customer-facing commitment with consequences (refunds, credits) | Customers, legal, sales | Contractual; costs money to break |

Choose an internal SLO that gives the team time to act before an associated SLA breach. Compare the objectives only after checking that their populations, metrics and windows align.

## The error budget

```
error_budget = 100% − SLO_target

For 99.9% SLO over 30 days:
  time-based equivalent = 0.1% × 30d × 24h × 60min = 43.2 minutes
  event-based budget    = 0.1% × eligible events over the same 30 days
```

The whole point of SLOs: error budget makes reliability a numeric resource you can spend deliberately. Spending it on:
- New feature rollouts (some risk)
- Chaos experiments (intentional learning)
- Migrations (necessary instability)

is GOOD. Wasting it on:
- Avoidable bugs
- Bad deploys
- Unmonitored regressions

is BAD. Error budget reframes "should we ship this?" from gut feel to a budget question.

## Multi-window burn-rate alerts (the canon)

Google SRE Workbook Chapter 5: "Alerting on SLOs." The recommended structure:

| Alert | Long window | Short window | % budget burned | Severity |
|---|---|---|---|---|
| Fast burn | 1h | 5m | 2% | page |
| Slow burn | 6h | 30m | 5% | page |
| Ticket burn | 3d | 6h | 10% | ticket (no page) |

Why two windows per alert?
- **Long window** filters noise (random spikes don't fire)
- **Short window** speeds detection (alert fires the moment burn is sustained)

Single-window burn-rate alerts are either too noisy (5-min only) or too slow (30-day only).

The calculator emits threshold templates for supported positive error budgets. A 100% target permits zero bad outcomes, so ordinary burn rate is undefined.

## Choosing a target

Start with the user journey and a reporting window, for example 28 days. For request success, the numerator is the count of eligible successful requests and the denominator is the count of all eligible requests with the same labels and exclusions. Compute `100 × numerator / denominator` over the whole reporting window and report that value in percent. Treat zero eligible requests as insufficient evidence.

Compare the aggregate across representative windows, including traffic and incident patterns. A median of daily ratios can hide a high-volume bad day. Even a representative baseline is evidence about past performance. Justify the proposed target with user impact, measured aggregates and any investment needed to support it.

**Reality-check ranges:**

| User-perceived service | Typical target |
|---|---|
| Internal tool, occasional use | 99% |
| Standard customer-facing app | 99.9% |
| Commerce / payments | 99.95% |
| Critical infrastructure | 99.99% |
| Hyperscale (Google, AWS) | 99.999% (and only for tiny scope) |

For a 99.99% target, document why the user journey needs it and which measured outcomes, risks and concrete reliability investments support it.

## Choosing a window

| Window | Use when | Trade-off |
|---|---|---|
| 7 days | Need fast feedback; system changes weekly | High noise, fast learning |
| 28 days | Default for most services | Balanced |
| 30 days | Calendar-month aligned (board reports) | Slightly more noise than 28 |
| 90 days | Slow-changing systems, contract reporting | Too slow for engineering feedback |

28 days = 4 calendar weeks. Recommended unless you have a specific reason otherwise.

## Error budget policy (the missing half)

An SLO without a policy is a wish. The policy answers:

> When the error budget is burned, what changes?

Standard policy options:

| State | Action |
|---|---|
| Budget healthy (>50% remaining) | Normal operation; ship features, run experiments |
| Budget at 50% | Heightened review on risky changes |
| Budget exhausted (<10%) | Freeze risky deploys; focus on reliability work |
| Budget violated | Postmortem; SLO revision; blameless review |

Without an agreed policy, burning budget is just a number.

## SLO ownership

Every SLO has exactly one owning team. The owner is responsible for:
- Keeping the SLI definition correct as the system evolves
- Making sure burn-rate alerts route to the right team
- Quarterly review and revision
- Writing the postmortem when SLO is violated

Without an owner, SLOs bit-rot (SLI definitions drift, alerts route to wrong teams, reviews never happen).

## When NOT to define an SLO

- For internal tooling that breaks rarely and doesn't gate revenue
- For experimental features that may be removed in 30 days
- For systems where you can't measure user experience (revisit when you can)
- As performance theater — measuring without acting on burn

## Review cadence

- **Quarterly** — minimum for any active SLO
- **Monthly** — recommended for systems under active development
- **Weekly** — only during incident-recovery windows

The point of review: "is this SLO still right?" Tightening, loosening, or removing an SLO is a normal outcome. SLOs are not contracts; they are calibration knobs.

## Reading

- *Google SRE Workbook* (Beyer, Murphy, Rensin et al.) — Chapter 2 (SLO design), Chapter 5 (alerting on SLOs). Free at sre.google/workbook.
- *Implementing Service Level Objectives* (Alex Hidalgo) — covers operationalization beyond Google's frame.
- The SLO Reference Architecture (slo.dev) — community-maintained.
