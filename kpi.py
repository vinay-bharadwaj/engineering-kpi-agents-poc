"""
kpi.py - KPI calculator.

Reads the latest snapshot (data/latest.json) made by collect.py and calculates
each KPI with its full working: formula, inputs, item-by-item breakdown, and
anything excluded (with the reason).

    python kpi.py

Design rule: every number is plain, deterministic Python. Same input -> same output,
and every figure can be traced back to specific Jira tickets and Bitbucket PRs.
Results are also saved to data/kpis.json for the report and the Jira update agent.
"""

import json
import re
from datetime import datetime
from statistics import median

SNAPSHOT = "data/latest.json"
OUTPUT = "data/kpis.json"

# Thresholds live in one place so they can be tuned per project.
THRESHOLDS = {
    # Defect leakage %: lower is better
    "leakage_green_max": 10, "leakage_amber_max": 20,
    # Cycle time in hours: lower is better
    "cycle_green_max_h": 72, "cycle_amber_max_h": 120,
    # Review comments per 100 lines changed: healthy band
    "density_green_min": 1, "density_green_max": 5,
    "density_amber_min": 0.5, "density_amber_max": 10,
    # A PR at or above this size should never merge without review comments.
    # Low for the sandbox; around 200 lines is typical for a real team.
    "large_pr_lines": 50,
    # Rubber-stamp rate %: lower is better
    "stamp_green_max": 0, "stamp_amber_max": 20,
    # LOC churn per point: flag stories above this multiple of the team average
    "churn_outlier_multiple": 2,
    # Count churn only for stories that are Done (True) or for all linked stories (False)
    "churn_done_only": False,
    # First-pass PR approval %: higher is better
    "first_pass_green_min": 80, "first_pass_amber_min": 60,
}

LEAKED = {"found-uat", "found-prod"}       # found after QA: escaped
CAUGHT = {"found-dev", "found-qa"}         # found before UAT: caught in time


def key_order(key):
    """Sort POC-4 before POC-10 (numeric, not alphabetical)."""
    m = re.search(r"(\d+)$", str(key))
    return int(m.group(1)) if m else 0


def clean_points(p):
    """Show 3 instead of 3.0."""
    return int(p) if isinstance(p, float) and p.is_integer() else p


def parse_time(text):
    """Jira and Bitbucket timestamps, e.g. 2026-11-30T19:45:12.345+0530."""
    text = text.replace("Z", "+0000")
    if len(text) > 6 and text[-3] == ":":            # +05:30 -> +0530
        text = text[:-3] + text[-2:]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError(f"Unrecognised timestamp: {text}")


def rag_lower_better(value, green_max, amber_max):
    if value is None:
        return "GREY"
    return "GREEN" if value <= green_max else "AMBER" if value <= amber_max else "RED"


# ---------------------------------------------------------------------------
# KPI 1 - Quality: Defect leakage %
# ---------------------------------------------------------------------------
def defect_leakage(issues):
    bugs = [i for i in issues if i["type"] == "Bug"]
    rows, excluded = [], []
    for b in bugs:
        found = next((l for l in b["labels"] if l in LEAKED | CAUGHT), None)
        if not found:
            excluded.append({"item": b["key"], "reason": "no found-* label"})
            continue
        rows.append({"item": b["key"], "summary": b["summary"], "found_in": found,
                     "leaked": found in LEAKED})

    leaked = sum(r["leaked"] for r in rows)
    total = len(rows)
    value = round(leaked / total * 100, 1) if total else None
    t = THRESHOLDS
    return {
        "id": "defect_leakage", "name": "Defect leakage", "category": "Quality",
        "source": "Jira", "unit": "%",
        "formula": "bugs found in UAT or Production / all classified bugs x 100",
        "calculation": f"{leaked} / {total} x 100 = {value}%" if total else "no classified bugs",
        "value": value,
        "rag": rag_lower_better(value, t["leakage_green_max"], t["leakage_amber_max"]),
        "target": f"<= {t['leakage_green_max']}%",
        "decision": "Red: strengthen QA regression before UAT; review why defects escaped.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# KPI 2 - Execution: Average cycle time
# ---------------------------------------------------------------------------
def cycle_time(issues):
    stories = [i for i in issues if i["type"] == "Story"]
    rows, excluded = [], []
    for s in stories:
        hist = s["status_history"]
        start = next((h["at"] for h in hist if h["to"] == "In Progress"), None)
        end = next((h["at"] for h in reversed(hist) if h["to"] == "Done"), None)
        if not end:
            excluded.append({"item": s["key"], "reason": f"not done yet (status: {s['status']})"})
            continue
        if not start:
            excluded.append({"item": s["key"], "reason": "never moved to In Progress"})
            continue
        hours = (parse_time(end) - parse_time(start)).total_seconds() / 3600
        rows.append({"item": s["key"], "summary": s["summary"], "started": start,
                     "done": end, "hours": round(hours, 1)})

    hours = [r["hours"] for r in rows]
    value = round(sum(hours) / len(hours), 1) if hours else None
    t = THRESHOLDS
    calc = (f"({' + '.join(str(h) for h in hours)}) / {len(hours)} = {value} h"
            if hours else "no completed stories yet")
    return {
        "id": "cycle_time", "name": "Average cycle time", "category": "Execution",
        "source": "Jira (status history)", "unit": "hours",
        "formula": "average of (first move to Done - first move to In Progress), completed stories",
        "calculation": calc,
        "value": value, "median": round(median(hours), 1) if hours else None,
        "rag": rag_lower_better(value, t["cycle_green_max_h"], t["cycle_amber_max_h"]),
        "target": f"<= {t['cycle_green_max_h']} h",
        "decision": "Red: find the slowest stage (review or QA wait) and fix that bottleneck.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# KPI 3 - Best Practices: Review density
# ---------------------------------------------------------------------------
def review_density(prs):
    rows, excluded = [], []
    for p in prs:
        lines = p["lines_added"] + p["lines_removed"]
        if lines == 0:
            excluded.append({"item": f"PR #{p['id']}", "reason": "no lines changed"})
            continue
        rows.append({"item": f"PR #{p['id']}", "jira": p["jira_key"], "comments": p["comments_inline"],
                     "lines_changed": lines,
                     "density": round(p["comments_inline"] / lines * 100, 2)})

    comments = sum(r["comments"] for r in rows)
    lines = sum(r["lines_changed"] for r in rows)
    value = round(comments / lines * 100, 2) if lines else None
    t = THRESHOLDS
    if value is None:
        rag = "GREY"
    elif t["density_green_min"] <= value <= t["density_green_max"]:
        rag = "GREEN"
    elif t["density_amber_min"] <= value <= t["density_amber_max"]:
        rag = "AMBER"
    else:
        rag = "RED"
    return {
        "id": "review_density", "name": "Review density", "category": "Best Practices",
        "source": "Bitbucket", "unit": "comments per 100 lines",
        "formula": "total inline review comments / total lines changed x 100 (all PRs)",
        "calculation": f"{comments} / {lines} x 100 = {value}",
        "value": value, "rag": rag,
        "target": f"{t['density_green_min']}-{t['density_green_max']} per 100 lines",
        "decision": "Too low: reviews are shallow. Too high: unclear requirements or poor code quality.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# KPI 4 - Utilization: LOC churn per story point
# ---------------------------------------------------------------------------
def churn_per_point(issues, prs):
    stories = {i["key"]: i for i in issues if i["type"] == "Story"}
    points = {k: clean_points(i["story_points"]) for k, i in stories.items()}
    churn_by_story, excluded = {}, []
    for p in prs:
        key = p["jira_key"]
        if not key:
            excluded.append({"item": f"PR #{p['id']}", "reason": "no Jira key in branch/title"})
            continue
        if not points.get(key):
            excluded.append({"item": f"PR #{p['id']}", "reason": f"{key} has no story points"})
            continue
        if THRESHOLDS["churn_done_only"] and stories[key]["status"] != "Done":
            excluded.append({"item": f"PR #{p['id']}", "reason": f"{key} not done yet"})
            continue
        churn_by_story[key] = churn_by_story.get(key, 0) + p["lines_added"] + p["lines_removed"]

    rows = [{"item": k, "churn": c, "points": points[k], "churn_per_point": round(c / points[k], 1)}
            for k, c in sorted(churn_by_story.items(), key=lambda kv: key_order(kv[0]))]
    total_churn = sum(r["churn"] for r in rows)
    total_points = sum(r["points"] for r in rows)
    value = round(total_churn / total_points, 1) if total_points else None
    limit = value * THRESHOLDS["churn_outlier_multiple"] if value else None
    for r in rows:
        r["outlier"] = bool(limit and r["churn_per_point"] > limit)
    return {
        "id": "churn_per_point", "name": "LOC churn per story point", "category": "Utilization",
        "source": "Bitbucket + Jira", "unit": "lines per point",
        "formula": "(lines added + lines removed across linked PRs) / story points",
        "calculation": f"{total_churn} / {clean_points(float(total_points))} = {value}" if total_points else "no data",
        "value": value, "rag": "INFO",
        "target": f"trend only; flag stories > {THRESHOLDS['churn_outlier_multiple']}x team average",
        "decision": "Outliers: story was under-estimated or the PR should have been split.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# KPI 5 (add-on, AI era) - Best Practices: Rubber-stamp rate
# ---------------------------------------------------------------------------
def rubber_stamp_rate(prs):
    size = THRESHOLDS["large_pr_lines"]
    rows, excluded = [], []
    for p in prs:
        lines = p["lines_added"] + p["lines_removed"]
        if p["state"] != "MERGED":
            excluded.append({"item": f"PR #{p['id']}", "reason": f"not merged ({p['state']})"})
            continue
        if lines < size:
            excluded.append({"item": f"PR #{p['id']}", "reason": f"small PR ({lines} < {size} lines)"})
            continue
        rows.append({"item": f"PR #{p['id']}", "jira": p["jira_key"], "lines_changed": lines,
                     "comments": p["comments_inline"], "rubber_stamped": p["comments_inline"] == 0})

    stamped = sum(r["rubber_stamped"] for r in rows)
    value = round(stamped / len(rows) * 100, 1) if rows else None
    t = THRESHOLDS
    return {
        "id": "rubber_stamp", "name": "Rubber-stamp rate (AI-era add-on)",
        "category": "Best Practices", "source": "Bitbucket", "unit": "%",
        "formula": f"merged PRs >= {size} lines with zero review comments / all merged PRs >= {size} lines x 100",
        "calculation": f"{stamped} / {len(rows)} x 100 = {value}%" if rows else "no large merged PRs yet",
        "value": value,
        "rag": rag_lower_better(value, t["stamp_green_max"], t["stamp_amber_max"]),
        "target": "0%",
        "decision": "Rising: large (often AI-generated) PRs are merged unreviewed. Cap PR size or require a second reviewer.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
# KPI 6 (add-on, AI era) - Execution: First-pass PR approval rate
# ---------------------------------------------------------------------------
def first_pass_approval(prs):
    """A PR with one commit was approved as first raised. More commits = rework after review."""
    rows, excluded = [], []
    for p in prs:
        if p["state"] != "MERGED":
            excluded.append({"item": f"PR #{p['id']}", "reason": f"not merged ({p['state']})"})
            continue
        rows.append({"item": f"PR #{p['id']}", "jira": p["jira_key"], "commits": p["commit_count"],
                     "first_pass": p["commit_count"] <= 1})

    passed = sum(r["first_pass"] for r in rows)
    value = round(passed / len(rows) * 100, 1) if rows else None
    t = THRESHOLDS
    if value is None:
        rag = "GREY"
    else:
        rag = ("GREEN" if value >= t["first_pass_green_min"]
               else "AMBER" if value >= t["first_pass_amber_min"] else "RED")
    return {
        "id": "first_pass", "name": "First-pass PR approval (AI-era add-on)",
        "category": "Execution", "source": "Bitbucket", "unit": "%",
        "formula": "merged PRs with no rework commit / all merged PRs x 100",
        "calculation": f"{passed} / {len(rows)} x 100 = {value}%" if rows else "no merged PRs yet",
        "value": value, "rag": rag,
        "target": f">= {t['first_pass_green_min']}%",
        "decision": "Falling: developers are sending AI output for review before checking it themselves. Add a self-review checklist.",
        "breakdown": rows, "excluded": excluded,
    }


# ---------------------------------------------------------------------------
def print_kpi(k):
    print(f"\n[{k['category']}] {k['name']}  ->  {k['value']} {k['unit']}  [{k['rag']}]")
    print(f"  Source:      {k['source']}")
    print(f"  Formula:     {k['formula']}")
    print(f"  Calculation: {k['calculation']}")
    print(f"  Target:      {k['target']}")
    for r in k["breakdown"]:
        print("    - " + ", ".join(f"{key}={val}" for key, val in r.items() if key not in ("summary",)))
    for e in k["excluded"]:
        print(f"    x excluded {e['item']}: {e['reason']}")


def main():
    with open(SNAPSHOT, encoding="utf-8") as f:
        snap = json.load(f)
    issues, prs = snap["issues"], snap["pull_requests"]

    kpis = [defect_leakage(issues), cycle_time(issues), review_density(prs),
            churn_per_point(issues, prs), rubber_stamp_rate(prs), first_pass_approval(prs)]

    print(f"KPIs for {snap['project']} - data pulled at {snap['pulled_at']}")
    for k in kpis:
        print_kpi(k)

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump({"project": snap["project"], "pulled_at": snap["pulled_at"],
                   "thresholds": THRESHOLDS, "kpis": kpis}, f, indent=2)
    print(f"\nSaved {OUTPUT}")


if __name__ == "__main__":
    main()
