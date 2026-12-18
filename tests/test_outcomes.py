import json
import urllib.error
from pathlib import Path

from seat536 import config, outcomes

FIX = Path(__file__).parent / "fixtures"


def test_parse_roll_keeps_only_whole_house_totals():
    r = outcomes.parse_roll((FIX / "roll190.xml").read_bytes())
    assert r == {"legis": "H R 1041", "question": "On Passage", "result": "Passed",
                 "date": "2026-05-21", "desc": "Test fixture bill",
                 "yea": 230, "nay": 190, "present": 1, "not_voting": 9}
    assert "Example" not in json.dumps(r) and "Republican" not in json.dumps(r)


def test_bill_key():
    assert outcomes.bill_key("H.R. 5625") == ("HR5625", False)
    assert outcomes.bill_key("H.J. Res. 210") == ("HJRES210", False)
    assert outcomes.bill_key("Senate amendments to H.R. 5334") == ("HR5334", True)
    assert outcomes.bill_key("S. 2") == ("S2", False)


def _cache(rolls):
    return {"year": 2026, "last": max(rolls), "rolls": {str(k): v for k, v in rolls.items()}}


def _roll(legis, q, result="Passed", d="2026-05-21"):
    return {"legis": legis, "question": q, "result": result, "date": d, "desc": "",
            "yea": 1, "nay": 0, "present": 0, "not_voting": 0}


def test_find_vote_picks_passage_not_procedural_votes():
    c = _cache({187: _roll("H R 1329", "On Motion to Recommit", "Failed"),
                188: _roll("H R 1329", "On Passage", "Failed"),
                189: _roll("H R 13290", "On Passage")})
    v = outcomes.find_vote("H.R. 1329", [c])
    assert v["roll"] == 188 and v["result"] == "Failed"
    assert v["url"] == "https://clerk.house.gov/Votes/2026188"
    assert outcomes.find_vote("H.R. 999", [c]) is None


def test_find_vote_senate_amendment_needs_concur():
    c = _cache({10: _roll("H R 5334", "On Passage", d="2026-03-01"),
                90: _roll("H R 5334", "On Motion to Concur in the Senate Amendments", d="2026-09-17")})
    assert outcomes.find_vote("Senate amendments to H.R. 5334", [c])["roll"] == 90
    assert outcomes.find_vote("H.R. 5334", [c])["roll"] == 10


def test_agreement():
    assert outcomes.agreement("Yes", "Passed") == "agrees"
    assert outcomes.agreement("Lean No", "Passed") == "disagrees"
    assert outcomes.agreement("No", "Failed") == "agrees"
    assert outcomes.agreement("Toss-up", "Passed") is None


def test_update_fetches_new_rolls_until_404(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    xml = (FIX / "roll190.xml").read_bytes()
    calls = []

    def fake_fetch(url, timeout=30):
        calls.append(url)
        if len(calls) > 2:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return xml

    cache = outcomes.update(2026, fetch=fake_fetch, sleep=lambda s: None)
    assert cache["last"] == 2 and set(cache["rolls"]) == {"1", "2"}
    assert calls[0].endswith("/evs/2026/roll001.xml")
    # Next run starts after the last cached roll call.
    calls.clear()
    outcomes.update(2026, fetch=fake_fetch, sleep=lambda s: None)
    assert calls[0].endswith("roll003.xml")


def test_update_stops_on_block_and_keeps_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

    def blocked(url, timeout=30):
        raise urllib.error.HTTPError(url, 403, "denied", {}, None)

    cache = outcomes.update(2026, fetch=blocked, sleep=lambda s: None)
    assert cache["last"] == 0 and (tmp_path / "rollcalls" / "2026.json").exists()


def test_find_vote_counts_suspension_votes():
    c = {"year": 2026, "rolls": {
        "333": {"legis": "H R 185", "question": "On Motion to Suspend the Rules and Pass, as Amended",
                "result": "Passed", "date": "2026-12-01", "yea": 419, "nay": 4},
        "334": {"legis": "H R 7", "question": "On Motion to Suspend the Rules and Concur in the Senate Amendment",
                "result": "Passed", "date": "2026-12-02", "yea": 400, "nay": 4}}}
    assert outcomes.find_vote("H.R. 185", [c])["roll"] == 333
    assert outcomes.find_vote("Senate Amendment to H.R. 7", [c])["roll"] == 334
