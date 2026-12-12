from datetime import datetime, timedelta, timezone

from seat536 import social


def _bill(vote="Yes", why="Does a thing. Also another thing.", title="A bill [Good Name Act]",
          num="H.R. 1234", days_ago=1):
    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    v = {"voter": {"id": "popularist"}, "status": "published", "vote": vote, "analyzed_at": when,
         "brief": {"bottom_line": why, "rows": [{"name": "Good jobs and pay"}]}}
    return {"legis_num": num, "title": title, "week": "2026-12-07", "slug": "h-r-1234",
            "votes": [v], "by": {"popularist": v}}


def test_hashtag():
    assert social.hashtag("H.R. 1234") == "#hr1234"
    assert social.hashtag("S. 4668") == "#s4668"
    assert social.hashtag("H.J.Res. 7") == "#hjres7"
    assert social.hashtag("Senate amendment to H.R. 2347") == "#hr2347"


def test_compose_has_vote_reason_hashtag_link():
    text = social.compose(_bill(), _bill()["by"]["popularist"])
    assert text.startswith("✅ I would vote YES on H.R. 1234, Good Name Act.")
    assert "Does a thing." in text and "#hr1234" in text
    # Links to the persona's own page, which has that persona's share card.
    assert "/weeks/2026-12-07/h-r-1234-popularist.html?v=" in text.split()[-1]
    assert social._x_len(text) <= social.LIMIT


def test_compose_fits_with_long_reason_and_title():
    b = _bill(why="Long sentence about effects. " * 30, title="[" + "Very long title " * 20 + "]")
    text = social.compose(b, b["by"]["popularist"])
    assert social._x_len(text) <= social.LIMIT
    assert "#hr1234" in text and "Long sentence about effects." in text


def test_undecided_and_update_wording():
    b = _bill(vote="Toss-up")
    text = social.compose(b, b["by"]["popularist"], update_from="Lean Yes")
    assert text.startswith("⚖️ Update: I would be undecided on H.R. 1234 (was Lean Yes")
    b = _bill(vote="Lean No")
    assert social.compose(b, b["by"]["popularist"]).startswith("❌ I would lean NO on H.R. 1234")


def test_impact_called_out():
    b = _bill()
    b["by"]["popularist"]["brief"]["impact_label"] = "+44"
    assert "Good Name Act. Impact +44." in social.compose(b, b["by"]["popularist"])


def test_x_len_counts_emoji_double():
    assert social._x_len("✅ a") == 4 and social._x_len("https://example.com/x") == 23


def test_pending_skips_posted_old_and_unpublished():
    fresh, old = _bill(), _bill(days_ago=40)
    old["slug"] = "old"
    assert [b for b, _, _ in social.pending([fresh, old], "popularist", {})] == [fresh]
    ledger = {"popularist": {"2026-12-07/h-r-1234": {"vote": "Yes"}}}
    assert social.pending([fresh], "popularist", ledger) == []
    ledger["popularist"]["2026-12-07/h-r-1234"]["vote"] = "No"
    assert social.pending([fresh], "popularist", ledger)[0][2] == "No"   # changed vote: update post
    fresh["by"]["popularist"]["status"] = "skipped"
    assert social.pending([fresh], "popularist", {}) == []


def test_seed_marks_without_posting():
    ledger = {}
    assert social.seed([_bill()], ledger) == 1
    assert social.pending([_bill()], "popularist", ledger) == []


def test_off_without_credentials(monkeypatch, capsys):
    monkeypatch.delenv("X_POSTER_URL", raising=False)
    assert social.main([]) == 0
    assert "X posting is off" in capsys.readouterr().out


def test_posts_through_worker_and_logs(monkeypatch, tmp_path):
    from seat536 import site
    b = _bill()
    b["votes"][0]["voter"] = {"id": "popularist", "name": "The Popularist"}
    monkeypatch.setattr(site, "build", lambda: ([b], [{"id": "popularist", "name": "The Popularist"}]))
    monkeypatch.setattr(social, "LEDGER", tmp_path / "posted.json")
    monkeypatch.setenv("X_POSTER_URL", "https://poster.example")
    monkeypatch.setattr(social, "connected", lambda url: {"popularist": True})
    monkeypatch.setattr(social, "_live", lambda url: True)
    monkeypatch.setattr(social, "github_oidc_token", lambda: "oidc")
    sent = []
    monkeypatch.setattr(social, "post", lambda url, persona, text, oidc: sent.append((persona, text)) or "123")
    assert social.main([]) == 0
    assert sent and sent[0][0] == "popularist" and "#hr1234" in sent[0][1]
    assert social.load_ledger()["popularist"]["2026-12-07/h-r-1234"]["post_id"] == "123"
    assert social.main([]) == 0 and len(sent) == 1   # never twice


def test_title_clip_keeps_initials():
    b = _bill(title="Michael D. Rogers National Defense Authorization Act for Fiscal Year 2027",
              why="Funds things. " * 18)
    text = social.compose(b, b["by"]["popularist"])
    assert ", Michael D.\n" not in text and ", Michael D. " not in text.split("\n")[0][-14:]
    first = text.split("\n")[0]
    assert "Michael D. Rogers" in first


def test_post_link_changes_with_verdict():
    a, b = _bill(vote="Yes"), _bill(vote="Toss-up")
    ua, ub = social.post_url(a, a["by"]["popularist"]), social.post_url(b, b["by"]["popularist"])
    assert ua != ub and ua.split("?")[0] == ub.split("?")[0]
    assert social.compose(a, a["by"]["popularist"]).endswith(ua)


def test_correction_wording():
    b = _bill(days_ago=3)
    v = b["by"]["popularist"]
    done = {"2026-12-07/h-r-1234": {"vote": "Toss-up",
                                    "posted_at": datetime.now(timezone.utc).isoformat()}}
    assert social.is_correction(b, v, done)
    text = social.compose(b, v, update_from="Toss-up", correction=True)
    assert "corrects my earlier post, which said Toss-up in error" in text
    assert "new analysis" not in text
    fresh = _bill(days_ago=0)
    old = {"2026-12-07/h-r-1234": {"vote": "Toss-up", "posted_at": "2026-01-01T00:00:00+00:00"}}
    assert not social.is_correction(fresh, fresh["by"]["popularist"], old)
