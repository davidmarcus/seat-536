"""Settings in one place. Change them here, and say why in the PR."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
VALUES_DIR = ROOT / "values"  # one folder per AI identity; see seat536/identities.py
DEFAULT_IDENTITY = "popularist"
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

# Bills too long for one pass (NDAA, omnibus spending bills) are split into parts; a cheap
# model first sorts out the parts that can't matter to any value (seat536/giant.py).
TRIAGE_MODEL = "claude-haiku-5-5"
TRIAGE_EFFORT = "low"
GIANT_PART_CHARS = 200_000     # about 50,000-65,000 tokens per part
GIANT_BILL_CAP_USD = 15.0      # most one giant bill may cost; it stops before going over


def prices(model: str, input_tokens: int = 0) -> tuple[float, float]:
    """USD per million input and output tokens."""
    if model == TRIAGE_MODEL:
        # Haiku 5.5 costs more for prompts over 100,000 tokens.
        return (0.50, 2.50) if input_tokens > 100_000 else (0.10, 0.50)
    return PRICE_IN, PRICE_OUT

# Hard monthly cap on API spend. The pipeline stops analyzing once it's reached.
# Also set a spend limit on the API key in the Claude Console.
MONTHLY_BUDGET_USD = float(os.environ.get("SEAT536_MONTHLY_BUDGET_USD", "100"))

# Curation.
MAX_BILLS_PER_WEEK = 5
# Bills longer than this are analyzed in parts (seat536/giant.py). Rough estimate: 4
# characters per token.
MAX_BILL_TOKENS = 300_000

HOUSE_SCHEDULE_URL = "https://docs.house.gov/billsthisweek/{d}/{d}.xml"
LEGISLATORS_URL = "https://unitedstates.github.io/congress-legislators/legislators-current.json"

SITE_NAME = "Seat 536"
SITE_URL = os.environ.get("SEAT536_SITE_URL", "https://seat536.com/")
REPO_URL = "https://github.com/davidmarcus/seat-536"
# Search engine ownership checks (meta-tag method). Leave blank when verified by DNS instead.
GOOGLE_SITE_VERIFICATION = os.environ.get("SEAT536_GOOGLE_VERIFICATION", "")
BING_SITE_VERIFICATION = os.environ.get("SEAT536_BING_VERIFICATION", "")
AUTHOR_NAME = os.environ.get("SEAT536_AUTHOR", "David Marcus")
