# Engineering KPI Agents - POC

Vinay B V

Live dashboard: https://vinay-bharadwaj.github.io/engineering-kpi-agents-poc/
Code: https://github.com/vinay-bharadwaj/engineering-kpi-agents-poc

## What this is

This is a proof of concept I built for the KPI use case. A set of small Python agents reads live data from Jira and Bitbucket, calculates engineering KPIs, and writes the findings back into Jira. The dashboard shows each KPI together with the formula, the actual numbers that went into it, and the list of tickets and pull requests it was calculated from.

Everything can be re-run. Pulling fresh data from Jira and Bitbucket recalculates every KPI and updates the dashboard.

For the POC I set up my own Jira Cloud and Bitbucket Cloud sandbox with a sample e-commerce project (stories, bugs, pull requests, review comments, rework and merges). No client data is used.

## How the pieces fit together

1. `collect.py` pulls stories and bugs (with their full status history) from Jira, and pull requests (with lines changed, review comments and commits) from Bitbucket. Each PR is linked to its Jira ticket using the ticket key in the branch name. The result is saved as a snapshot in `data/`, so every number can be traced back to the raw data.
2. `kpi.py` calculates the KPIs from that snapshot. It is plain Python with no AI involved, so the same data always gives the same result. For each KPI it records the formula, the calculation, the item-by-item breakdown, and anything it had to leave out and why.
3. `report.py` turns the results into a single HTML dashboard that works offline.
4. `agent.py` looks at the results and updates Jira. It adds a comment and a label on tickets that need attention, and posts a summary on a "KPI Report" ticket. It skips tickets it has already flagged, so running it again doesn't spam anyone. Running it without `--apply` shows what it would do without changing anything.
5. `run.bat` runs all four in order and opens the dashboard.

`seed.py` is only for setting up the sandbox data. I ran it in three phases over three days, because Jira doesn't allow back-dating status changes and cycle time needs real elapsed time.

## What the agents look at in each stage

| Stage | Role | What is tracked | Where from |
|---|---|---|---|
| Planning | BA | Stories created and estimated | Jira |
| Development | Developer | Work started, PR raised, PR size, rework after review | Jira, Bitbucket |
| Code review | Developer, Architect | Review comments, PRs merged without review | Bitbucket |
| Testing | QA | Stories moved to QA, bugs logged and where they were found | Jira |
| Release | Developer, DevOps | Stories done, PRs merged, bugs found in UAT or production | Jira, Bitbucket |

## KPIs built in the POC

| Category | KPI | How it's calculated | Data |
|---|---|---|---|
| Quality | Defect leakage | Bugs found in UAT or production, divided by all bugs with a "found in" label, x 100 | Jira |
| Execution | Average cycle time | Time from a story first going to In Progress until it reaches Done | Jira |
| Best Practices | Review density | Inline review comments per 100 lines changed | Bitbucket |
| Utilization | Code churn per story point | Lines added and removed in the story's PRs, divided by its story points. Stories above twice the team average get flagged. | Bitbucket and Jira |
| Best Practices | Rubber-stamp rate | Share of larger merged PRs that got no review comments at all | Bitbucket |
| Execution | First-pass PR approval | Share of merged PRs that needed no rework after review | Bitbucket |

The first four cover the four categories in the brief. I added the last two because of how AI coding tools change the work. Writing code is now quick and cheap, so the risk has moved to checking it. A large PR merged with no comments, or a PR that keeps coming back for fixes, tells you more about an AI-assisted team than lines of code or speed do.

The KPIs are reported for the team, not per person. The thresholds for green, amber and red are all in one place at the top of `kpi.py`.

## The full framework

The POC only builds the KPIs I could measure from data that already exists in Jira and Bitbucket. This is the full set I'd work towards, one per role and category:

| Role | Quality | Execution | Best Practices | Utilization |
|---|---|---|---|---|
| BA | Stories reopened because of unclear requirements | Time to get a story ready for development | Stories with acceptance criteria | Ready backlog vs. next sprint's capacity |
| Developer | Bugs caught by the developer before handover | Cycle time; first-pass PR approval (both built) | PRs that include tests | Code churn per point (built); story points that pass QA first time |
| QA | Defect leakage (built) | Time stories spend in QA | Bug reports with severity, steps and found-in stage | Stories waiting in QA per tester |
| Architect | Bugs caused by design issues | Time to first review on a PR | Review density; rubber-stamp rate (both built) | PRs reviewed per architect per week |

Most of the remaining ones need a small process change first, for example making acceptance criteria a required field, or adding a "reason for reopening" label.

## Setting it up

You need:
- A Jira Cloud project with Story (with the Story point estimate field) and Bug, and a board with the statuses To Do, In Progress, In Review, QA, Done.
- Bugs labelled with where they were found: found-dev, found-qa, found-uat or found-prod.
- A Bitbucket Cloud repository, with the Jira key in each branch name (for example feature/POC-12-checkout).
- A Jira API token, and a Bitbucket API token with read and write access to repositories and pull requests.
- Python 3.10 or later.

On Windows:

```
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python seed.py check
run.bat
```

Fill in `.env` with your Jira and Bitbucket details before running the check. To use it on another project, only the values in `.env` change.

## Trying it out

The easiest way to see it working:

1. Open the dashboard and note the defect leakage figure.
2. Create a new bug in Jira with the label found-prod.
3. Run `run.bat`.
4. Defect leakage goes up (in my sandbox it went from 37.5% to 44.4%), the new bug shows up in the breakdown, and the agent adds a fresh summary on the KPI Report ticket.

## Rolling it out to a real team

I'd start with one team for two to four weeks and go through the numbers with them, so they help shape it rather than feel measured by it. From their feedback I'd adjust the thresholds and drop any KPI that doesn't lead to a decision. Before scaling to more projects, the inputs need to be reliable: the "found in" field made mandatory and the Jira key in every branch name. After that it can run on a schedule and track trends over time.

Every speed KPI is paired with a quality one, so improving one at the expense of the other shows up straight away.

## Decisions and known limitations

- The agents are rule-based rather than using an LLM. I wanted every number and every action to be explainable and repeatable. A language model could be added later to write the weekly summary in plain English, without touching the calculations.
- In the sandbox, "found in" is a label. In a real project I'd make it a required dropdown on the bug form.
- Items that can't be classified are left out and listed on the dashboard, rather than quietly counted one way or the other.
- While testing I found that Bitbucket includes the merge commit in a merged PR's commit list, which made every merged PR look like it had rework. The collector now ignores merge commits.
- The sandbox cycle times are bunched together (about 25 and 44 hours) because I moved stories in batches. A real team would show more spread.
- The "large PR" cut-off for the rubber-stamp rate is 50 lines because the sandbox PRs are small. Around 200 lines would suit a real team.

## Next steps(Optional)

- Add the BA KPIs (acceptance criteria coverage and first-time UAT pass rate).
- Add an "AI-assisted" checkbox to the PR template and compare these KPIs between AI-assisted PRs and the rest.
- Run the pipeline on a schedule and show trends over weeks.
