import json
from pathlib import Path
from types import SimpleNamespace

from seat536 import analyze, checks, config, house, scoring

FIX = Path(__file__).parent / "fixtures"
CONSTITUTION = json.loads(config.CONSTITUTION_PATH.read_text())
BILL_TEXT = house.xml_to_text((FIX / "bill_hr2385ih.xml").read_bytes())
QUOTE = "Access to the computational resources and datasets necessary for artificial intelligence research"


def make_analysis(**over):
    a = {
        "summary": "The bill creates a national research resource for artificial intelligence.",
        "key_provisions": [{"description": "Findings.", "quote": QUOTE}],
        "criteria": [
            {"id": c["id"], "affected": False, "score": 0, "confidence": "high",
             "reasoning": "Not affected.", "quotes": []}
            for c in CONSTITUTION["criteria"]
        ],
        "rights_floor": {"concern": "none", "rights_involved": [], "reasoning": "None.", "quotes": []},
        "case_for": "It widens access.", "case_against": "It costs money.", "uncertainties": [],
    }
    a.update(over)
    return a


def set_crit(a, cid, score, confidence="high"):
    for c in a["criteria"]:
        if c["id"] == cid:
            c.update(affected=True, score=score, confidence=confidence, quotes=[QUOTE])
    return a


# --- schedule and curation ---

def test_curation_skips_suspensions_and_house_resolutions():
    items = house.parse_schedule((FIX / "floor_20260914.xml").read_bytes())
    picked = house.curate(items)
    nums = [i.legis_num for i in picked]
    assert nums == ["H.J. Res. 210", "H.J. Res. 213", "H.R. 9576", "H.R. 10326",
                    "Senate amendments to H.R. 5334"]
    assert all("suspension" not in i.category for i in picked)


def test_prefers_rules_committee_print():
    items = house.parse_schedule((FIX / "floor_20260914.xml").read_bytes())
    hr9576 = next(i for i in items if i.legis_num == "H.R. 9576")
    assert house.choose_text_file(hr9576)["url"].endswith("RCP_H9576_xml.pdf")


def test_xml_text_drops_sponsors():
    assert "Obernolte" not in BILL_TEXT
    assert "National Artificial Intelligence Research Resource" in BILL_TEXT


def test_pdf_line_numbers_removed():
    raw = "1 SEC. 2. DEFINITIONS.\n2 In this Act, the term\n3 ‘‘covered entity’’ means"
    assert house._LINE_NUMBER.sub("", raw).startswith("SEC. 2.")


# --- checks ---

def test_quote_check_passes_with_different_spacing_and_case():
    a = make_analysis(key_provisions=[{"description": "x", "quote": QUOTE.upper().replace(" ", "  ")}])
    assert checks.check_quotes(a, BILL_TEXT) == []


def test_quote_check_catches_invented_quote():
    a = make_analysis(key_provisions=[{"description": "x",
                      "quote": "The Secretary shall provide unlimited free computing to every citizen"}])
    assert len(checks.check_quotes(a, BILL_TEXT)) == 1


def test_quote_check_rejects_short_quotes():
    a = make_analysis(key_provisions=[{"description": "x", "quote": "Short title"}])
    assert "shorter" in checks.check_quotes(a, BILL_TEXT)[0]


def test_people_check():
    names = checks.load_member_names(str(FIX / "legislators_sample.json"))
    assert checks.check_people(make_analysis(), names, "CREATE AI Act") == []
    bad = make_analysis(summary="Maria Cantwell wrote this bill.")
    assert checks.check_people(bad, names, "CREATE AI Act")
    assert checks.check_people(make_analysis(case_for="Rep. Smith says so."), names, "x")
    assert checks.check_people(make_analysis(case_for="Republicans like it."), names, "x")
    assert checks.check_people(make_analysis(case_for="Aid to the Democratic Republic of the Congo."),
                               names, "x") == []


def test_name_in_official_title_is_allowed():
    names = checks.load_member_names(str(FIX / "legislators_sample.json"))
    a = make_analysis(summary="The Maria Cantwell Act renames a building.")
    assert checks.check_people(a, names, "Maria Cantwell Act") == []


# --- scoring ---

def test_no_criteria_affected_abstains():
    d = scoring.decide(make_analysis(), CONSTITUTION)
    assert d["vote"] == "Abstain" and d["score"] is None


def test_weighted_vote():
    a = set_crit(set_crit(make_analysis(), "fiscal", -1), "jobs", 2)
    d = scoring.decide(a, CONSTITUTION)
    # (64*-1 + 36*2) / 100 = 0.08 -> Abstain
    assert d["vote"] == "Abstain" and abs(d["score"] - 0.08) < 1e-9
    a = set_crit(make_analysis(), "safety", 1)
    assert scoring.decide(a, CONSTITUTION)["vote"] == "Yes"
    a = set_crit(make_analysis(), "safety", -2)
    assert scoring.decide(a, CONSTITUTION)["vote"] == "No"


def test_rights_floor_overrides():
    a = set_crit(make_analysis(), "safety", 2)
    a["rights_floor"]["concern"] = "serious"
    d = scoring.decide(a, CONSTITUTION)
    assert d["vote"] == "No" and d["rights_override"]
    a["rights_floor"]["concern"] = "possible"
    assert scoring.decide(a, CONSTITUTION)["vote"] == "Abstain"


# --- analysis loop with a fake model ---

class FakeStream:
    def __init__(self, msg): self.msg = msg
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_message(self): return self.msg


class FakeClient:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    def stream(self, **kw):
        self.calls.append(kw)
        text = self.outputs.pop(0)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=500,
                                cache_creation_input_tokens=0, cache_read_input_tokens=0)
        return FakeStream(SimpleNamespace(model=config.MODEL, stop_reason="end_turn", usage=usage,
                                          content=[SimpleNamespace(type="text", text=text)]))


def test_analyze_retries_then_publishes():
    bad = make_analysis(key_provisions=[{"description": "x",
                        "quote": "This quote was invented by the model and is not in the bill"}])
    good = set_crit(make_analysis(), "jobs", 1)
    client = FakeClient([json.dumps(bad), json.dumps(good)])
    rec = analyze.analyze_bill(client, CONSTITUTION, "H.R. 2385", "CREATE AI Act", BILL_TEXT, [])
    assert rec["status"] == "published"
    assert len(rec["attempts"]) == 2 and rec["attempts"][0]["errors"]
    # Retry tells the model what went wrong.
    assert "failed the automated checks" in client.calls[1]["messages"][0]["content"][1]["text"]
    assert client.calls[0]["model"] == config.MODEL


def test_analyze_holds_after_two_failures():
    bad = json.dumps(make_analysis(summary="Republicans wrote it."))
    rec = analyze.analyze_bill(FakeClient([bad, bad]), CONSTITUTION, "H.R. 2385", "x", BILL_TEXT, [])
    assert rec["status"] == "held" and rec["analysis"] is None


def test_system_prompt_renders():
    s = analyze.render_system_prompt(CONSTITUTION)
    assert "{" not in s.split("# Rules")[0].replace("{version}", "")
    assert all(c["id"] in s for c in CONSTITUTION["criteria"])
