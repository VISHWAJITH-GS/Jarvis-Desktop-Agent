"""Unit tests for actions/_spotify_match.py and scope routing (no network, no real Spotify)."""

from __future__ import annotations

from actions._spotify_match import decide, norm, parse_query, score_candidate, verify_track_match


def test_norm_feat_ampersand_numbers_and_multilingual():
    assert norm("Rock & Roll (feat. Two Chainz)") == norm("Rock and Roll ft 2 Chainz")
    # Non-Latin input must be preserved and never emptied
    assert norm("こんにちは 世界") == "こんにちは 世界"
    assert norm("நன்றி") == "நன்றி"
    assert norm("!!!") == "!!!"


def test_parse_query_scope_routing():
    pq1 = parse_query("play my workout playlist")
    assert pq1.scope == "playlist"
    assert pq1.mine is True
    assert "workout" in pq1.track.lower()

    pq2 = parse_query("shuffle songs by Daft Punk")
    assert pq2.scope == "artist"
    assert pq2.shuffle is True
    assert pq2.artist.lower() == "daft punk"

    pq3 = parse_query("play the album Random Access Memories by Daft Punk")
    assert pq3.scope == "album"
    assert pq3.track.lower() == "random access memories"
    assert pq3.artist.lower() == "daft punk"

    pq4 = parse_query("play my liked songs")
    assert pq4.scope == "playlist"
    assert pq4.mine is True
    assert pq4.is_builtin_playlist is True

    pq5 = parse_query("play putaapu gang from jailer 2 in spotify")
    assert pq5.scope == "track"
    assert pq5.track == "putaapu gang"
    assert pq5.album == "jailer 2"


def test_tiers_auto_ask_reject_and_empty():
    pq = parse_query("Blinding Lights", artist="The Weeknd")
    cands = [
        {"title": "Blinding Lights", "artist": "The Weeknd", "popularity": 95, "is_playable": True, "uri": "spotify:track:1"},
        {"title": "Blinding Lights (Live)", "artist": "The Weeknd", "popularity": 40, "is_playable": True, "uri": "spotify:track:2"},
    ]
    d_auto = decide(cands, pq)
    assert d_auto.tier == "auto"
    assert d_auto.best["uri"] == "spotify:track:1"

    # Close tie -> ask
    tie_cands = [
        {"title": "One Name", "artist": "Artist A", "popularity": 60, "is_playable": True, "uri": "spotify:track:a"},
        {"title": "One Name", "artist": "Artist A", "popularity": 59, "is_playable": True, "uri": "spotify:track:b"},
    ]
    d_ask = decide(tie_cands, parse_query("One Name", artist="Artist A"))
    assert d_ask.tier == "ask"
    assert "Did you mean" in d_ask.spoken_prompt()

    # Low match -> reject
    bad_cands = [
        {"title": "Completely Unrelated Song", "artist": "Nobody", "popularity": 20, "is_playable": True, "uri": "spotify:track:x"},
    ]
    d_rej = decide(bad_cands, parse_query("Bohemian Rhapsody", artist="Queen"))
    assert d_rej.tier == "reject"

    # Empty -> reject
    d_empty = decide([], pq)
    assert d_empty.tier == "reject"
    assert d_empty.reason == "NOT_FOUND"


def test_noise_penalty_and_spoken_variant_bonus():
    studio = {"title": "Hotel California", "artist": "Eagles", "popularity": 95, "is_playable": True, "uri": "spotify:track:s"}
    live = {"title": "Hotel California - Live", "artist": "Eagles", "popularity": 60, "is_playable": True, "uri": "spotify:track:l"}

    # Without "live" in query, studio beats live
    pq_studio = parse_query("Hotel California", artist="Eagles")
    assert score_candidate(studio, pq_studio) > score_candidate(live, pq_studio)

    # With "live" in query, live gets spoken-variant bonus and beats studio
    pq_live = parse_query("Hotel California live", artist="Eagles")
    assert score_candidate(live, pq_live) > score_candidate(studio, pq_live)


def test_region_locked_promotion_and_all_unplayable():
    pq = parse_query("Beat It", artist="Michael Jackson")
    cands = [
        {"title": "Beat It", "artist": "Michael Jackson", "popularity": 99, "is_playable": False, "uri": "spotify:track:locked"},
        {"title": "Beat It - Single Version", "artist": "Michael Jackson", "popularity": 75, "is_playable": True, "uri": "spotify:track:ok"},
    ]
    d = decide(cands, pq)
    assert d.best is not None
    assert d.best["uri"] == "spotify:track:ok"

    all_locked = [
        {"title": "Beat It", "artist": "Michael Jackson", "popularity": 99, "is_playable": False, "uri": "spotify:track:locked"},
    ]
    d_locked = decide(all_locked, pq)
    assert d_locked.tier == "reject"
    assert d_locked.reason == "REGION_UNAVAILABLE"
    assert "region" in d_locked.spoken_prompt().lower()


def test_verify_track_match_agreement():
    assert verify_track_match("Michael Jackson - Beat It", "Beat It", "Beat It", "Michael Jackson") is True
    assert verify_track_match("Spotify Free", "Beat It", "Beat It", "Michael Jackson") is False
    assert verify_track_match("Other Artist - Random", "Beat It", "Beat It", "Michael Jackson") is False
