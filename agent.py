"""
agent.py - Rule-based Jira update agent.

Observe -> Decide -> Act:
  Observe: reads the calculated KPIs (data/kpis.json).
  Decide:  applies simple, explainable rules to find what needs attention.
  Act:     writes back to Jira - comments and labels on the affected tickets,
           plus a KPI summary comment on a "KPI Report" ticket.

    python agent.py           # dry run: shows what it WOULD do, changes nothing
    python agent.py --apply   # actually updates Jira

Safe to re-run: a ticket that already carries the agent's label is skipped,
so the same issue is never flagged twice. Only the summary is posted each run,
which builds a history of KPI snapshots on the report ticket.
"""

import json
import os
import sys
from datetime import datetime

import requests
from dotenv import load_dotenv

load_dotenv()

JIRA_URL = os.getenv("JIRA_BASE_URL", "").rstrip("/")
AUTH = (os.getenv("JIRA_EMAIL", ""), os.getenv("JIRA_API_TOKEN", ""))
PROJECT = os.getenv("JIRA_PROJECT_KEY", "")
KPIS = "data/kpis.json"
REPORT_LABEL = "kpi-report"


# ---------------------------------------------------------------------------
# Jira helpers
# ---------------------------------------------------------------------------
def jira(method, path, **kwargs):
    resp = requests.request(method, f"{JIRA_URL}/rest/api/3{path}", auth=AUTH,
                            headers={"Accept": "application/json"}, timeout=30, **kwargs)
    if not resp.ok:
        print(f"  [warn] {method} {path} -> HTTP {resp.status_code}: {resp.text[:200]}")
    return resp


def adf(lines):
    """Turn a list of text lines into Atlassian Document Format paragraphs."""
    return {"type": "doc", "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": line}]}
                        for line in lines if line]}


def labels_of(key):
    resp = jira("GET", f"/issue/{key}", params={"fields": "labels"})
    return resp.json()["fields"].get("labels", []) if resp.ok else []


def add_comment(key, lines):
    jira("POST", f"/issue/{key}/comment", json={"body": adf(lines)})


def add_label(key, label):
    jira("PUT", f"/issue/{key}", json={"update": {"labels": [{"add": label}]}})


def report_ticket(apply):
    """Find the KPI Report ticket, or create it on the first real run."""
    resp = jira("GET", "/search/jql",
                params={"jql": f'project = {PROJECT} AND labels = "{REPORT_LABEL}"',
                        "fields": "summary", "maxResults": 1})
    issues = resp.json().get("issues", []) if resp.ok else []
    if issues:
        return issues[0]["key"]
    if not apply:
        return "(new KPI Report ticket)"
    resp = jira("POST", "/issue", json={"fields": {
        "project": {"key": PROJECT}, "issuetype": {"name": "Task"},
        "summary": "KPI Report - automated engineering KPIs",
        "labels": [REPORT_LABEL],
        "description": adf(["Created by the KPI agent. Each comment is one KPI snapshot."]),
    }})
    return resp.json()["key"] if resp.ok else None


# ---------------------------------------------------------------------------
# Decide: rules. Each returns a list of actions (ticket, label, comment lines).
# ---------------------------------------------------------------------------
def rule_unlabelled_bugs(kpis):
    """Bugs excluded from defect leakage because nobody recorded where they were found."""
    actions = []
    for e in kpis["defect_leakage"]["excluded"]:
        actions.append({"key": e["item"], "label": "kpi-needs-found-in", "comment": [
            "[KPI agent] This bug has no found-in label (found-dev / found-qa / found-uat / found-prod).",
            "It is excluded from the Defect Leakage KPI until it is labelled.",
            "Action for QA: please add the stage where this bug was found.",
        ]})
    return actions


def rule_churn_outliers(kpis):
    """Stories whose code change is far above the team average for their size."""
    k = kpis["churn_per_point"]
    actions = []
    for r in k["breakdown"]:
        if r.get("outlier"):
            actions.append({"key": r["item"], "label": "kpi-churn-outlier", "comment": [
                f"[KPI agent] Code churn is {r['churn_per_point']} lines per point "
                f"({r['churn']} lines for {r['points']} points); team average is {k['value']}.",
                "This is more than 2x the team average.",
                "Action for BA / Dev: check whether the story was under-estimated or the PR should be split.",
            ]})
    return actions


def rule_rubber_stamps(kpis):
    """Large PRs merged with zero review comments - flagged on the linked Jira story."""
    actions = []
    for r in kpis["rubber_stamp"]["breakdown"]:
        if r["rubber_stamped"] and r.get("jira"):
            actions.append({"key": r["jira"], "label": "kpi-rubber-stamp", "comment": [
                f"[KPI agent] {r['item']} ({r['lines_changed']} lines) was merged with no review comments.",
                "Large PRs merged without review are a quality risk, especially for AI-assisted code.",
                "Action for Tech Lead / Architect: please do a post-merge review.",
            ]})
    return actions


def summary_lines(data, kpis):
    pulled = datetime.fromisoformat(data["pulled_at"]).astimezone().strftime("%d %b %Y %H:%M")
    lines = [f"[KPI agent] KPI snapshot - data pulled {pulled}"]
    for k in kpis.values():
        lines.append(f"{k['rag']:<5} {k['name']}: {k['value']} {k['unit']}  ({k['calculation']})")
    reds = [k["name"] for k in kpis.values() if k["rag"] == "RED"]
    lines.append("Needs attention: " + (", ".join(reds) if reds else "nothing is red."))
    return lines


# ---------------------------------------------------------------------------
def main():
    apply = "--apply" in sys.argv
    with open(KPIS, encoding="utf-8") as f:
        data = json.load(f)
    kpis = {k["id"]: k for k in data["kpis"]}

    print(f"KPI agent - {'APPLYING changes to Jira' if apply else 'DRY RUN (no changes)'}")

    actions = rule_unlabelled_bugs(kpis) + rule_churn_outliers(kpis) + rule_rubber_stamps(kpis)
    done = skipped = 0
    for a in actions:
        if a["label"] in labels_of(a["key"]):
            print(f"  skip  {a['key']}: already flagged ({a['label']})")
            skipped += 1
            continue
        print(f"  flag  {a['key']}: {a['label']}")
        if apply:
            add_comment(a["key"], a["comment"])
            add_label(a["key"], a["label"])
        done += 1

    target = report_ticket(apply)
    print(f"  post  KPI summary -> {target}")
    for line in summary_lines(data, kpis):
        print(f"        {line}")
    if apply and target:
        add_comment(target, summary_lines(data, kpis))

    print(f"\n{done} ticket(s) flagged, {skipped} already flagged, summary posted to {target}."
          + ("" if apply else "\nDry run only. Use --apply to update Jira."))


if __name__ == "__main__":
    main()
