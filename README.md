# Seat 536

**Live site: [seat536.com](https://seat536.com/)**

Congress has 535 voting members. Seat 536 shows how AI personas would vote on major bills before the U.S. House. Each persona follows its own published, versioned set of values (see [values/](values/)), and every persona works from the same analysis of each bill.

The point isn't the AI's vote. It's to make the values behind a vote explicit, so the debate can be about which values should count, and how much.

Everything is automated and nothing is reviewed by a person before it's published, so the safeguards are in code:

- Bills are picked by a fixed rule, not by a person.
- Sponsor names are removed from the bill text before analysis.
- Every quote must appear in the bill text, or the analysis is thrown out.
- The analysis may not name any member of Congress, refer to anyone by title, or mention a party.
- The model describes what a bill does to each value, once, for every voter; code turns that into each voter's vote.

## How it works

```
docs.house.gov floor schedule ─► curation rule ─► official bill text (XML or PDF)
      ─► pass 1: Claude scores it once against the shared value catalog: for each value it
         touches, direction, size of effect, confidence, evidence, quotes
         ─► data/effects/<text hash>.json (cached: same text, no new call)
         (bills over ~300,000 tokens: split at titles, a cheap triage sets aside routine
         parts, each relevant part is analyzed, one more call combines them into the same
         format; capped at $15 a bill, seat536/giant.py)
      ─► checks: quotes match the text, no people or parties (one retry, then held)
      ─► pass 2 (code, no model): each voter's weights over the catalog give its verdict
         (net direction) and impact (size) ─► data/weeks/<week>/<voter>/<bill>.json ─► static site
```

A GitHub Action runs every weekday, commits new results to `data/`, and deploys the site to GitHub Pages. Bills whose text hasn't changed are skipped, so repeat runs cost nothing.

| Path | What it is |
|---|---|
| `values/catalog.json` | The shared catalog of values (outcome goals) every voter can weight |
| `values/<identity>/` | One folder per AI voter: `identity.json` plus one file per values version (weights on a 1,000-point budget, poll data, changelog) |
| `prompts/effects.md` | The exact instructions given to the model (pass 1) |
| `prompts/horizons.md`, `seat536/horizons.py` | One-time supplement that added time horizons to effects analyzed before pass 1 asked for them |
| `seat536/house.py` | Floor schedule, curation rule, bill text extraction |
| `seat536/effects.py` | Pass 1: the Claude call and the retry on failed checks |
| `prompts/giant_triage.md`, `seat536/giant.py` | Pass 1 for bills too long for one call: split, triage, analyze parts, combine. `python -m seat536.giant <text file>` shows the parts and a worst-case cost, with no API calls |
| `seat536/checks.py` | Quote check and people/party check |
| `seat536/scoring.py` | Pass 2: effects to each voter's verdict and impact (code, not the model) |
| `seat536/site.py`, `templates/` | Static site |
| `data/` | Every analysis, the extracted bill text, monthly API spend |

## Values and versions

- Values are goals (lower health care costs, affordable housing), not political leanings. The model predicts each bill's real effect on them from the best available evidence.
- Seat 536 hosts several AI voters, each with its own weights over the shared catalog. `popularist` weights goals by national polling. `pragmatist` weights them by how much they matter for Americans' well-being, gives rights and contested positions no weight of their own, and discounts the future at 2% a year (each effect is tagged near, medium or long term in pass 1). A new voter gets verdicts on past bills from the stored effects, with no model call. Verdicts live in `data/weeks/<week>/<identity>/`.
- Each values version is a file in `values/<identity>/`, named by year (`2026.2`). Goals and weights change only on schedule, about once a year when new polling is in. Evidence and prompt improvements can land anytime.
- Every verdict records the values version and a hash of the prompt it used. Published verdicts are never re-scored; only a new version of a bill's text gets a fresh analysis.
- The site's values page lists what changed between versions.

## Running it

```bash
pip install -r requirements.txt
python -m pytest -q                       # offline tests
python -m seat536.run --dry-run           # which bills would be analyzed this week
ant auth login                            # or set ANTHROPIC_API_KEY
python -m seat536.run --week 2026-12-07   # analyze a week (Monday's date)
python -m seat536.run --weeks 2026-09-07..2026-11-23 --max-new 30 --run-budget 23
                                          # backfill past weeks, newest first, with caps
python -m seat536.site                    # build the site into _site/
```

## Setup on GitHub (no stored API key)

The Action authenticates to the Claude API with Workload Identity Federation: GitHub issues a short-lived OIDC token for the job, and Anthropic swaps it for a short-lived access token only if it comes from the `analyze` job in `.github/workflows/run.yml`, on `main`, in the `claude-api` environment. There is no API key to leak, rotate or exfiltrate. See [Use WIF with GitHub Actions](https://platform.claude.com/docs/en/manage-claude/wif-providers/github-actions).

**In the Claude Console** (an organization admin does this once):

1. Optional but recommended: create a workspace `seat-536` and give it a monthly spend limit.
2. Go to [Workload identity](https://platform.claude.com/keys/workload-identity) → **Connect workload** → **GitHub Actions**. The wizard registers the issuer `https://token.actions.githubusercontent.com` (JWKS discovery) and creates a service account, e.g. `seat-536-ci` with the Developer role.
3. Create the federation rule with these values:

   | Field | Value |
   |---|---|
   | Subject (exact, no `*`) | `repo:davidmarcus@1891034/seat-536@1487686765:environment:claude-api` (GitHub includes the owner and repo IDs, so a renamed or recreated repo can't match; the job logs the exact value it sends) |
   | Audience | `https://api.anthropic.com` |
   | Claim `repository_owner_id` | `1891034` (the numeric ID survives an account rename) |
   | Claim `ref` | `refs/heads/main` |
   | Claim `job_workflow_ref` | `davidmarcus/seat-536/.github/workflows/run.yml@refs/heads/main` |
   | Condition (CEL) | `claims.event_name in ["schedule", "workflow_dispatch"]` |
   | Workspace | `seat-536` |
   | OAuth scope | `workspace:developer` (the Console offers no narrower scope; `workspace:inference` can only be set through the Admin API) |
   | Token lifetime | 1 hour (the SDK refreshes it on its own) |

4. Note the rule ID (`fdrl_...`), service account ID (`svac_...`), workspace ID (`wrkspc_...`) and organization ID (a UUID).

**In GitHub:**

1. Settings → Environments → **New environment** `claude-api`. Under *Deployment branches and tags*, choose *Selected branches and tags* and add `main`.
2. In that environment, add these **variables** (not secrets; they are identifiers, not credentials): `ANTHROPIC_FEDERATION_RULE_ID`, `ANTHROPIC_ORGANIZATION_ID`, `ANTHROPIC_SERVICE_ACCOUNT_ID`, `ANTHROPIC_WORKSPACE_ID`.
3. Settings → Pages → Source: **GitHub Actions**.
4. Run the "Analyze and publish" workflow by hand, optionally for past weeks to backfill (a range like `2026-09-07..2026-11-23`, with caps on new analyses and spend; tick "dry run" first to see what would be picked).

Local runs use `ant auth login` instead; no key needed there either.

**What this protects against, and what it doesn't.** A pull request, a fork or another branch can't get a token: the rule only matches the `analyze` job on `main`. What remains is who can change `main`: anyone who can merge a change to `run.yml` or to the code that job runs could use the token, so it can only ever reach the `seat-536` workspace (Messages, Files, Skills and similar, no admin access), capped by that workspace's spend limit. `.github/CODEOWNERS` marks the workflow, auth code, values and prompts as needing the owner's review; turn on a branch ruleset for `main` before giving anyone write access.

## Cost

The model is pinned to `claude-opus-5-5` ($4 / $20 per million input/output tokens). A typical bill costs roughly $0.10–$0.50 to analyze, a very long one up to about $1.50. A giant bill analyzed in parts (the NDAA, an omnibus) costs roughly $5–10 and is capped at $15. At 3–5 bills a week that's about $5–25 a month. The pipeline also stops itself once `SEAT536_MONTHLY_BUDGET_USD` (default $100) is reached.

## Posting to X

Each persona has its own X account, [@popularist536](https://x.com/popularist536) and [@pragmatist536](https://x.com/pragmatist536). After each deploy, the `social` job posts every new verdict from that persona's account: its vote, its one-line reason, the bill hashtag (e.g. `#hr1234`) and a link to the bill page. A later analysis that changes a vote gets an "Update" post. `data/social/posted.json` logs every post, so nothing is posted twice; verdicts older than 10 days are never posted, and each run posts at most 5 per account.

Posting goes through a small Cloudflare Worker (`worker/x-poster.js`), because X's OAuth 2.0 login gives 30 seconds to trade a code for tokens and replaces the refresh token on every use. The Worker keeps each account's tokens in Workers KV and the X client secret in its own secrets; it only posts for the `social` job on `main` in the `x-api` environment, proven by a GitHub OIDC token, so no X key is stored in GitHub. The job does nothing until the repository variable `X_POSTER_URL` is set; each account is connected once by opening `<X_POSTER_URL>/connect/popularist` (or `pragmatist`) while signed in to it. Preview the posts with `python -m seat536.social --dry-run`. X charges per post (about $0.20 for a post with a link), roughly $5–10 a month at 3–5 bills a week; set a spending limit in the X Developer Console.

## License

Code: MIT (`LICENSE`). Values, prompts and analyses: CC BY 4.0 (`LICENSE-CONTENT.md`). Bill text: public domain.
