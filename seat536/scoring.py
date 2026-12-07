"""Turn the model's per-criterion scores into a vote. Pure code, no model involved."""
from __future__ import annotations

YES_THRESHOLD = 0.5
NO_THRESHOLD = -0.5
CONFIDENCE_VALUE = {"low": 1, "medium": 2, "high": 3}
CONFIDENCE_NAME = {1: "low", 2: "medium", 3: "high"}


def decide(analysis: dict, constitution: dict) -> dict:
    weights = {c["id"]: c["weight"] for c in constitution["criteria"]}
    rows = []
    total_w = 0.0
    weighted = 0.0
    conf_w = 0.0
    for c in analysis["criteria"]:
        w = weights[c["id"]]
        affected = bool(c["affected"])
        score = int(c["score"]) if affected else 0
        rows.append({"id": c["id"], "weight": w, "affected": affected, "score": score})
        if affected:
            total_w += w
            weighted += w * score
            conf_w += w * CONFIDENCE_VALUE.get(c["confidence"], 1)

    if total_w == 0:
        return {
            "vote": "Abstain",
            "score": None,
            "confidence": "high",
            "reason": "The bill does not materially affect any criterion in the constitution.",
            "rights_override": False,
            "rows": rows,
        }

    score = weighted / total_w
    if score >= YES_THRESHOLD:
        vote = "Yes"
        reason = f"Weighted score {score:+.2f} is at or above +{YES_THRESHOLD}."
    elif score <= NO_THRESHOLD:
        vote = "No"
        reason = f"Weighted score {score:+.2f} is at or below {NO_THRESHOLD}."
    else:
        vote = "Abstain"
        reason = f"Weighted score {score:+.2f} is between {NO_THRESHOLD} and +{YES_THRESHOLD}: a close call."

    confidence = CONFIDENCE_NAME[max(1, min(3, round(conf_w / total_w)))]

    rights = analysis.get("rights_floor", {}).get("concern", "none")
    override = False
    if rights == "serious":
        if vote != "No":
            override = True
        vote = "No"
        reason += " Overridden by the rights floor: serious constitutional rights concern."
    elif rights == "possible" and vote == "Yes":
        vote = "Abstain"
        override = True
        reason += " Lowered to Abstain by the rights floor: possible constitutional rights concern."
    if rights != "none":
        confidence = "low" if rights == "possible" else confidence

    return {
        "vote": vote,
        "score": round(score, 3),
        "confidence": confidence,
        "reason": reason,
        "rights_override": override,
        "rows": rows,
    }
