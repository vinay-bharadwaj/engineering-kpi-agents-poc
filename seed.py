"""
seed.py - Creates realistic sample data in Jira and Bitbucket for the KPI POC.

Run in phases so that real time passes between status changes
(Jira does not allow back-dating, so cycle time needs real elapsed time):

    python seed.py check      # verify connections and settings (run first)
    python seed.py phase1     # Monday night:   create stories, bugs, PRs, start work
    python seed.py phase2     # Tuesday night:  review / QA / finish first batch, merge PRs
    python seed.py phase3     # Wednesday:      finish second batch
    python seed.py demo-bug   # LIVE DEMO:      log a new production bug (leakage % changes)

All IDs created are saved in seed_state.json, so each phase knows what earlier phases made.
"""

import json
import os
import re
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv()

JIRA_URL = os.getenv("JIRA_BASE_URL", "").rstrip("/")
JIRA_EMAIL = os.getenv("JIRA_EMAIL", "")
JIRA_TOKEN = os.getenv("JIRA_API_TOKEN", "")
PROJECT = os.getenv("JIRA_PROJECT_KEY", "")

BB_WORKSPACE = os.getenv("BB_WORKSPACE", "")
BB_REPO = os.getenv("BB_REPO", "")
BB_EMAIL = os.getenv("BB_EMAIL", JIRA_EMAIL)
BB_TOKEN = os.getenv("BB_API_TOKEN", "")
BB_API = f"https://api.bitbucket.org/2.0/repositories/{BB_WORKSPACE}/{BB_REPO}"

STATE_FILE = "seed_state.json"

# ---------------------------------------------------------------------------
# Sample backlog: (summary, story points or None, lines of code in its PR or None,
#                  review comments to add on the PR)
# None points / None PR are deliberate edge cases the calculator must handle.
# ---------------------------------------------------------------------------
STORIES = [
    ("User login with email and password", 3, 40, 2),
    ("Password reset via email link", 5, 80, 5),
    ("Product listing page with filters", 8, 120, 1),
    ("Add item to cart", 3, 25, 0),
    ("Checkout and payment integration", 13, 300, 3),   # large PR edge case
    ("Order history page", 5, 60, 4),
    ("Email notification on order shipped", 3, 90, 6),
    ("Admin dashboard - daily sales summary", 8, 35, 1),
    ("Search with auto-suggest", 5, 150, 2),
    ("Customer profile edit", 2, 70, 0),
    ("Wishlist feature", None, None, 0),                  # no story points edge case
    ("Discount coupon support", 5, None, 0),              # stays in progress, no PR
    ("Product reviews and ratings", 8, None, 0),          # not started
    ("Multi-language support (EN/HI)", 13, None, 0),      # not started
]

# (summary, label for where it was found). One bug has no label on purpose.
BUGS = [
    ("Login button unresponsive on Safari", "found-dev"),
    ("Cart total not updating after removing item", "found-dev"),
    ("Filter resets when navigating back", "found-qa"),
    ("Reset link expires too early", "found-qa"),
    ("Order history shows duplicate rows", "found-qa"),
    ("Coupon applied twice at checkout", "found-uat"),
    ("Shipping email has wrong order number", "found-uat"),
    ("Payment fails for amounts above 50,000", "found-prod"),
    ("Typo on admin dashboard header", None),             # missing label edge case
]

REVIEW_COMMENTS = [
    "Please add a unit test for the empty input case.",
    "Can we move this constant to config?",
    "Nit: naming - consider a more descriptive variable name.",
    "This query could be slow on large data; add an index?",
    "Missing error handling if the API call fails.",
    "Please remove the debug print before merge.",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def fail(msg, resp=None):
    print(f"\n[ERROR] {msg}")
    if resp is not None:
        print(f"  HTTP {resp.status_code}: {resp.text[:500]}")
    sys.exit(1)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"stories": [], "bugs": [], "prs": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def jira(method, path, **kwargs):
    url = f"{JIRA_URL}/rest/api/3{path}"
    resp = requests.request(method, url, auth=(JIRA_EMAIL, JIRA_TOKEN),
                            headers={"Accept": "application/json"}, timeout=30, **kwargs)
    return resp


def bb(method, path, **kwargs):
    url = f"{BB_API}{path}"
    resp = requests.request(method, url, auth=(BB_EMAIL, BB_TOKEN), timeout=30, **kwargs)
    return resp


def story_points_field():
    resp = jira("GET", "/field")
    if not resp.ok:
        fail("Could not read Jira fields", resp)
    for f in resp.json():
        if f["name"].lower() in ("story point estimate", "story points"):
            return f["id"]
    return None


def adf(text):
    """Jira Cloud API v3 needs descriptions in Atlassian Document Format."""
    return {"type": "doc", "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


def create_issue(summary, issue_type, points_field=None, points=None, label=None):
    fields = {
        "project": {"key": PROJECT},
        "summary": summary,
        "issuetype": {"name": issue_type},
        "description": adf(f"POC sample {issue_type.lower()}: {summary}"),
    }
    if label:
        fields["labels"] = [label]
    resp = jira("POST", "/issue", json={"fields": fields})
    if not resp.ok:
        fail(f"Could not create {issue_type} '{summary}'", resp)
    key = resp.json()["key"]

    if points is not None and points_field:
        r = jira("PUT", f"/issue/{key}", json={"fields": {points_field: points}})
        if not r.ok:
            print(f"  [warn] could not set story points on {key}: {r.text[:200]}")
    return key


def move_to(key, status_name):
    resp = jira("GET", f"/issue/{key}/transitions")
    if not resp.ok:
        fail(f"Could not read transitions for {key}", resp)
    for t in resp.json()["transitions"]:
        if t["to"]["name"].lower() == status_name.lower():
            r = jira("POST", f"/issue/{key}/transitions", json={"transition": {"id": t["id"]}})
            if not r.ok:
                fail(f"Could not move {key} to {status_name}", r)
            print(f"  {key} -> {status_name}")
            return
    names = [t["to"]["name"] for t in resp.json()["transitions"]]
    fail(f"No transition from {key} to '{status_name}'. Available: {names}")


def main_branch():
    resp = bb("GET", "")
    if not resp.ok:
        fail("Could not read Bitbucket repo", resp)
    return resp.json()["mainbranch"]["name"]


def branch_hash(name):
    resp = bb("GET", f"/refs/branches/{name}")
    if not resp.ok:
        fail(f"Could not read branch {name}", resp)
    return resp.json()["target"]["hash"]


def code_lines(n, seed):
    """Generate n lines of plausible-looking Python."""
    lines = [f"# Module for feature {seed}"]
    i = 0
    while len(lines) < n:
        lines.append(f"def step_{seed}_{i}(value):")
        lines.append(f"    return value * {i + 1}")
        i += 1
    return "\n".join(lines[:n]) + "\n"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30]


def commit_file(branch, path, content, message):
    resp = bb("POST", "/src", data={"branch": branch, "message": message, path: content})
    if not resp.ok:
        fail(f"Could not commit to {branch}", resp)


def create_pr(key, summary, loc, n_comments, main):
    branch = f"feature/{key}-{slug(summary)}" if key else f"hotfix/{slug(summary)}"
    file_path = f"src/{slug(summary).replace('-', '_')}.py"

    r = bb("POST", "/refs/branches",
           json={"name": branch, "target": {"hash": branch_hash(main)}})
    if not r.ok:
        fail(f"Could not create branch {branch}", r)

    commit_file(branch, file_path, code_lines(loc, slug(summary)[:10].replace("-", "_")),
                f"{key or 'NO-KEY'}: {summary}")

    title = f"{key}: {summary}" if key else summary
    r = bb("POST", "/pullrequests", json={
        "title": title,
        "description": f"Implements {key}." if key else "Small fix, no ticket.",
        "source": {"branch": {"name": branch}},
        "destination": {"branch": {"name": main}},
    })
    if not r.ok:
        fail(f"Could not create PR for {branch}", r)
    pr_id = r.json()["id"]

    for i in range(n_comments):
        add_comment(pr_id, file_path, REVIEW_COMMENTS[i % len(REVIEW_COMMENTS)], line=2 + i)

    print(f"  PR #{pr_id} {branch} ({loc} lines, {n_comments} comments)")
    return {"id": pr_id, "branch": branch, "file": file_path}


def add_comment(pr_id, file_path, text, line=2):
    r = bb("POST", f"/pullrequests/{pr_id}/comments",
           json={"content": {"raw": text}, "inline": {"path": file_path, "to": line}})
    if not r.ok:
        print(f"  [warn] could not add comment on PR #{pr_id}: {r.text[:200]}")


def rework_commit(pr, new_loc, seed):
    """A second commit after review: replaces the file (adds and removes lines)."""
    commit_file(pr["branch"], pr["file"], code_lines(new_loc, seed + "_v2"),
                "Address review comments")
    print(f"  rework commit on {pr['branch']}")


def merge_pr(pr_id):
    r = bb("POST", f"/pullrequests/{pr_id}/merge", json={"merge_strategy": "merge_commit"})
    if not r.ok:
        print(f"  [warn] could not merge PR #{pr_id}: {r.text[:200]}")
    else:
        print(f"  merged PR #{pr_id}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def check():
    missing = [n for n, v in [("JIRA_BASE_URL", JIRA_URL), ("JIRA_EMAIL", JIRA_EMAIL),
                              ("JIRA_API_TOKEN", JIRA_TOKEN), ("JIRA_PROJECT_KEY", PROJECT),
                              ("BB_WORKSPACE", BB_WORKSPACE), ("BB_REPO", BB_REPO),
                              ("BB_API_TOKEN", BB_TOKEN)] if not v]
    if missing:
        fail(f"Missing values in .env: {', '.join(missing)}")

    print("Jira")
    r = jira("GET", "/myself")
    if not r.ok:
        fail("Jira login failed - check JIRA_EMAIL and JIRA_API_TOKEN", r)
    print(f"  logged in as {r.json().get('displayName')}")

    r = jira("GET", f"/project/{PROJECT}")
    if not r.ok:
        fail(f"Project {PROJECT} not found", r)
    types = [t["name"] for t in r.json().get("issueTypes", [])]
    print(f"  work types: {types}")
    for needed in ("Story", "Bug"):
        if needed not in types:
            print(f"  [warn] '{needed}' work type missing - add it in Space settings")

    sp = story_points_field()
    print(f"  story points field: {sp or 'NOT FOUND'}")

    r = jira("GET", f"/project/{PROJECT}/statuses")
    statuses = sorted({s["name"] for t in r.json() for s in t["statuses"]}) if r.ok else []
    print(f"  statuses: {statuses}")
    for needed in ("In Progress", "In Review", "QA", "Done"):
        if needed.lower() not in [s.lower() for s in statuses]:
            print(f"  [warn] status '{needed}' missing - add it as a board column")

    print("Bitbucket")
    main = main_branch()
    print(f"  repo {BB_WORKSPACE}/{BB_REPO}, main branch '{main}' at {branch_hash(main)[:8]}")
    print("\nAll checks done. Fix any [warn] lines before running phase1.")


def phase1():
    state = load_state()
    if state["stories"]:
        fail("phase1 already ran (seed_state.json exists). Delete it only if you also cleaned Jira/Bitbucket.")
    sp = story_points_field()
    main = main_branch()

    print("Creating stories")
    for idx, (summary, points, _, _) in enumerate(STORIES):
        key = create_issue(summary, "Story", sp, points)
        state["stories"].append({"idx": idx, "key": key})
        print(f"  {key} {summary} ({points} pts)")
    save_state(state)

    print("Creating bugs")
    for summary, label in BUGS:
        key = create_issue(summary, "Bug", label=label)
        state["bugs"].append({"key": key, "label": label})
        print(f"  {key} {summary} [{label}]")
    save_state(state)

    print("Starting work (stories 1-12 -> In Progress)")
    for s in state["stories"][:12]:
        move_to(s["key"], "In Progress")

    print("Raising pull requests")
    for s in state["stories"]:
        summary, _, loc, n_comments = STORIES[s["idx"]]
        if loc:
            state["prs"][s["key"]] = create_pr(s["key"], summary, loc, n_comments, main)
            save_state(state)
            time.sleep(0.5)
    # One PR with no Jira key in branch or title - the calculator must report it as unlinked.
    state["prs"]["UNLINKED"] = create_pr(None, "Update README badges", 10, 0, main)
    save_state(state)
    print("\nphase1 done. Run phase2 tomorrow evening.")


def phase2():
    state = load_state()
    s = state["stories"]
    print("Stories 1-6: In Review -> QA -> Done; rework on two PRs; merge")
    for st in s[:6]:
        move_to(st["key"], "In Review")
    for i in (1, 4):  # rework after review = extra review iteration
        pr = state["prs"][s[i]["key"]]
        rework_commit(pr, STORIES[i][2] - 15, slug(STORIES[i][0])[:10].replace("-", "_"))
        add_comment(pr["id"], pr["file"], "Thanks, looks good now.", line=2)
    for st in s[:6]:
        move_to(st["key"], "QA")
        move_to(st["key"], "Done")
        merge_pr(state["prs"][st["key"]]["id"])
    print("Stories 7-9 -> In Review")
    for st in s[6:9]:
        move_to(st["key"], "In Review")
    print("\nphase2 done. Run phase3 on Wednesday.")


def phase3():
    state = load_state()
    s = state["stories"]
    print("Stories 7-10: QA -> Done; merge")
    move_to(s[9]["key"], "In Review")
    for st in s[6:10]:
        move_to(st["key"], "QA")
        move_to(st["key"], "Done")
        merge_pr(state["prs"][st["key"]]["id"])
    print("\nphase3 done. Story 12 stays In Progress (work in progress); 13-14 not started.")


def demo_bug():
    state = load_state()
    key = create_issue("Order confirmation page crashes on mobile", "Bug", label="found-prod")
    state["bugs"].append({"key": key, "label": "found-prod"})
    save_state(state)
    print(f"Created {key} [found-prod]. Re-run the KPI report to see defect leakage change.")


if __name__ == "__main__":
    commands = {"check": check, "phase1": phase1, "phase2": phase2,
                "phase3": phase3, "demo-bug": demo_bug}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(__doc__)
        sys.exit(1)
    commands[sys.argv[1]]()
