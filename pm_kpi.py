"""
pm_kpi.py - Project / PM KPIs.

Compares the project plan (pm_plan.json: milestones, their stories, due dates) with what actually happened in Jira (data/latest.json from
collect.py). Saves data/pm_kpis.json, which report.py adds to the dashboard.

    python pm_kpi.py

The plan file is the baseline. In a real project it would come from Jira releases;
here it is a file so the POC needs no extra Jira setup.
"""

import json
from datetime import datetime, timedelta, timezone

PLAN = "pm_plan.json"
SNAPSHOT = "data/latest.json"
OUTPUT = "data/pm_kpis.json"
IST = timezone(timedelta(hours=5, minutes=30))
STARTED = {"In Progress", "In Review", "QA", "Done"}


def parse_time(text):
    text = text.replace("Z", "+0000")
    if len(text) > 6 and text[-3] == ":":
        text = text[:-3] + text[-2:]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError(f"Unrecognised timestamp: {text}")


def end_of_day(date_text):
    """A due date means the end of that day, India time."""
    return datetime.strptime(date_text, "%Y-%m-%d").replace(hour=23, minute=59, tzinfo=IST)


def day(dt):
    return dt.astimezone(IST).strftime("%d %b")


def points(story):
    p = story.get("story_points")
    return int(p) if isinstance(p, (int, float)) and p else 0


def done_at(story):
    return next((parse_time(h["at"]) for h in reversed(story["status_history"]) if h["to"] == "Done"), None)


def main():
    with open(PLAN, encoding="utf-8") as f:
        plan = json.load(f)
    with open(SNAPSHOT, encoding="utf-8") as f:
        snap = json.load(f)

    now = datetime.fromisoformat(snap["pulled_at"])
    stories = {i["key"]: i for i in snap["issues"] if i["type"] == "Story"}
    planned_keys = [k for m in plan["milestones"] for k in m["stories"]]

    # Pace: story points finished per day since the project started
    start = datetime.strptime(plan["start_date"], "%Y-%m-%d").replace(tzinfo=IST)
    days_elapsed = max((now - start).total_seconds() / 86400, 1)
    done_points = sum(points(stories[k]) for k in planned_keys
                      if k in stories and stories[k]["status"] == "Done")
    pace = done_points / days_elapsed

    # -----------------------------------------------------------------------
    # KPI 1 - Milestone status
    # -----------------------------------------------------------------------
    rows, excluded, remaining_total = [], [], 0
    for m in plan["milestones"]:
        due = end_of_day(m["due"])
        planned = done = 0
        finished = []
        for k in m["stories"]:
            s = stories.get(k)
            if not s:
                excluded.append({"item": k, "reason": f"in the plan for {m['id']} but not found in Jira"})
                continue
            if not points(s):
                excluded.append({"item": k, "reason": f"{m['id']}: no story points, not counted"})
                continue
            planned += points(s)
            if s["status"] == "Done":
                done += points(s)
                finished.append(done_at(s))
        remaining = planned - done
        remaining_total += remaining   # milestones run in order, so a later one waits for earlier work
        if remaining == 0:
            last = max((d for d in finished if d), default=now)
            status = "Done on time" if last <= due else "Done late"
            forecast = day(last)
        else:
            projected = now + timedelta(days=remaining_total / pace) if pace else None
            forecast = day(projected) if projected else "no pace yet"
            if now > due:
                status = "Late"
            elif projected and projected <= due:
                status = "On track"
            else:
                status = "At risk"
        rows.append({"item": f"{m['id']} {m['name']}", "due": day(due), "planned_points": planned,
                     "done_points": done, "percent_done": round(done / planned * 100) if planned else 0,
                     "forecast": forecast, "status": status})

    good = sum(r["status"] in ("Done on time", "On track") for r in rows)
    value = round(good / len(rows) * 100) if rows else None
    rag = ("RED" if any(r["status"] in ("Late", "Done late") for r in rows)
           else "AMBER" if any(r["status"] == "At risk" for r in rows) else "GREEN")
    milestone_kpi = {
        "id": "pm_milestones", "name": "Milestones on track", "category": "Project (PM)",
        "source": "Plan + Jira", "unit": "%",
        "formula": "milestones done on time or forecast to finish by their due date / all milestones x 100 (forecast = work left up to and including that milestone / pace)",
        "calculation": f"{good} / {len(rows)} x 100 = {value}%  (pace {pace:.1f} points per day)",
        "value": value, "rag": rag, "target": "100%",
        "decision": "At risk: re-plan with the team now (cut scope, add help or move the date), and tell the client before it's late.",
        "breakdown": rows, "excluded": excluded,
    }

    # -----------------------------------------------------------------------
    # KPI 2 - Forecast finish vs. final due date
    # -----------------------------------------------------------------------
    final_due = end_of_day(plan["milestones"][-1]["due"])
    # Unplanned stories added to Jira are still work to do before launch
    unplanned_left = sum(points(s) for k, s in stories.items() if k not in planned_keys and s["status"] != "Done")
    remaining_total += unplanned_left
    if remaining_total == 0:
        projected_end, slack = now, (final_due - now).total_seconds() / 86400
    elif pace:
        projected_end = now + timedelta(days=remaining_total / pace)
        slack = (final_due - projected_end).total_seconds() / 86400
    else:
        projected_end, slack = None, None
    slack_value = round(slack, 1) if slack is not None else None
    forecast_kpi = {
        "id": "pm_forecast", "name": "Forecast finish vs. plan", "category": "Project (PM)",
        "source": "Plan + Jira", "unit": "days of slack",
        "formula": "final due date - (today + remaining points / pace)",
        "calculation": (f"{remaining_total} points left / {pace:.1f} per day = {remaining_total / pace:.1f} days "
                        f"-> finish {day(projected_end)} vs due {day(final_due)}") if pace and remaining_total else
                       "all planned points done" if remaining_total == 0 else "no pace yet",
        "value": slack_value,
        "rag": "GREY" if slack is None else "GREEN" if slack >= 2 else "AMBER" if slack >= 0 else "RED",
        "target": "2 or more days of slack",
        "decision": "Negative: the launch date is at risk at the current pace. Agree scope or date changes early.",
        "breakdown": [{"item": "Project (incl. unplanned work)", "points_left": remaining_total, "pace_per_day": round(pace, 1),
                       "forecast_finish": day(projected_end) if projected_end else "-", "due": day(final_due)}],
        "excluded": [],
    }

    # -----------------------------------------------------------------------
    # KPI 3 - Scope change
    # -----------------------------------------------------------------------
    unplanned = [s for k, s in stories.items() if k not in planned_keys]
    scope_value = round(len(unplanned) / len(planned_keys) * 100, 1) if planned_keys else None
    scope_kpi = {
        "id": "pm_scope", "name": "Scope change", "category": "Project (PM)",
        "source": "Plan + Jira", "unit": "%",
        "formula": "stories in Jira that are not in the plan / planned stories x 100",
        "calculation": f"{len(unplanned)} / {len(planned_keys)} x 100 = {scope_value}%",
        "value": scope_value,
        "rag": "GREEN" if scope_value <= 10 else "AMBER" if scope_value <= 20 else "RED",
        "target": "10% or less",
        "decision": "Rising: each new story needs a change request with its impact on dates and cost, agreed with the client.",
        "breakdown": [{"item": s["key"], "summary": s["summary"], "points": points(s), "status": s["status"]}
                      for s in unplanned],
        "excluded": [],
    }

    # -----------------------------------------------------------------------
    # KPI 4 - Ageing work in progress
    # -----------------------------------------------------------------------
    limit = plan.get("wip_age_limit_days", 3)
    wip_rows = []
    for k, s in stories.items():
        if s["status"] in STARTED and s["status"] != "Done":
            started = next((parse_time(h["at"]) for h in s["status_history"] if h["to"] == "In Progress"), None)
            if started:
                age = round((now - started).total_seconds() / 86400, 1)
                wip_rows.append({"item": k, "summary": s["summary"], "status": s["status"],
                                 "started": day(started), "age_days": age, "stuck": age > limit})
    wip_rows.sort(key=lambda r: -r["age_days"])
    stuck = sum(r["stuck"] for r in wip_rows)
    wip_kpi = {
        "id": "pm_wip", "name": "Ageing work in progress", "category": "Project (PM)",
        "source": "Jira", "unit": "stories stuck",
        "formula": f"stories started but not done for more than {limit} days",
        "calculation": f"{stuck} of {len(wip_rows)} stories in progress are older than {limit} days",
        "value": stuck,
        "rag": "GREEN" if stuck == 0 else "AMBER" if stuck == 1 else "RED",
        "target": "0",
        "decision": "Any stuck story: find the blocker in stand-up today (dependency, unclear requirement, missing access) and clear it or re-plan.",
        "breakdown": wip_rows, "excluded": [],
    }

    kpis = [milestone_kpi, forecast_kpi, scope_kpi, wip_kpi]
    print(f"PM KPIs for {plan['project']} - data pulled at {snap['pulled_at']}")
    for k in kpis:
        print(f"\n[{k['category']}] {k['name']} -> {k['value']} {k['unit']} [{k['rag']}]")
        print(f"  Calculation: {k['calculation']}")
        for r in k["breakdown"]:
            print("    - " + ", ".join(f"{a}={b}" for a, b in r.items() if a != "summary"))
        for e in k["excluded"]:
            print(f"    x excluded {e['item']}: {e['reason']}")

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump({"project": plan["project"], "pulled_at": snap["pulled_at"], "kpis": kpis}, f, indent=2)
    print(f"\nSaved {OUTPUT}")


if __name__ == "__main__":
    main()
