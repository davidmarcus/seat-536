import json
from pathlib import Path
from types import SimpleNamespace

from seat536 import analyze, checks, config, house, scoring

FIX = Path(__file__).parent / "fixtures"
from seat536 import identities
VALUES = identities.current_values()
BILL_TEXT = house.xml_to_text((FIX / "bill_hr2385ih.xml").read_bytes())
QUOTE = "Access to the computational resources and datasets necessary for artificial intelligence research"


def make_analysis(**over):
    a = {
        "summary": "The bill creates a national research resource for artificial intelligence.",
        "key_provisions": [{"description": "Findings.", "quote": QUOTE}],
        "criteria": [
            {"id": c["id"], "affected": False, "score": 0, "confidence": "high",
             "reasoning": "Not affected.", "evidence": "", "quotes": []}
            for c in VALUES["criteria"]
        ],
        "constitutional_concerns": {"concern": "none", "rights_involved": [], "reasoning": "None.", "quotes": []},
        "verdict_brief": "It widens access to research tools at modest cost.",
        "case_for": "It widens access.", "case_against": "It costs money.", "uncertainties": [],
    }
    a.update(over)
    return a


def set_crit(a, cid, score, confidence="high"):
    for c in a["criteria"]:
        if c["id"] == cid:
            c.update(affected=True, score=score, confidence=confidence, quotes=[QUOTE],
                     evidence="Studies of public research funding generally find positive spillovers.")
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

def test_no_criteria_affected_is_tossup():
    d = scoring.decide(make_analysis(), VALUES)
    assert d["vote"] == "Toss-up" and d["score"] is None


def test_weighted_vote():
    a = set_crit(set_crit(make_analysis(), "fiscal", -1), "jobs", 2)
    d = scoring.decide(a, VALUES)
    # (64*-1 + 36*2) / 100 = 0.08 -> Toss-up
    assert d["vote"] == "Toss-up" and abs(d["score"] - 0.08) < 1e-9
    a = set_crit(set_crit(make_analysis(), "fiscal", -1), "jobs", 1)
    # (64*-1 + 36*1) / 100 = -0.28 -> Lean No
    assert scoring.decide(a, VALUES)["vote"] == "Lean No"
    a = set_crit(make_analysis(), "safety", 1)
    assert scoring.decide(a, VALUES)["vote"] == "Yes"
    a = set_crit(make_analysis(), "safety", -2)
    assert scoring.decide(a, VALUES)["vote"] == "No"


def test_rights_floor_overrides_only_under_old_values():
    old_values = identities.load("popularist")["versions"]["2026.3"]
    a = set_crit(make_analysis(), "safety", 2)
    del a["constitutional_concerns"]
    old_ids = {c["id"] for c in old_values["criteria"]}
    a["criteria"] = [c for c in a["criteria"] if c["id"] in old_ids]
    a["rights_floor"] = {"concern": "serious", "rights_involved": [], "reasoning": "", "quotes": []}
    d = scoring.decide(a, old_values)
    assert d["vote"] == "No" and d["rights_override"]
    a["rights_floor"]["concern"] = "possible"
    assert scoring.decide(a, old_values)["vote"] == "Toss-up"


def test_constitutional_concern_is_a_flag_not_an_override():
    assert "rights_floor" not in VALUES
    a = set_crit(make_analysis(), "safety", 2)
    a["constitutional_concerns"]["concern"] = "serious"
    d = scoring.decide(a, VALUES)
    assert d["vote"] == "Yes" and not d["rights_override"] and d["constitutional_concern"] == "serious"
    assert "constitutional_concerns" in analyze.output_schema(VALUES)["properties"]
    prompt = analyze.render_system_prompt(VALUES)
    assert "Rights floor" not in prompt and "does not change the vote" in prompt


def test_vote_levels():
    assert [scoring.vote_for(x) for x in (0.5, 0.1, 0.09, -0.09, -0.1, -0.5)] == \
        ["Yes", "Lean Yes", "Toss-up", "Toss-up", "Lean No", "No"]


def test_minor_value_needs_confidence():
    a = set_crit(make_analysis(), "veterans", 2, confidence="low")
    d = scoring.decide(a, VALUES)
    assert d["score"] is None and d["vote"] == "Toss-up"
    a = set_crit(make_analysis(), "veterans", 2, confidence="medium")
    assert scoring.decide(a, VALUES)["vote"] == "Yes"
    # A low-confidence core value still counts.
    a = set_crit(make_analysis(), "jobs", 1, confidence="low")
    assert scoring.decide(a, VALUES)["vote"] == "Yes"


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
    rec = analyze.analyze_bill(client, VALUES, "H.R. 2385", "CREATE AI Act", BILL_TEXT, [])
    assert rec["status"] == "published"
    assert len(rec["attempts"]) == 2 and rec["attempts"][0]["errors"]
    # Retry tells the model what went wrong.
    assert "failed the automated checks" in client.calls[1]["messages"][0]["content"][1]["text"]
    assert client.calls[0]["model"] == config.MODEL


def test_analyze_holds_after_two_failures():
    bad = json.dumps(make_analysis(summary="Republicans wrote it."))
    rec = analyze.analyze_bill(FakeClient([bad, bad]), VALUES, "H.R. 2385", "x", BILL_TEXT, [])
    assert rec["status"] == "held" and rec["analysis"] is None


def test_system_prompt_renders():
    s = analyze.render_system_prompt(VALUES)
    assert "{" not in s.split("# Rules")[0].replace("{version}", "")
    assert all(c["id"] in s for c in VALUES["criteria"])


# --- values versions ---

def test_affected_criterion_needs_evidence():
    a = set_crit(make_analysis(), "jobs", 1)
    for c in a["criteria"]:
        if c["id"] == "jobs":
            c["evidence"] = " "
    assert any("evidence" in e for e in analyze.structural_errors(a, VALUES))


def test_people_check_covers_evidence_and_brief():
    a = make_analysis(verdict_brief="Speaker Johnson wants this.")
    assert checks.check_people(a, ["Mike Johnson"], "x")


def test_values_files_are_consistent():
    for i in identities.ids():
        ident = identities.load(i)
        assert ident["id"] == i and ident["current_version"] in ident["versions"]
        for ver, v in ident["versions"].items():
            assert v["version"] == ver and v["identity"] == i
            assert len({c["id"] for c in v["criteria"]}) == len(v["criteria"])
            assert v["changelog"][0]["version"] == ver


def test_values_diff_lists_added_removed_changed():
    from seat536 import site
    allv = identities.load("popularist")["versions"]
    d = site.values_diff(allv["2026.1"], allv["2026.2"])
    added = {c["id"] for c in d["added"]}
    removed = {c["id"] for c in d["removed"]}
    assert {"housing", "health_costs", "prices"} <= added
    assert "affordability" in removed
    assert any(c["new"]["id"] == "jobs" for c in d["changed"])


def test_published_verdict_not_rescored_when_values_change(tmp_path, monkeypatch):
    from datetime import date
    from seat536 import run
    monday = date(2026, 9, 14)
    item = house.curate(house.parse_schedule((FIX / "floor_20260914.xml").read_bytes()))[0]
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run.house, "fetch_schedule", lambda m: (b"<schedule/>", "https://example.test/s"))
    monkeypatch.setattr(run.house, "parse_schedule", lambda xml: [item])
    monkeypatch.setattr(run.house, "curate", lambda items: items)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, "https://example.test/bill"))
    import hashlib
    wd = tmp_path / "weeks" / monday.isoformat() / "popularist"
    wd.mkdir(parents=True)
    old = {"status": "published", "values_version": "2026.1",
           "text_sha256": hashlib.sha256(BILL_TEXT.encode()).hexdigest()}
    (wd / f"{item.slug}.json").write_text(json.dumps(old))
    ident = identities.load("popularist")
    run.run_week(monday, client=None, identities=[ident], member_names=[], usage={}, dry_run=False)
    assert json.loads((wd / f"{item.slug}.json").read_text()) == old


def test_parse_weeks_range_newest_first():
    from datetime import date
    from seat536 import run
    got = run.parse_weeks("2026-11-18..2026-11-02, 2026-09-09")
    assert got == [date(2026, 11, 16), date(2026, 11, 9), date(2026, 11, 2), date(2026, 9, 7)]


def test_backfill_cap_stops_and_records_unanalyzed(tmp_path, monkeypatch):
    from datetime import date
    from seat536 import run
    items = house.curate(house.parse_schedule((FIX / "floor_20260914.xml").read_bytes()))
    assert len(items) >= 2
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run.house, "fetch_schedule", lambda m: (b"<schedule/>", "https://example.test/s"))
    monkeypatch.setattr(run.house, "parse_schedule", lambda xml: items)
    monkeypatch.setattr(run.house, "curate", lambda its: its)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT + it.slug, "https://example.test/b"))
    import seat536.analyze as an
    monkeypatch.setattr(an, "analyze_bill", lambda *a, **k: {"status": "held", "cost_usd": 1.0})
    limits = run.RunLimits(max_new=1)
    ident = identities.load("popularist")
    for monday in (date(2026, 9, 14), date(2026, 9, 7)):
        run.run_week(monday, None, [ident], [], {}, False, limits)
    meta = json.loads((tmp_path / "weeks" / "2026-09-14" / "week.json").read_text())
    assert meta["picked"] == [items[0].slug]
    assert meta["not_analyzed"] == [i.slug for i in items[1:]]
    assert not (tmp_path / "weeks" / "2026-09-07").exists()  # cap reached: older week untouched
    assert limits.new == 1 and limits.spent == 1.0


def test_bill_shows_only_in_latest_week(tmp_path, monkeypatch):
    from datetime import date
    from seat536 import run
    item = house.curate(house.parse_schedule((FIX / "floor_20260914.xml").read_bytes()))[0]
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run.house, "fetch_schedule", lambda m: (b"<schedule/>", "https://example.test/s"))
    monkeypatch.setattr(run.house, "parse_schedule", lambda xml: [item])
    monkeypatch.setattr(run.house, "curate", lambda its: its)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, "https://example.test/b"))
    calls = []
    import seat536.analyze as an
    monkeypatch.setattr(an, "analyze_bill", lambda *a, **k: calls.append(1) or {"status": "held", "cost_usd": 1.0})
    ident = identities.load("popularist")
    early, late = date(2026, 9, 7), date(2026, 9, 14)
    # Live order: early week first, then the bill is scheduled again.
    run.run_week(early, None, [ident], [], {}, False)
    run.run_week(late, None, [ident], [], {}, False)
    assert len(calls) == 1  # same text: carried over, not re-scored
    e = json.loads((tmp_path / "weeks" / early.isoformat() / "week.json").read_text())
    l = json.loads((tmp_path / "weeks" / late.isoformat() / "week.json").read_text())
    assert e["picked"] == [] and e["moved_to_later_week"] == {item.slug: late.isoformat()}
    assert l["picked"] == [item.slug]
    assert (tmp_path / "weeks" / early.isoformat() / "popularist" / f"{item.slug}.json").exists()
    # Backfill order: the early week is re-run after the later one; it stays out.
    run.run_week(early, None, [ident], [], {}, False)
    e = json.loads((tmp_path / "weeks" / early.isoformat() / "week.json").read_text())
    assert e["picked"] == [] and len(calls) == 1


def test_curation_skips_concurrent_resolutions():
    mk = lambda n: house.FloorItem("1", n, "t", "Items that may be considered pursuant to a rule",
                                   [{"url": "https://x/y.xml", "type": "XML"}])
    got = [i.legis_num for i in house.curate([mk("H. Con. Res. 113"), mk("S. Con. Res. 33"),
                                              mk("H. Res. 5"), mk("H.J. Res. 210"), mk("H.R. 1")])]
    assert got == ["H.J. Res. 210", "H.R. 1"]


def test_quote_check_ignores_pdf_margin_line_numbers():
    from seat536 import checks
    text = ("organized pursu-16\nant to section 7 of this Act shall 17\nbe treated as lawful under "
            "the antitrust laws and any simi-18\nlar State provision. 19\n")
    ok = {"key_provisions": [{"quote": "section 7 of this Act shall be treated as lawful under the antitrust laws"},
                             {"quote": "the antitrust laws and any similar State provision"}]}
    assert checks.check_quotes(ok, text) == []
    bad = {"key_provisions": [{"quote": "section 8 of this Act shall be treated as lawful under the antitrust laws"}]}
    assert checks.check_quotes(bad, text)


def test_recheck_publishes_held_verdict_without_new_call(tmp_path, monkeypatch):
    import hashlib
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    ident = identities.load("popularist")
    values = ident["values"]
    analysis = {"summary": "s", "key_provisions": [], "verdict_brief": "b",
                "rights_floor": {"concern": "none", "quotes": []},
                "criteria": [{"id": c["id"], "affected": False, "score": 0, "confidence": "low",
                              "quotes": [], "evidence": "", "reasoning": ""} for c in values["criteria"]]}
    text = BILL_TEXT
    (tmp_path / "texts" / "2026-09-14").mkdir(parents=True)
    (tmp_path / "texts" / "2026-09-14" / "h-r-1.txt").write_text(text)
    rec = {"legis_num": "H.R. 1", "title": "T", "slug": "h-r-1", "week_of": "2026-09-14",
           "identity": "popularist", "values_version": values["version"], "status": "held",
           "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
           "attempts": [{"stop_reason": "end_turn", "raw_output": json.dumps(analysis),
                         "errors": ["Quote not found in the bill text: 'x'"]}]}
    p = tmp_path / "weeks" / "2026-09-14" / "popularist" / "h-r-1.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(rec))
    run.recheck_held([ident], [])
    got = json.loads(p.read_text())
    assert got["status"] == "published" and got["decision"]["vote"] == "Toss-up"
    assert got["rechecked"]["old_errors"]
    assert json.loads((tmp_path / "corrections.json").read_text())[0]["bill"].startswith("H.R. 1")


def test_rescore_replaces_only_on_success_and_logs(tmp_path, monkeypatch):
    import hashlib
    from seat536 import run
    import seat536.analyze as an
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    ident = identities.load("popularist")
    (tmp_path / "texts" / "2026-09-14").mkdir(parents=True)
    (tmp_path / "texts" / "2026-09-14" / "h-r-1.txt").write_text(BILL_TEXT)
    old = {"legis_num": "H.R. 1", "title": "T", "slug": "h-r-1", "week_of": "2026-09-14",
           "identity": "popularist", "values_version": "2026.3", "status": "published",
           "text_sha256": hashlib.sha256(BILL_TEXT.encode()).hexdigest(),
           "decision": {"vote": "Toss-up"}}
    p = tmp_path / "weeks" / "2026-09-14" / "popularist" / "h-r-1.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(old))
    monkeypatch.setattr(an, "analyze_bill", lambda *a, **k: {"status": "held", "cost_usd": 0.5})
    run.rescore("2026-09-14/h-r-1", ident, None, [], {}, "Why.")
    assert json.loads(p.read_text()) == old  # held: old verdict kept
    analysis = set_crit(make_analysis(), "safety", 2)
    monkeypatch.setattr(an, "analyze_bill", lambda *a, **k: {"status": "published", "analysis": analysis,
                                                             "cost_usd": 0.5})
    run.rescore("2026-09-14/h-r-1", ident, None, [], {}, "Why.")
    new = json.loads(p.read_text())
    assert new["values_version"] == ident["values"]["version"] and new["decision"]["vote"] == "Yes"
    assert new["rescored"]["previous"]["decision"]["vote"] == "Toss-up"
    log = json.loads((tmp_path / "corrections.json").read_text())
    assert "Before: Toss-up" in log[0]["correction"] and "After: Yes" in log[0]["correction"]
