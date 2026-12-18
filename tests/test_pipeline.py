import json
from pathlib import Path
from types import SimpleNamespace

from seat536 import checks, config, effects, house, scoring

FIX = Path(__file__).parent / "fixtures"
from seat536 import identities
VALUES = identities.current_values()
IDENT = identities.load("popularist")
VALUE_IDS = identities.scored_value_ids([IDENT])
CATALOG = identities.catalog()
BILL_TEXT = house.xml_to_text((FIX / "bill_hr2385ih.xml").read_bytes())
QUOTE = "Access to the computational resources and datasets necessary for artificial intelligence research"


def make_analysis(**over):
    a = {
        "summary": "The bill creates a national research resource for artificial intelligence.",
        "key_provisions": [{"description": "Findings.", "quote": QUOTE}],
        "untouched": list(VALUE_IDS),
        "effects": [],
        "constitutional_concerns": {"concern": "none", "rights_involved": [], "reasoning": "None.", "quotes": []},
        "case_for": "It widens access.", "case_against": "It costs money.", "uncertainties": [],
    }
    a.update(over)
    return a


def set_fx(a, cid, direction, size="moderate", confidence="high", headline=None):
    a["untouched"] = [i for i in a["untouched"] if i != cid]
    a["effects"] = [e for e in a["effects"] if e["id"] != cid] + [{
        "id": cid, "direction": direction, "size": size, "horizon": "near", "confidence": confidence,
        "headline": headline or f"Changes {cid}.", "reasoning": "Because.", "quotes": [QUOTE],
        "evidence": "Studies of public research funding generally find positive spillovers."}]
    return a


def weight(cid):
    return next(c["weight"] for c in VALUES["criteria"] if c["id"] == cid)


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

def test_no_values_touched_is_tossup():
    d = scoring.decide(make_analysis(), VALUES)
    assert d["vote"] == "Toss-up" and d["score"] is None and d["impact"] == 0


def test_net_direction_weights_size():
    # One large harm against a moderate help on a similar value: size decides.
    a = set_fx(set_fx(make_analysis(), "fiscal", "worsens", "large"), "jobs", "improves", "moderate")
    d = scoring.decide(a, VALUES)
    pull = -weight("fiscal") * 10 + weight("jobs") * 3
    mass = weight("fiscal") * 10 + weight("jobs") * 3
    assert abs(d["score"] - round(pull / mass, 3)) < 1e-9 and d["vote"] == "No"
    assert d["impact"] == round(pull / 10, 1)
    a = set_fx(make_analysis(), "safety", "improves", "small")
    assert scoring.decide(a, VALUES)["vote"] == "Yes"
    a = set_fx(make_analysis(), "safety", "mixed", "large")
    assert scoring.decide(a, VALUES)["vote"] == "Toss-up"


def test_impact_measures_size_not_breadth():
    broad = make_analysis()
    for cid in ["veterans", "infrastructure", "rural", "science", "children", "disasters",
                "small_business", "consumers", "public_health", "retirement"]:
        set_fx(broad, cid, "improves", "small")
    deep = set_fx(make_analysis(), "health_costs", "improves", "major")
    assert scoring.decide(deep, VALUES)["impact"] > 5 * scoring.decide(broad, VALUES)["impact"]


def test_weights_sum_to_budget():
    assert sum(c["weight"] for c in VALUES["criteria"]) == VALUES["budget"] == 1000
    assert all(c["id"] in CATALOG["by_id"] for c in VALUES["criteria"])


def test_constitutional_concern_is_a_flag_not_an_override():
    a = set_fx(make_analysis(), "safety", "improves", "large")
    a["constitutional_concerns"]["concern"] = "serious"
    d = scoring.decide(a, VALUES)
    assert d["vote"] == "Yes" and d["constitutional_concern"] == "serious"
    prompt = effects.render_system_prompt(CATALOG, VALUE_IDS)
    assert "does not change any vote" in prompt


def test_pass_one_prompt_is_voter_neutral():
    prompt = effects.render_system_prompt(CATALOG, VALUE_IDS)
    assert "weight" not in prompt.lower().split("# rules")[0]
    assert "[minor]" not in prompt and "Popularist" not in prompt


def test_vote_levels():
    assert [scoring.vote_for(x) for x in (0.5, 0.1, 0.09, -0.09, -0.1, -0.5)] == \
        ["Yes", "Lean Yes", "Toss-up", "Toss-up", "Lean No", "No"]


def test_minor_value_needs_confidence():
    a = set_fx(make_analysis(), "veterans", "improves", confidence="low")
    d = scoring.decide(a, VALUES)
    assert d["score"] is None and d["vote"] == "Toss-up"
    a = set_fx(make_analysis(), "veterans", "improves", confidence="medium")
    assert scoring.decide(a, VALUES)["vote"] == "Yes"
    # A low-confidence core value still counts.
    a = set_fx(make_analysis(), "jobs", "improves", confidence="low")
    assert scoring.decide(a, VALUES)["vote"] == "Yes"


def test_bottom_line_uses_top_effect_and_strongest_counter():
    a = set_fx(make_analysis(), "health_costs", "improves", "large", headline="Caps insulin copays.")
    set_fx(a, "fiscal", "worsens", "small", headline="Adds to the deficit.")
    set_fx(a, "science", "improves", "small", headline="Funds a study.")
    assert scoring.decide(a, VALUES)["bottom_line"] == "Caps insulin copays. Weighing against it: Adds to the deficit."


def test_bottom_line_leads_with_the_winning_side():
    # The biggest single effect is a cost, but the benefits add up to more: lead with a benefit.
    rows = [{"counted": True, "pull": -171.0, "mass": 171.0, "headline": "Raises spending."},
            {"counted": True, "pull": 102.0, "mass": 102.0, "headline": "Funds conservation."},
            {"counted": True, "pull": 90.0, "mass": 90.0, "headline": "Expands farm credit."}]
    assert scoring.bottom_line(rows) == "Funds conservation. Weighing against it: Raises spending."


def test_unscored_value_is_marked():
    a = make_analysis()
    d = scoring.decide(a, VALUES, considered=[i for i in VALUE_IDS if i != "jobs"])
    assert next(r for r in d["rows"] if r["id"] == "jobs")["unscored"]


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


def test_pass_one_retries_then_publishes():
    bad = make_analysis(key_provisions=[{"description": "x",
                        "quote": "This quote was invented by the model and is not in the bill"}])
    good = set_fx(make_analysis(), "jobs", "improves")
    client = FakeClient([json.dumps(bad), json.dumps(good)])
    rec = effects.score_bill(client, CATALOG, VALUE_IDS, "H.R. 2385", "CREATE AI Act", BILL_TEXT, [])
    assert rec["status"] == "published"
    assert len(rec["attempts"]) == 2 and rec["attempts"][0]["errors"]
    assert "failed the automated checks" in client.calls[1]["messages"][0]["content"][1]["text"]
    assert client.calls[0]["model"] == config.MODEL


def test_pass_one_holds_after_two_failures():
    bad = json.dumps(make_analysis(summary="Republicans wrote it."))
    rec = effects.score_bill(FakeClient([bad, bad]), CATALOG, VALUE_IDS, "H.R. 2385", "x", BILL_TEXT, [])
    assert rec["status"] == "held" and rec["analysis"] is None


def test_every_value_listed_once():
    a = set_fx(make_analysis(), "jobs", "improves")
    assert effects.structural_errors(a, VALUE_IDS) == []
    a["untouched"].append("jobs")
    assert effects.structural_errors(a, VALUE_IDS)
    a = make_analysis(untouched=VALUE_IDS[1:])
    assert effects.structural_errors(a, VALUE_IDS)


def test_effect_needs_evidence():
    a = set_fx(make_analysis(), "jobs", "improves")
    a["effects"][0]["evidence"] = " "
    assert any("evidence" in e for e in effects.structural_errors(a, VALUE_IDS))


def test_people_check_covers_headlines():
    a = set_fx(make_analysis(), "jobs", "improves", headline="Speaker Johnson wants this.")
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
    monkeypatch.setattr(run.house, "curate", lambda items, *a, **k: items)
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
    monkeypatch.setattr(run.house, "curate", lambda its, *a, **k: its)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT + it.slug, "https://example.test/b"))
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: {"status": "held", "cost_usd": 1.0, "attempts": []})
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
    monkeypatch.setattr(run.house, "curate", lambda its, *a, **k: its)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, "https://example.test/b"))
    calls = []
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: calls.append(1) or {"status": "held", "cost_usd": 1.0, "attempts": []})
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


def test_curation_adds_suspension_bills_once_voted_outside_the_cap():
    mk = lambda n, cat: house.FloorItem("1", n, "t", cat, [{"url": "https://x/y.xml", "type": "XML"}])
    sus = "Items that may be considered under suspension of the rules"
    rule = "Items that may be considered pursuant to a rule"
    items = ([mk("H.R. 185", sus), mk("H.R. 2", sus), mk("H. Res. 9", sus)]
             + [mk(f"H.R. {100 + n}", rule) for n in range(7)])
    voted = lambda i: i.legis_num in ("H.R. 185", "H. Res. 9")
    got = [i.legis_num for i in house.curate(items, voted=voted)]
    assert got == ["H.R. 185", "H.R. 100", "H.R. 101", "H.R. 102", "H.R. 103", "H.R. 104"]
    assert "H.R. 185" not in [i.legis_num for i in house.curate(items)]
    twice = [mk("H.R. 9", sus), mk("H.R. 9", rule)]
    got = house.curate(twice, voted=lambda i: True)
    assert len(got) == 1 and got[0].category == rule


def test_weeks_to_run_adds_last_week_on_mondays():
    from datetime import date
    from seat536 import run
    assert run.weeks_to_run(date(2026, 12, 21)) == [date(2026, 12, 14), date(2026, 12, 21)]
    assert run.weeks_to_run(date(2026, 12, 22)) == [date(2026, 12, 21)]


def test_quote_check_ignores_pdf_margin_line_numbers():
    from seat536 import checks
    text = ("organized pursu-16\nant to section 7 of this Act shall 17\nbe treated as lawful under "
            "the antitrust laws and any simi-18\nlar State provision. 19\n")
    ok = {"key_provisions": [{"quote": "section 7 of this Act shall be treated as lawful under the antitrust laws"},
                             {"quote": "the antitrust laws and any similar State provision"}]}
    assert checks.check_quotes(ok, text) == []
    bad = {"key_provisions": [{"quote": "section 8 of this Act shall be treated as lawful under the antitrust laws"}]}
    assert checks.check_quotes(bad, text)


def _held_setup(tmp_path, analysis):
    import hashlib
    from seat536 import run
    sha = hashlib.sha256(BILL_TEXT.encode()).hexdigest()
    (tmp_path / "texts" / "2026-09-14").mkdir(parents=True)
    (tmp_path / "texts" / "2026-09-14" / "h-r-1.txt").write_text(BILL_TEXT)
    fx = {"legis_num": "H.R. 1", "title": "T", "text_sha256": sha, "status": "held",
          "text_path": "texts/2026-09-14/h-r-1.txt", "values_considered": VALUE_IDS,
          "attempts": [{"stop_reason": "end_turn", "raw_output": json.dumps(analysis),
                        "errors": ["Quote not found in the bill text: 'x'"]}]}
    run.write_json(run.effects_path(sha), fx)
    rec = {"legis_num": "H.R. 1", "title": "T", "slug": "h-r-1", "week_of": "2026-09-14",
           "identity": "popularist", "values_version": VALUES["version"], "status": "held",
           "text_sha256": sha, "effects_sha256": sha, "effects_file": f"effects/{sha[:16]}.json"}
    p = tmp_path / "weeks" / "2026-09-14" / "popularist" / "h-r-1.json"
    run.write_json(p, rec)
    return p, sha


def test_recheck_publishes_held_verdict_without_new_call(tmp_path, monkeypatch):
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    p, sha = _held_setup(tmp_path, set_fx(make_analysis(), "safety", "improves"))
    run.recheck_held([IDENT], [])
    got = json.loads(p.read_text())
    assert got["status"] == "published" and got["decision"]["vote"] == "Yes"
    assert json.loads(run.effects_path(sha).read_text())["rechecked"]["old_errors"]
    assert json.loads((tmp_path / "corrections.json").read_text())[0]["bill"].startswith("H.R. 1")


def test_rescore_is_pass_two_only_and_logged(tmp_path, monkeypatch):
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    p, sha = _held_setup(tmp_path, set_fx(make_analysis(), "safety", "improves"))
    run.recheck_held([IDENT], [])
    rec = json.loads(p.read_text())
    rec["decision"]["vote"] = "No"
    rec["values_version"] = "2026.4"
    p.write_text(json.dumps(rec))
    run.rescore("2026-09-14/h-r-1", IDENT, "Why.")
    new = json.loads(p.read_text())
    assert new["decision"]["vote"] == "Yes" and new["rescored"]["previous"]["decision"]["vote"] == "No"
    assert "Before: No" in json.loads((tmp_path / "corrections.json").read_text())[0]["correction"]


def test_migrate_replaces_legacy_only_on_success(tmp_path, monkeypatch):
    import hashlib
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    sha = hashlib.sha256(BILL_TEXT.encode()).hexdigest()
    (tmp_path / "texts" / "2026-09-14").mkdir(parents=True)
    (tmp_path / "texts" / "2026-09-14" / "h-r-1.txt").write_text(BILL_TEXT)
    run.write_json(tmp_path / "weeks" / "2026-09-14" / "week.json", {"picked": ["h-r-1"]})
    old = {"legis_num": "H.R. 1", "title": "T", "slug": "h-r-1", "week_of": "2026-09-14",
           "identity": "popularist", "values_version": "2026.4", "status": "published",
           "text_sha256": sha, "decision": {"vote": "No", "score": -0.7}, "analysis": {}}
    p = tmp_path / "weeks" / "2026-09-14" / "popularist" / "h-r-1.json"
    run.write_json(p, old)
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: {"status": "held", "cost_usd": 0.4,
                                                                 "attempts": []})
    usage = {}
    run.migrate([IDENT], None, [], usage, run.RunLimits())
    assert json.loads(p.read_text()) == old  # held: old verdict kept
    run.effects_path(sha).unlink()
    analysis = set_fx(make_analysis(), "safety", "improves")
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: {"status": "published", "analysis": analysis,
                                                                 "cost_usd": 0.4, "attempts": []})
    run.migrate([IDENT], None, [], usage, run.RunLimits())
    new = json.loads(p.read_text())
    assert new["decision"]["vote"] == "Yes" and new["migrated"]["previous"]["vote"] == "No"
    assert new["values_version"] == VALUES["version"]
    log = json.loads((tmp_path / "corrections.json").read_text())
    assert "H.R. 1 No to Yes" in log[0]["correction"]
    # Idempotent: a second run does nothing.
    run.migrate([IDENT], None, [], usage, run.RunLimits())
    assert len(json.loads((tmp_path / "corrections.json").read_text())) == 1


# --- multiple voters ---

PRAG = identities.load("pragmatist")


def test_pragmatist_weights_budget_and_zeros():
    v = PRAG["values"]
    assert sum(c["weight"] for c in v["criteria"]) == v["budget"] == 1000
    zero = {c["id"] for c in v["criteria"] if c["weight"] == 0}
    assert {"gun_rights", "free_speech", "abortion_access", "gun_rules"} <= zero
    assert all(c.get("rationale") for c in v["criteria"])
    assert {c["id"] for c in v["criteria"]} == set(CATALOG["by_id"])


def test_discount_counts_long_run_less_only_for_discounting_voter():
    a = set_fx(make_analysis(), "jobs", "improves", "moderate")
    set_fx(a, "growth", "worsens", "moderate")
    for e in a["effects"]:
        e["horizon"] = "near" if e["id"] == "jobs" else "long"
    pop = scoring.decide(a, VALUES)
    prag = scoring.decide(a, PRAG["values"])
    assert all(r["discount"] == 1.0 for r in pop["rows"] if r["touched"])
    g = next(r for r in prag["rows"] if r["id"] == "growth")
    assert abs(g["discount"] - 1 / 1.02 ** 20) < 1e-3 and prag["discount_rate"] == 0.02
    assert prag["score"] > 0  # the near-term help outweighs the discounted long-run harm
    rows = {r["id"] for r in prag["rows"]}
    assert "gun_rights" not in rows  # zero-weight values are left out


def no_horizons(a):
    for e in a["effects"]:
        e.pop("horizon", None)
    return a


def test_fill_voters_adds_missing_voter_without_model(tmp_path, monkeypatch):
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    p, sha = _held_setup(tmp_path, no_horizons(set_fx(make_analysis(), "safety", "improves")))
    run.write_json(tmp_path / "weeks" / "2026-09-14" / "week.json", {"picked": ["h-r-1"]})
    run.recheck_held([IDENT, PRAG], [])
    run.fill_voters([IDENT, PRAG])
    pp = tmp_path / "weeks" / "2026-09-14" / "pragmatist" / "h-r-1.json"
    assert not pp.exists()  # no horizons yet: the discounting voter waits
    fx = json.loads(run.effects_path(sha).read_text())
    for e in fx["analysis"]["effects"]:
        e["horizon"] = "near"
    run.write_json(run.effects_path(sha), fx)
    run.fill_voters([IDENT, PRAG])
    got = json.loads(pp.read_text())
    assert got["decision"]["vote"] == "Yes" and got["values_version"] == "2026.1"


def test_horizon_supplement_only_adds_tags():
    from seat536 import horizons
    a = no_horizons(set_fx(make_analysis(), "jobs", "improves"))
    fx = {"legis_num": "H.R. 1", "status": "published", "analysis": json.loads(json.dumps(a))}
    out = json.dumps({"horizons": [{"id": "jobs", "horizon": "medium"}]})
    horizons.add(FakeClient([out]), fx, CATALOG)
    assert fx["analysis"]["effects"][0]["horizon"] == "medium" and not horizons.needs(fx)
    assert {k: v for k, v in fx["analysis"].items() if k != "effects"} == \
        {k: v for k, v in a.items() if k != "effects"}
    bad = {"legis_num": "H.R. 1", "status": "published", "analysis": json.loads(json.dumps(a))}
    horizons.add(FakeClient([json.dumps({"horizons": []})]), bad, CATALOG)
    assert horizons.needs(bad)

def test_compare_explains_voter_differences():
    from seat536 import site
    def view(name, weights, rows, score, vote):
        voter = {"id": name, "name": "The " + name.title(), "short": name.title()}
        return {"voter": voter, "vote": vote, "vals": {"criteria": [{"id": k, "weight": w} for k, w in weights.items()]},
                "brief": {"two_pass": True, "score": score,
                          "rows": [{"id": k, "name": k, "contribution": c} for k, c in rows.items()]}}
    a = view("alpha", {"jobs": 30, "biz": 10}, {"jobs": -0.75, "biz": 0.25}, -0.5, "No")
    b = view("beta", {"jobs": 0, "biz": 10}, {"biz": 1.0}, 1.0, "Yes")
    bill = {"votes": [a, b], "analysis": {"effects": [{"id": "jobs", "direction": "worsens", "size": "small"}]}}
    c = site.compare(bill)
    assert c["split"] == "opposite"
    assert c["hi"] is b and c["lo"] is a
    assert c["reasons"][0]["name"] == "jobs" and "The Beta gives it no weight" in c["reasons"][0]["why"]
    assert "makes up more of what The Beta weighs" in c["reasons"][1]["why"]
    assert site.compare({"votes": [a], "analysis": {}}) is None


# --- giant bills (analyzed in parts) ---

from seat536 import giant

GIANT_QUOTE = "The Secretary shall establish a program to expand housing for members of the armed forces"


def giant_text(filler=3000):
    pad = "This section makes a routine technical and conforming amendment to existing law.\n" * filler
    return ("SECTION 1. SHORT TITLE.\nSec. 1. Short title.\nTITLE I—HOUSING\nSec. 101. Housing.\n"
            "TITLE II—REPORTS\nSec. 201. Reports.\n"
            "DIVISION A—DEFENSE AUTHORIZATIONS\nTITLE I—HOUSING\nSEC. 101. HOUSING.\n"
            f"{GIANT_QUOTE} in high-cost areas.\n{pad}"
            "TITLE II—REPORTS\nSEC. 201. REPORTS.\n" + pad + "SEC. 202. MORE REPORTS.\n" + pad)


def test_giant_split_skips_contents_and_labels_parts():
    contents, parts = giant.split(giant_text(), limit=300_000)
    assert "Sec. 101. Housing." in contents and "SEC. 101" not in contents
    assert [p["label"] for p in parts][0].startswith("DIVISION A—DEFENSE AUTHORIZATIONS")
    contents, parts = giant.split(giant_text(), limit=100_000)
    assert len(parts) >= 3 and all(p["end"] - p["start"] <= 100_000 for p in parts)
    assert any("TITLE II—REPORTS (part 1 of" in p["label"] for p in parts)
    # Parts cover the body exactly, in order.
    assert all(a["end"] == b["start"] for a, b in zip(parts, parts[1:]))


def test_giant_bill_triages_analyzes_and_combines():
    text = giant_text()
    _, parts = giant.split(text)
    hit = [GIANT_QUOTE in text[p["start"]:p["end"]] for p in parts]
    assert hit[0]
    tri = [json.dumps({"relevant": h, "value_ids": ["housing"] if h else [],
                       "reason": "Housing program." if h else "Reports only."}) for h in hit]
    part = {"summary": "Expands military housing.",
            "key_provisions": [{"description": "Housing program.", "quote": GIANT_QUOTE},
                               {"description": "Invented.", "quote": "This sentence was never in the bill at all"}],
            "effects": [{"id": "housing", "direction": "improves", "size": "small", "horizon": "medium",
                         "confidence": "medium", "headline": "Adds military housing.", "reasoning": "More units.",
                         "evidence": "Supply studies.", "quotes": [GIANT_QUOTE]}],
            "constitutional_concerns": {"concern": "none", "rights_involved": [], "reasoning": "", "quotes": []}}
    final = make_analysis(key_provisions=[{"description": "Housing.", "quote": GIANT_QUOTE}])
    final = set_fx(final, "housing", "improves", size="small")
    final["effects"][0]["quotes"] = [GIANT_QUOTE]
    client = FakeClient(tri + [json.dumps(part), json.dumps(final)])
    rec = giant.score_giant(client, CATALOG, VALUE_IDS, "H.R. 1", "Defense Act", text, [],
                            cap_usd=15, log=lambda *_: None)
    assert rec["status"] == "published" and rec["method"] == "giant"
    assert rec["analysis"]["effects"][0]["id"] == "housing"
    assert [c["model"] for c in client.calls[:len(parts)]] == [config.TRIAGE_MODEL] * len(parts)
    assert "fallbacks" not in client.calls[0] and client.calls[-1]["fallbacks"] == "default"
    # Only the relevant part went to the analyst; its invented quote was dropped first.
    assert len(client.calls) == len(parts) + 2
    a = rec["parts"][0]["analysis"]
    assert len(a["analysis"]["key_provisions"]) == 1 and a["dropped"]
    assert "Invented." not in client.calls[-1]["messages"][0]["content"][0]["text"]
    assert "Reports only." in client.calls[-1]["messages"][0]["content"][0]["text"]


def test_giant_bill_stops_before_going_over_cap():
    text = giant_text()
    _, parts = giant.split(text)
    tri = [json.dumps({"relevant": True, "value_ids": [], "reason": "x"}) for _ in parts]
    client = FakeClient(tri)
    rec = giant.score_giant(client, CATALOG, VALUE_IDS, "H.R. 1", "Defense Act", text, [],
                            cap_usd=0.05, log=lambda *_: None)
    assert rec["status"] == "over_budget" and rec["analysis"] is None
    assert len(client.calls) == len(parts)  # triage only, no analysis calls


def test_giant_bill_over_budget_is_not_cached(tmp_path, monkeypatch):
    from seat536 import run
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "MAX_BILL_TOKENS", 1000)
    monkeypatch.setattr(giant, "score_giant", lambda *a, **k: {
        "status": "over_budget", "reason": "cap", "cost_usd": 0.07, "analysis": None})
    usage = {}
    fx = run.get_effects({"legis_num": "H.R. 1", "title": "x"}, giant_text(), "ab" * 32, [IDENT],
                         object(), [], usage, run.RunLimits())
    assert fx is None and not (tmp_path / "effects").exists()
    assert sum(usage.values()) == 0.07


def test_giant_bill_resumes_after_outage_without_paying_twice(tmp_path):
    text = giant_text()
    _, parts = giant.split(text)
    hit = [GIANT_QUOTE in text[p["start"]:p["end"]] for p in parts]
    tri = [json.dumps({"relevant": h, "value_ids": [], "reason": "x"}) for h in hit]
    part = {"summary": "Housing.", "key_provisions": [{"description": "Housing.", "quote": GIANT_QUOTE}],
            "effects": [], "constitutional_concerns": {"concern": "none", "rights_involved": [],
                                                       "reasoning": "", "quotes": []}}
    ck = tmp_path / "parts" / "x.json"
    # First run: triage and the part finish, then the connection drops (no output left).
    first = giant.score_giant(FakeClient(tri + [json.dumps(part)]), CATALOG, VALUE_IDS, "H.R. 1",
                              "Defense Act", text, [], cap_usd=15, log=lambda *_: None, checkpoint=ck)
    assert first["status"] == "interrupted" and first["run_cost_usd"] > 0 and ck.exists()
    # Second run: only the combining call is made.
    final = make_analysis(key_provisions=[{"description": "Housing.", "quote": GIANT_QUOTE}])
    client = FakeClient([json.dumps(final)])
    second = giant.score_giant(client, CATALOG, VALUE_IDS, "H.R. 1", "Defense Act", text, [],
                               cap_usd=15, log=lambda *_: None, checkpoint=ck)
    assert second["status"] == "published" and len(client.calls) == 1
    assert second["cost_usd"] > second["run_cost_usd"] and not ck.exists()


def test_xml_text_handles_html_named_entities():
    xml = (b'<?xml version="1.0"?><!DOCTYPE bill PUBLIC "-//US Congress//DTDs/bill.dtd//EN" "bill.dtd">'
           b'<bill><legis-body><section><text>Defense&mdash;authorizations &amp; more&nbsp;here '
           b'&bogus; end</text></section></legis-body></bill>')
    text = house.xml_to_text(xml)
    assert "Defense\u2014authorizations & more here end" in text


def test_internal_clerk_host_rewritten_to_public():
    assert house.public_url("https://docsadmin-clerk.house.gov/billsthisweek/20261207/NDAA27_HR_xml.pdf") \
        == "https://docs.house.gov/billsthisweek/20261207/NDAA27_HR_xml.pdf"
    assert house.public_url("http://docs.house.gov/billsthisweek/x.pdf") == "http://docs.house.gov/billsthisweek/x.pdf"
    assert house.public_url("https://www.govinfo.gov/a.xml") == "https://www.govinfo.gov/a.xml"


def test_skipped_rerun_carries_earlier_verdict(tmp_path, monkeypatch):
    """A re-listed bill whose text fetch failed once gets the earlier verdict, not a new analysis."""
    from datetime import date
    from seat536 import run
    item = house.curate(house.parse_schedule((FIX / "floor_20260914.xml").read_bytes()))[0]
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run.house, "fetch_schedule", lambda m: (b"<schedule/>", "https://example.test/s"))
    monkeypatch.setattr(run.house, "parse_schedule", lambda xml: [item])
    monkeypatch.setattr(run.house, "curate", lambda its, *a, **k: its)
    calls = []
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: calls.append(1) or {"status": "held", "cost_usd": 1.0, "attempts": []})
    ident = identities.load("popularist")
    early, late = date(2026, 9, 7), date(2026, 9, 14)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, "https://example.test/b"))
    run.run_week(early, None, [ident], [], {}, False)

    def fail(it):
        raise RuntimeError("Name or service not known")
    monkeypatch.setattr(run.house, "get_bill_text", fail)
    run.run_week(late, None, [ident], [], {}, False)
    path = tmp_path / "weeks" / late.isoformat() / "popularist" / f"{item.slug}.json"
    assert json.loads(path.read_text())["status"] == "skipped"
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, "https://example.test/b"))
    run.run_week(late, None, [ident], [], {}, False)
    rec = json.loads(path.read_text())
    assert len(calls) == 1 and rec["status"] == "held" and rec["carried_from_week"] == early.isoformat()


def test_html_error_page_is_not_bill_text(monkeypatch):
    item = house.FloorItem("1", "H.R. 1", "X", "rule",
                           [{"url": "https://docs.house.gov/billsthisweek/20261207/A_xml.pdf", "type": "PDF"}])
    monkeypatch.setattr(house, "fetch", lambda url, timeout=60: b"<!DOCTYPE html><html><body>" + b"An error has occurred. " * 20 + b"</body></html>")
    import pytest
    with pytest.raises(RuntimeError, match="HTML"):
        house.get_bill_text(item)


def test_unfetchable_text_carries_verdict_for_same_file(tmp_path, monkeypatch):
    from datetime import date
    from seat536 import run
    url = "https://docs.house.gov/billsthisweek/20260907/BILL_xml.pdf"
    item = house.FloorItem("1", "H.R. 9", "Some Act", "rule", [{"url": url, "type": "PDF"}])
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(run.house, "fetch_schedule", lambda m: (b"<schedule/>", "https://example.test/s"))
    monkeypatch.setattr(run.house, "parse_schedule", lambda xml: [item])
    monkeypatch.setattr(run.house, "curate", lambda its, *a, **k: its)
    monkeypatch.setattr(run.house, "get_bill_text", lambda it: (BILL_TEXT, url))
    monkeypatch.setattr(effects, "score_bill", lambda *a, **k: {"status": "held", "cost_usd": 1.0, "attempts": []})
    ident = identities.load("popularist")
    early, late = date(2026, 9, 7), date(2026, 9, 14)
    run.run_week(early, None, [ident], [], {}, False)

    def fail(it):
        raise RuntimeError("got an HTML page, not bill text")
    monkeypatch.setattr(run.house, "get_bill_text", fail)
    run.run_week(late, None, [ident], [], {}, False)
    rec = json.loads((tmp_path / "weeks" / late.isoformat() / "popularist" / "h-r-9.json").read_text())
    assert rec["status"] == "held" and rec["carried_from_week"] == early.isoformat()
