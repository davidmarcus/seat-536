"""Turn the model's per-value scores into a vote. Pure code, no model involved."""
from __future__ import annotations

YES_THRESHOLD = 0.5
NO_THRESHOLD = -0.5
LEAN_THRESHOLD = 0.1  # |score| below this is a Toss-up
VOTES = ["Yes", "Lean Yes", "Toss-up", "Lean No", "No"]
CONFIDENCE_VALUE = {"low": 1, "medium": 2, "high": 3}
CONFIDENCE_NAME = {1: "low", 2: "medium", 3: "high"}


def vote_for(score: float) -> str:
    if score >= YES_THRESHOLD:
        return "Yes"
    if score >= LEAN_THRESHOLD:
        return "Lean Yes"
    if score <= NO_THRESHOLD:
        return "No"
    if score <= -LEAN_THRESHOLD:
        return "Lean No"
    return "Toss-up"


def explain(score: float) -> str:
    return {
        "Yes": f"Weighted score {score:+.2f} is at or above +{YES_THRESHOLD}.",
        "Lean Yes": f"Weighted score {score:+.2f} is between +{LEAN_THRESHOLD} and +{YES_THRESHOLD}: a lean toward Yes.",
        "Toss-up": f"Weighted score {score:+.2f} is between -{LEAN_THRESHOLD} and +{LEAN_THRESHOLD}: the effects roughly cancel out.",
        "Lean No": f"Weighted score {score:+.2f} is between {NO_THRESHOLD} and -{LEAN_THRESHOLD}: a lean toward No.",
        "No": f"Weighted score {score:+.2f} is at or below {NO_THRESHOLD}.",
    }[vote_for(score)]


def counts(c: dict, crit: dict) -> bool:
    """Minor values and majority positions only count when the model is reasonably sure, so weak guesses can't tip a vote."""
    if not c["affected"]:
        return False
    return not (crit.get("tier") in {"minor", "majority"} and c["confidence"] == "low")


def decide(analysis: dict, values: dict) -> dict:
    by_id = {c["id"]: c for c in values["criteria"]}
    rows = []
    total_w = 0.0
    weighted = 0.0
    conf_w = 0.0
    for c in analysis["criteria"]:
        crit = by_id[c["id"]]
        w = crit["weight"]
        affected = bool(c["affected"])
        counted = counts(c, crit)
        score = int(c["score"]) if affected else 0
        rows.append({"id": c["id"], "weight": w, "affected": affected, "counted": counted, "score": score})
        if counted:
            total_w += w
            weighted += w * score
            conf_w += w * CONFIDENCE_VALUE.get(c["confidence"], 1)

    if total_w == 0:
        return {
            "vote": "Toss-up",
            "score": None,
            "confidence": "high",
            "reason": "The bill does not materially affect any of the outcomes in the values.",
            "rights_override": False,
            "rows": rows,
        }

    score = weighted / total_w
    vote = vote_for(score)
    reason = explain(score)
    confidence = CONFIDENCE_NAME[max(1, min(3, round(conf_w / total_w)))]

    rights = (analysis.get("constitutional_concerns") or analysis.get("rights_floor") or {}).get("concern", "none")
    override = False
    if "rights_floor" not in values:
        pass  # from values 2026.4 on, a concern is a flag only; it never changes the vote
    elif rights == "serious":
        if vote != "No":
            override = True
        vote = "No"
        reason += " Overridden by the rights floor: serious constitutional rights concern."
    elif rights == "possible" and vote in {"Yes", "Lean Yes"}:
        vote = "Toss-up"
        override = True
        reason += " Lowered to Toss-up by the rights floor: possible constitutional rights concern."
    if rights != "none" and "rights_floor" in values:
        confidence = "low" if rights == "possible" else confidence

    return {
        "vote": vote,
        "score": round(score, 3),
        "confidence": confidence,
        "reason": reason,
        "rights_override": override,
        "constitutional_concern": rights,
        "rows": rows,
    }
