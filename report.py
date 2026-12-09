"""
report.py - Builds a single-file HTML dashboard from data/kpis.json.

    python report.py

The page shows, for every KPI: the value and RAG status, the formula, the actual
calculation with numbers, the item-by-item breakdown, and what was excluded and why.
It has no internet dependencies, so it works offline on any laptop or projector.
"""

import html
import json
from datetime import datetime

KPIS = "data/kpis.json"
PM_KPIS = "data/pm_kpis.json"
OUTPUT = "report.html"

RAG_COLOURS = {"GREEN": "#1e8e3e", "AMBER": "#e37400", "RED": "#d93025",
               "GREY": "#80868b", "INFO": "#1a73e8"}

# Which breakdown column gets a mini bar chart, per KPI.
BAR_COLUMN = {"cycle_time": "hours", "review_density": "density",
              "churn_per_point": "churn_per_point", "rubber_stamp": "lines_changed"}

COLUMN_LABELS = {
    "item": "Item", "summary": "Summary", "found_in": "Found in", "leaked": "Leaked?",
    "started": "Started (In Progress)", "done": "Done", "hours": "Hours",
    "jira": "Jira", "comments": "Review comments", "lines_changed": "Lines changed",
    "density": "Comments / 100 lines", "churn": "Lines churned", "points": "Story points",
    "churn_per_point": "Churn / point", "outlier": "Outlier?", "rubber_stamped": "Rubber-stamped?",
    "commits": "Commits", "first_pass": "Approved first pass?",
    "due": "Due", "planned_points": "Planned points", "done_points": "Done points", "percent_done": "% done",
    "forecast": "Forecast finish", "status": "Status", "points_left": "Points left", "pace_per_day": "Pace (points/day)",
    "forecast_finish": "Forecast finish", "cost_per_point": "Cost per point", "started_points": "Started points",
    "budget": "Budget", "age_days": "Age (days)", "stuck": "Stuck?",
}


def esc(value):
    return html.escape(str(value))


def fmt(key, value):
    if isinstance(value, bool):
        flagged = key in ("leaked", "outlier", "rubber_stamped", "stuck")
        if value:
            return '<span class="flag">Yes</span>' if flagged else "Yes"
        return "No"
    if value is None:
        return "-"
    if key in ("started", "done"):
        return esc(str(value)[:16].replace("T", " "))
    return esc(value)


def breakdown_table(kpi):
    rows = kpi["breakdown"]
    if not rows:
        return '<p class="muted">No items yet.</p>'
    cols = list(rows[0].keys())
    bar_col = BAR_COLUMN.get(kpi["id"])
    bar_max = max((r.get(bar_col) or 0) for r in rows) if bar_col else 0

    head = "".join(f"<th>{esc(COLUMN_LABELS.get(c, c))}</th>" for c in cols)
    body = []
    for r in rows:
        cells = []
        for c in cols:
            content = fmt(c, r[c])
            if c == bar_col and bar_max:
                width = (r[c] or 0) / bar_max * 100
                content = (f'<div class="bar-cell"><div class="bar" style="width:{width:.0f}%">'
                           f'</div><span>{content}</span></div>')
            cells.append(f"<td>{content}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def excluded_list(kpi):
    if not kpi["excluded"]:
        return ""
    items = "".join(f"<li><b>{esc(e['item'])}</b>: {esc(e['reason'])}</li>" for e in kpi["excluded"])
    return (f'<details><summary>Excluded from this KPI ({len(kpi["excluded"])}) - and why</summary>'
            f"<ul>{items}</ul></details>")


def tile(kpi):
    colour = RAG_COLOURS.get(kpi["rag"], "#80868b")
    value = "-" if kpi["value"] is None else kpi["value"]
    return (f'<a class="tile" href="#{kpi["id"]}" style="border-top-color:{colour}">'
            f'<div class="cat">{esc(kpi["category"])}</div>'
            f'<div class="name">{esc(kpi["name"])}</div>'
            f'<div class="value">{esc(value)} <small>{esc(kpi["unit"])}</small></div>'
            f'<div class="rag" style="background:{colour}">{esc(kpi["rag"])}</div></a>')


def section(kpi):
    colour = RAG_COLOURS.get(kpi["rag"], "#80868b")
    value = "-" if kpi["value"] is None else kpi["value"]
    return f"""
<section id="{kpi['id']}">
  <h2><span class="dot" style="background:{colour}"></span>{esc(kpi['name'])}
      <span class="muted">| {esc(kpi['category'])} | source: {esc(kpi['source'])}</span></h2>
  <div class="math">
    <div><span class="label">Formula</span>{esc(kpi['formula'])}</div>
    <div><span class="label">Calculation</span><code>{esc(kpi['calculation'])}</code></div>
    <div><span class="label">Result</span><b>{esc(value)} {esc(kpi['unit'])}</b>
         &nbsp;[{esc(kpi['rag'])}] &nbsp; target {esc(kpi['target'])}</div>
    <div><span class="label">Decision</span>{esc(kpi['decision'])}</div>
  </div>
  {breakdown_table(kpi)}
  {excluded_list(kpi)}
</section>"""


def main():
    with open(KPIS, encoding="utf-8") as f:
        data = json.load(f)

    pulled = datetime.fromisoformat(data["pulled_at"]).astimezone()
    pulled_text = pulled.strftime("%d %b %Y, %H:%M:%S")
    thresholds = "".join(f"<li>{esc(k)}: {esc(v)}</li>" for k, v in data["thresholds"].items())

    # Project / PM KPIs (from pm_kpi.py). Optional: if the file is missing or broken, the page still builds.
    pm_html = ""
    try:
        with open(PM_KPIS, encoding="utf-8") as f:
            pm = json.load(f)
        pm_html = (f'<h2 class="part">Project KPIs (PM) - {esc(pm["project"])}</h2>'
                   f'<p class="muted">Plan baseline from pm_plan.json compared with live Jira progress.</p>'
                   f'<div class="tiles">{"".join(tile(k) for k in pm["kpis"])}</div>'
                   f'{"".join(section(k) for k in pm["kpis"])}')
    except Exception as e:
        print(f"Note: PM KPIs not shown ({e.__class__.__name__}). Run pm_kpi.py to add them.")

    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>KPI dashboard - {esc(data['project'])}</title>
<style>
  body {{ font-family: Segoe UI, Arial, sans-serif; margin: 0; background: #f6f7f9; color: #202124; font-size: 17px; }}
  header {{ background: #1f2a44; color: #fff; padding: 22px 36px; }}
  header h1 {{ margin: 0; font-size: 28px; }}
  header .fresh {{ margin-top: 6px; font-size: 18px; color: #c8d1e6; }}
  main {{ padding: 24px 36px; max-width: 1200px; }}
  .tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px; }}
  .tile {{ background: #fff; border-radius: 8px; border-top: 6px solid; padding: 16px;
          text-decoration: none; color: inherit; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  .tile .cat {{ font-size: 13px; text-transform: uppercase; color: #5f6368; letter-spacing: .5px; }}
  .tile .name {{ font-weight: 600; margin: 4px 0 10px; min-height: 44px; }}
  .tile .value {{ font-size: 30px; font-weight: 700; }}
  .tile .value small {{ font-size: 14px; font-weight: 400; color: #5f6368; }}
  .tile .rag {{ display: inline-block; color: #fff; padding: 2px 10px; border-radius: 10px;
               font-size: 13px; margin-top: 8px; }}
  section {{ background: #fff; border-radius: 8px; padding: 20px 24px; margin-top: 24px;
            box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  h2 {{ margin-top: 0; font-size: 22px; }}
  .dot {{ display: inline-block; width: 14px; height: 14px; border-radius: 50%; margin-right: 10px; }}
  .muted {{ color: #5f6368; font-weight: 400; font-size: 15px; }}
  .math {{ background: #f1f3f4; border-radius: 6px; padding: 12px 16px; margin-bottom: 16px; line-height: 1.9; }}
  .label {{ display: inline-block; width: 110px; font-weight: 600; color: #5f6368; }}
  code {{ font-size: 18px; background: #fff; padding: 2px 8px; border-radius: 4px; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 15px; }}
  th, td {{ text-align: left; padding: 7px 10px; border-bottom: 1px solid #e8eaed; }}
  th {{ background: #fafafa; }}
  .bar-cell {{ position: relative; min-width: 140px; }}
  .bar {{ position: absolute; left: 0; top: 0; bottom: 0; background: #d2e3fc; border-radius: 3px; }}
  .bar-cell span {{ position: relative; padding-left: 6px; }}
  .flag {{ color: #d93025; font-weight: 700; }}
  details {{ margin-top: 12px; }}
  summary {{ cursor: pointer; color: #1a73e8; }}
  footer {{ padding: 10px 36px 40px; color: #5f6368; font-size: 14px; }}
  h2.part {{ font-size: 26px; margin: 48px 0 4px; padding-top: 24px; border-top: 2px solid #c9ced6; }}
</style></head>
<body>
<header>
  <h1>Engineering KPI dashboard - project {esc(data['project'])}</h1>
  <div class="fresh">Live data from Jira + Bitbucket, pulled at <b>{esc(pulled_text)}</b></div>
</header>
<main>
  <div class="tiles">{''.join(tile(k) for k in data['kpis'])}</div>
  {''.join(section(k) for k in data['kpis'])}
  {pm_html}
</main>
<footer>
  <details><summary>Thresholds used (configurable per project)</summary><ul>{thresholds}</ul></details>
  <p>Every value is calculated by deterministic, rule-based code from the raw snapshot in data/.
     Re-run: collect.py -> kpi.py -> report.py.</p>
</footer>
</body></html>"""

    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"Saved {OUTPUT} (data pulled at {pulled_text})")


if __name__ == "__main__":
    main()
