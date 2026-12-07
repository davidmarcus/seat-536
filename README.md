# Seat 536

Congress has 535 voting members. Seat 536 is an AI that shows how it would vote on major bills before the U.S. House, following a published, versioned set of values (its [constitution](constitution/v1.json)) based on what Americans tell pollsters matters most, with constitutional rights as a floor.

The point isn't the AI's vote. It's to make the values behind a vote explicit, so the debate can be about which values should count, and how much.

Everything is automated and nothing is reviewed by a person before it's published, so the safeguards are in code:

- Bills are picked by a fixed rule, not by a person.
- Sponsor names are removed from the bill text before analysis.
- Every quote must appear in the bill text, or the analysis is thrown out.
- The analysis may not name any member of Congress, refer to anyone by title, or mention a party.
- The model scores each criterion; code combines the scores into a vote.

## How it works

```
docs.house.gov floor schedule ─► curation rule ─► official bill text (XML or PDF)
      ─► Claude scores it against the constitution (structured JSON, with quotes)
      ─► checks: quotes match the text, no people or parties (one retry, then held)
      ─► code computes the vote ─► data/weeks/<week>/<bill>.json ─► static site
```

A GitHub Action runs every weekday, commits new results to `data/`, and deploys the site to GitHub Pages. Bills whose text hasn't changed are skipped, so repeat runs cost nothing.

| Path | What it is |
|---|---|
| `constitution/v1.json` | Criteria, weights, the poll data behind them, rights floor, changelog |
| `prompts/analyze.md` | The exact instructions given to the model |
| `seat536/house.py` | Floor schedule, curation rule, bill text extraction |
| `seat536/analyze.py` | The Claude call and the retry on failed checks |
| `seat536/checks.py` | Quote check and people/party check |
| `seat536/scoring.py` | Scores to vote, including the rights floor |
| `seat536/site.py`, `templates/` | Static site |
| `data/` | Every analysis, the extracted bill text, monthly API spend |

## Running it

```bash
pip install -r requirements.txt
python -m pytest -q                       # offline tests
python -m seat536.run --dry-run           # which bills would be analyzed this week
export ANTHROPIC_API_KEY=...              # or: ant auth login
python -m seat536.run --week 2026-12-07   # analyze a week (Monday's date)
python -m seat536.site                    # build the site into _site/
```

## Setup on GitHub

1. Add an `ANTHROPIC_API_KEY` repository secret (Settings → Secrets and variables → Actions). Set a monthly spend limit on that key in the Claude Console too.
2. Turn on Pages with "GitHub Actions" as the source (Settings → Pages).
3. Run the "Analyze and publish" workflow once by hand, optionally for a past week to backfill.

## Cost

The model is pinned to `claude-opus-5-5` ($4 / $20 per million input/output tokens). A typical bill costs roughly $0.10–$0.50 to analyze, a very long one up to about $1.50. At 3–5 bills a week that's about $5–25 a month. The pipeline also stops itself once `SEAT536_MONTHLY_BUDGET_USD` (default $40) is reached.

## License

Code: MIT (`LICENSE`). Constitution, prompts and analyses: CC BY 4.0 (`LICENSE-CONTENT.md`). Bill text: public domain.
