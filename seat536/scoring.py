"""Pass 2: turn a bill's shared effects (pass 1) into one voter's verdict and impact.

Pure arithmetic, no model. Each effect counts weight x size (x a discount for voters that
discount the future), signed by its direction:
  verdict score = signed total / unsigned total   (net direction, -1 to +1)
  impact        = signed total / 10               (intensity: how much the bill matters)
"""
from __future__ import annotations

YES_THRESHOLD = 0.5
NO_THRESHOLD = -0.5
LEAN_THRESHOLD = 0.1  # |score| below this is a Toss-up
IMPACT_DIVISOR = 10
VOTES = ["Yes", "Lean Yes", "Toss-up", "Lean No", "No"]
CONFIDENCE_VALUE = {"low": 1, "medium": 2, "high": 3}
CONFIDENCE_NAME = {1: "low", 2: "medium", 3: "high"}
SIZE_POINTS = {"small": 1, "moderate": 3, "large": 10, "major": 30}
DIRECTION_SIGN = {"improves": 1, "worsens": -1, "mixed": 0}
# When most of an effect arrives (pass 1 tags each effect), in years from now, for voters that
# discount the future. A voter without a discount_rate counts every horizon the same.
HORIZON_YEARS = {"near": 1, "medium": 5, "long": 20}


def discount_factor(values: dict, horizon: str | None) -> float:
    rate = values.get("discount_rate", 0) or 0
    if not rate:
        return 1.0
    years = values.get("horizon_years", HORIZON_YEARS).get(horizon or "near", 1)
    return round(1 / (1 + rate) ** years, 4)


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


def explain(score: float, label: str = "Net direction") -> str:
    return {
        "Yes": f"{label} {score:+.2f} is at or above +{YES_THRESHOLD}.",
        "Lean Yes": f"{label} {score:+.2f} is between +{LEAN_THRESHOLD} and +{YES_THRESHOLD}: a lean toward Yes.",
        "Toss-up": f"{label} {score:+.2f} is between -{LEAN_THRESHOLD} and +{LEAN_THRESHOLD}: the effects roughly cancel out.",
        "Lean No": f"{label} {score:+.2f} is between {NO_THRESHOLD} and -{LEAN_THRESHOLD}: a lean toward No.",
        "No": f"{label} {score:+.2f} is at or below {NO_THRESHOLD}.",
    }[vote_for(score)]


def counts(effect: dict, crit: dict) -> bool:
    """Minor values and majority positions only count when the model is reasonably sure, so
    weak guesses can't tip a vote."""
    return not (crit.get("tier") in {"minor", "majority"} and effect["confidence"] == "low")


def bottom_line(rows: list[dict]) -> str:
    """A one- or two-sentence reason for this voter, built from the model's effect headlines:
    the strongest effect on the winning side, and the strongest one pulling the other way."""
    counted = [r for r in rows if r["counted"]]
    if not counted:
        return "The bill doesn't materially affect any of the values this voter weighs."
    moving = sorted((r for r in counted if r["pull"]), key=lambda r: -abs(r["pull"]))
    if not moving:
        top = max(counted, key=lambda r: r["mass"])
        return f'{top["headline"]} The evidence points both ways.'
    # Lead with the strongest effect on the side the net direction lands on, so a Yes is
    # never explained by its biggest cost; the strongest effect the other way comes second.
    net = sum(r["pull"] for r in moving)
    side = [r for r in moving if (r["pull"] > 0) == (net > 0)] if net else moving
    top = side[0]
    against = [r for r in moving if (r["pull"] > 0) != (top["pull"] > 0)]
    text = top["headline"].strip()
    if against:
        text += f' Weighing against it: {against[0]["headline"].strip()}'
    return text


def decide(analysis: dict, values: dict, considered: list[str] | None = None) -> dict:
    """One voter's verdict on one bill. `considered` lists the catalog values pass 1 looked at;
    a value the voter weights that pass 1 didn't consider is shown as not yet scored."""
    effects = {e["id"]: e for e in analysis.get("effects", [])}
    considered_set = set(considered) if considered is not None else None
    rows = []
    mass = pull = conf = 0.0
    for crit in values["criteria"]:
        w = crit["weight"]
        if w <= 0:
            continue
        e = effects.get(crit["id"])
        if e is None:
            unscored = considered_set is not None and crit["id"] not in considered_set
            rows.append({"id": crit["id"], "weight": w, "touched": False, "counted": False,
                         "unscored": unscored, "score": 0, "points": 0, "pull": 0, "mass": 0})
            continue
        sign = DIRECTION_SIGN[e["direction"]]
        points = SIZE_POINTS[e["size"]]
        counted = counts(e, crit)
        disc = discount_factor(values, e.get("horizon"))
        row = {"id": crit["id"], "weight": w, "touched": True, "counted": counted, "score": sign,
               "direction": e["direction"], "size": e["size"], "points": points,
               "confidence": e["confidence"], "headline": e.get("headline", ""),
               "horizon": e.get("horizon"), "discount": disc,
               "pull": round(w * sign * points * disc, 2), "mass": round(w * points * disc, 2)}
        rows.append(row)
        if counted:
            mass += row["mass"]
            pull += row["pull"]
            conf += row["mass"] * CONFIDENCE_VALUE[e["confidence"]]

    concern = (analysis.get("constitutional_concerns") or {}).get("concern", "none")
    rate = values.get("discount_rate", 0) or 0
    if mass == 0:
        return {"vote": "Toss-up", "score": None, "impact": 0, "confidence": "high", "discount_rate": rate,
                "reason": "The bill does not materially affect any of the values this voter weighs.",
                "constitutional_concern": concern, "bottom_line": bottom_line(rows), "rows": rows}
    score = pull / mass
    return {
        "vote": vote_for(score),
        "score": round(score, 3),
        "impact": round(pull / IMPACT_DIVISOR, 1),
        "confidence": CONFIDENCE_NAME[max(1, min(3, round(conf / mass)))],
        "discount_rate": rate,
        "reason": explain(score),
        "constitutional_concern": concern,
        "bottom_line": bottom_line(rows),
        "rows": rows,
    }
