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
    assert text.startswith("I would vote Yes on H.R. 1234, Good Name Act.")
    assert "Does a thing." in text and "#hr1234" in text
    assert text.endswith("https://seat536.com/weeks/2026-12-07/h-r-1234.html") or "/weeks/2026-12-07/h-r-1234.html" in text
    assert social._x_len(text) <= social.LIMIT


def test_compose_fits_with_long_reason_and_title():
    b = _bill(why="Long sentence about effects. " * 30, title="[" + "Very long title " * 20 + "]")
    text = social.compose(b, b["by"]["popularist"])
    assert social._x_len(text) <= social.LIMIT
    assert "#hr1234" in text and "Long sentence about effects." in text


def test_undecided_and_update_wording():
    b = _bill(vote="Toss-up")
    text = social.compose(b, b["by"]["popularist"], update_from="Lean Yes")
    assert text.startswith("Update: I would be undecided on H.R. 1234 (was Lean Yes")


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


def test_oauth_signature_matches_x_docs_example():
    # Example from X's "Creating a signature" docs (POST statuses/update).
    url = "https://api.twitter.com/1.1/statuses/update.json?include_entities=true"
    h = social.oauth_header(
        "POST", url, ("xvz1evFS4wEEPTGEFPHBog", "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw"),
        ("370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb", "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE"),
        extra={"status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
        nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", ts="1318622958")
    assert 'oauth_signature="hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D"' in h


def test_off_without_credentials(monkeypatch, capsys):
    for k in ("X_API_KEY", "X_API_SECRET"):
        monkeypatch.delenv(k, raising=False)
    assert social.main([]) == 0
    assert "X posting is off" in capsys.readouterr().out
