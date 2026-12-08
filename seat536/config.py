"""Settings in one place. Change them here, and say why in the PR."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
VALUES_DIR = ROOT / "values"  # one folder per AI identity; see seat536/identities.py
DEFAULT_IDENTITY = "popularist"
PROMPT_PATH = ROOT / "prompts" / "analyze.md"
TEMPLATE_DIR = ROOT / "templates"
SITE_DIR = ROOT / "_site"

# Model: pinned, so the same inputs give comparable verdicts.
MODEL = "claude-opus-5-5"
EFFORT = "high"
MAX_OUTPUT_TOKENS = 32000
# Fallback when a request is declined by a safety classifier (server side).
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Prices in USD per million tokens, for the budget guard. Check
# https://platform.claude.com/docs/en/about-claude/pricing when changing MODEL.
PRICE_IN = 4.00
PRICE_OUT = 20.00

# Hard monthly cap on API spend. The pipeline stops analyzing once it's reached.
# Also set a spend limit on the API key in the Claude Console.
MONTHLY_BUDGET_USD = float(os.environ.get("SEAT536_MONTHLY_BUDGET_USD", "40"))

# Curation.
MAX_BILLS_PER_WEEK = 5
# Skip bills longer than this (rough estimate: 4 characters per token).
MAX_BILL_TOKENS = 300_000

HOUSE_SCHEDULE_URL = "https://docs.house.gov/billsthisweek/{d}/{d}.xml"
LEGISLATORS_URL = "https://unitedstates.github.io/congress-legislators/legislators-current.json"

SITE_NAME = "Seat 536"
SITE_URL = os.environ.get("SEAT536_SITE_URL", "https://davidmarcus.github.io/seat-536/")
REPO_URL = "https://github.com/davidmarcus/seat-536"
AUTHOR_NAME = os.environ.get("SEAT536_AUTHOR", "David Marcus")
