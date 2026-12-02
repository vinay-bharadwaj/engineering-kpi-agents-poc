"""
collect.py - Collector agent.

Pulls live data from Jira and Bitbucket for one pilot project and saves it
as a timestamped JSON snapshot in the data/ folder.

    python collect.py

Why save a snapshot?
  1. Audit trail: every KPI can be traced back to the exact raw data it came from.
  2. Offline fallback: if the network fails during the demo, the report can use the last snapshot.
  3. Repeatability: the calculator always works from a fixed, saved input.
"""

import json
import os
import re
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

JIRA_URL = os.getenv("JIRA_BASE_URL", "").rstrip("/")
JIRA_AUTH = (os.getenv("JIRA_EMAIL", ""), os.getenv("JIRA_API_TOKEN", ""))
PROJECT = os.getenv("JIRA_PROJECT_KEY", "")

BB_API = (f"https://api.bitbucket.org/2.0/repositories/"
          f"{os.getenv('BB_WORKSPACE', '')}/{os.getenv('BB_REPO', '')}")
BB_AUTH = (os.getenv("BB_EMAIL", os.getenv("JIRA_EMAIL", "")), os.getenv("BB_API_TOKEN", ""))

DATA_DIR = "data"

# A Jira key looks like POC-12. Used to link each PR to its Jira ticket.
JIRA_KEY_PATTERN = re.compile(rf"\b{re.escape(PROJECT)}-\d+\b")


# ---------------------------------------------------------------------------
# Jira
# ---------------------------------------------------------------------------
def jira_get(path, params=None):
    resp = requests.get(f"{JIRA_URL}/rest/api/3{path}", params=params, auth=JIRA_AUTH,
                        headers={"Accept": "application/json"}, timeout=30)
    resp.raise_for_status()
    return resp.json()


def story_points_field():
    for f in jira_get("/field"):
        if f["name"].lower() in ("story point estimate", "story points"):
            return f["id"]
    return None


def search_issues(jql, fields):
    """Run a JQL search and return all matching issues, page by page."""
    issues, token = [], None
    while True:
        params = {"jql": jql, "fields": ",".join(fields), "maxResults": 100}
        if token:
            params["nextPageToken"] = token
        page = jira_get("/search/jql", params)
        issues.extend(page.get("issues", []))
        token = page.get("nextPageToken")
        if not token or page.get("isLast", True):
            return issues


def status_history(key):
    """Every status change for one issue: [{'at': time, 'from': 'To Do', 'to': 'In Progress'}]."""
    changes, start = [], 0
    while True:
        page = jira_get(f"/issue/{key}/changelog", {"startAt": start, "maxResults": 100})
        for entry in page.get("values", []):
            for item in entry.get("items", []):
                if item.get("field") == "status":
                    changes.append({"at": entry["created"],
                                    "from": item.get("fromString"),
                                    "to": item.get("toString")})
        start += page.get("maxResults", 100)
        if page.get("isLast", True) or start >= page.get("total", 0):
            break
    return sorted(changes, key=lambda c: c["at"])


def collect_jira():
    sp_field = story_points_field()
    fields = ["summary", "issuetype", "status", "labels", "created", "resolutiondate"]
    if sp_field:
        fields.append(sp_field)

    raw = search_issues(f"project = {PROJECT} AND issuetype in (Story, Bug) ORDER BY key ASC",
                        fields)
    issues = []
    for it in raw:
        f = it["fields"]
        issues.append({
            "key": it["key"],
            "type": f["issuetype"]["name"],
            "summary": f["summary"],
            "status": f["status"]["name"],
            "labels": f.get("labels", []),
            "story_points": f.get(sp_field) if sp_field else None,
            "created": f["created"],
            "resolved": f.get("resolutiondate"),
            "status_history": status_history(it["key"]),
        })
    return issues


# ---------------------------------------------------------------------------
# Bitbucket
# ---------------------------------------------------------------------------
def bb_get_all(url, params=None):
    """Bitbucket returns results in pages with a 'next' link; follow it to the end."""
    values = []
    while url:
        resp = requests.get(url, params=params, auth=BB_AUTH, timeout=30)
        resp.raise_for_status()
        page = resp.json()
        values.extend(page.get("values", []))
        url, params = page.get("next"), None   # 'next' already contains the params
    return values


def linked_jira_key(pr):
    """Find the Jira key in the branch name, then the title, then the description."""
    for text in (pr["source"]["branch"]["name"], pr.get("title", ""), pr.get("description", "")):
        match = JIRA_KEY_PATTERN.search(text or "")
        if match:
            return match.group(0)
    return None


def collect_bitbucket():
    prs = bb_get_all(f"{BB_API}/pullrequests",
                     {"state": ["OPEN", "MERGED", "DECLINED"], "pagelen": 50})
    result = []
    for pr in prs:
        pr_id = pr["id"]

        # Diffstat: lines added / removed per file in this PR
        diff = bb_get_all(f"{BB_API}/pullrequests/{pr_id}/diffstat")
        added = sum(d.get("lines_added", 0) for d in diff)
        removed = sum(d.get("lines_removed", 0) for d in diff)

        # Review comments: count inline (code-level) comments, ignore deleted ones
        comments = [c for c in bb_get_all(f"{BB_API}/pullrequests/{pr_id}/comments")
                    if not c.get("deleted")]
        inline = [c for c in comments if c.get("inline")]

        # Commits: more than one commit usually means rework after review.
        # Ignore merge commits (they have 2+ parents): Bitbucket lists the merge commit
        # on merged PRs, which would wrongly make every merged PR look reworked.
        commits = [c for c in bb_get_all(f"{BB_API}/pullrequests/{pr_id}/commits")
                   if len(c.get("parents", [])) < 2]

        result.append({
            "id": pr_id,
            "title": pr["title"],
            "branch": pr["source"]["branch"]["name"],
            "state": pr["state"],
            "created": pr["created_on"],
            "updated": pr["updated_on"],
            "jira_key": linked_jira_key(pr),
            "lines_added": added,
            "lines_removed": removed,
            "comments_total": len(comments),
            "comments_inline": len(inline),
            "commit_count": len(commits),
        })
    return sorted(result, key=lambda p: p["id"])


# ---------------------------------------------------------------------------
def main():
    pulled_at = datetime.now(timezone.utc)
    print(f"Collecting data for {PROJECT} at {pulled_at:%Y-%m-%d %H:%M:%S} UTC")

    print("  Jira: stories and bugs with status history...")
    issues = collect_jira()
    print("  Bitbucket: pull requests with diffstat, comments, commits...")
    prs = collect_bitbucket()

    snapshot = {"pulled_at": pulled_at.isoformat(), "project": PROJECT,
                "issues": issues, "pull_requests": prs}

    os.makedirs(DATA_DIR, exist_ok=True)
    stamped = os.path.join(DATA_DIR, f"snapshot_{pulled_at:%Y%m%d_%H%M%S}.json")
    for path in (stamped, os.path.join(DATA_DIR, "latest.json")):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)

    stories = [i for i in issues if i["type"] == "Story"]
    bugs = [i for i in issues if i["type"] == "Bug"]
    unlinked = [p for p in prs if not p["jira_key"]]
    print("\nSummary")
    print(f"  Stories: {len(stories)}   Bugs: {len(bugs)}   Pull requests: {len(prs)}")
    print(f"  PRs linked to Jira: {len(prs) - len(unlinked)}   Unlinked: {len(unlinked)}"
          + (f"  ({', '.join('#' + str(p['id']) for p in unlinked)})" if unlinked else ""))
    print(f"  Saved: {stamped}")


if __name__ == "__main__":
    main()
