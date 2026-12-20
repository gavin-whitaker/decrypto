"""Unit tests for the Decrypto LAN multiplayer game engine."""

import json
import random
import time

import pytest

from mac_app.game import DecryptoGame, GameError


def make_game_with_4_players(clue_mode: str = "simultaneous"):
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(42))
    game.configure_lobby(clue_mode=clue_mode)
    p1 = game.join_player("Alice")
    p2 = game.join_player("Bob")
    p3 = game.join_player("Carol")
    p4 = game.join_player("Dave")
    game.assign_player_team(p1.id, 0)
    game.assign_player_team(p2.id, 0)
    game.assign_player_team(p3.id, 1)
    game.assign_player_team(p4.id, 1)
    return game, (p1, p2, p3, p4)


def lock_team_vote(game: DecryptoGame, voter_ids: list[str], target_team_id: int, code: list[str]) -> None:
    for slot, d in enumerate(code):
        game.update_vote_draft(voter_ids[0], target_team_id, slot, d)
    for vid in voter_ids:
        game.toggle_vote_agree(vid, target_team_id)


def lock_intercept(game: DecryptoGame, guessing_team_id: int, target_team_id: int, code: list[str]) -> None:
    lock_team_vote(game, game.eligible_voters(guessing_team_id, target_team_id), target_team_id, code)


def _assert_no_leaks(game: DecryptoGame, players: tuple) -> None:
    """Verify no payload leaks any other player's id, any token, or opposing keywords."""
    all_tokens = [p.token for p in players]
    all_ids = [p.id for p in players]

    host_json = json.dumps(game.serialize_for_host())
    for tok in all_tokens:
        assert tok not in host_json
    for pid in all_ids:
        assert pid not in host_json

    for p in players:
        p_json = json.dumps(game.serialize_for_player(p.id))
        for tok in all_tokens:
            assert tok not in p_json
        for other in players:
            if other.id != p.id:
                assert other.id not in p_json
        if game.phase != "game_over" and p.team_id is not None:
            opp_team = game.teams[1 - p.team_id]
            for word in opp_team.words:
                assert word not in p_json


def test_team_locking_after_start():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()
    assert game.phase == "giving_hints"
    assert game.round_num == 1
    assert game.clue_mode == "simultaneous"

    with pytest.raises(GameError, match="locked"):
        game.assign_player_team(p1.id, 1)

    with pytest.raises(GameError, match="reconfigure"):
        game.configure_lobby(vote_seconds=45)


def test_secret_isolation_between_teams_and_host():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()

    host_state = game.serialize_for_host()
    for t in host_state["teams"]:
        assert t["words"] is None
        assert t["revealed_code"] is None

    p1_state = game.serialize_for_player(p1.id)
    p2_state = game.serialize_for_player(p2.id)
    p3_state = game.serialize_for_player(p3.id)

    t0_words = set(p1_state["my_team"]["words"])
    t1_words = set(p3_state["my_team"]["words"])
    assert len(t0_words) == 4
    assert len(t1_words) == 4
    assert t0_words.isdisjoint(t1_words)

    assert p1_state["player"]["is_encryptor"] is True
    assert p1_state["my_team"]["my_code"] is not None
    assert p2_state["player"]["is_encryptor"] is False
    assert p2_state["my_team"]["my_code"] is None
    assert p1_state["player"]["encryptor_locked"] is True

    _assert_no_leaks(game, (p1, p2, p3, p4))


def test_start_game_requires_at_least_two_connected_players_per_team():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(1))

    # 3-5 teams rejected
    with pytest.raises(GameError, match="2 teams"):
        game.configure_lobby(num_teams=3)

    a = game.join_player("A")
    b = game.join_player("B")
    c = game.join_player("C")
    d = game.join_player("D")

    # 1v1 refused
    game.assign_player_team(a.id, 0)
    game.assign_player_team(b.id, 1)
    assert game.serialize_for_host()["lobby"]["can_start"] is False
    with pytest.raises(GameError, match="at least 2 players"):
        game.start_game()

    # 2v1 refused
    game.assign_player_team(c.id, 0)
    with pytest.raises(GameError, match="at least 2 players"):
        game.start_game()

    # 3v1 refused
    game.assign_player_team(d.id, 0)
    with pytest.raises(GameError, match="at least 2 players"):
        game.start_game()

    # 2v2 with a disconnected 2nd player refused
    game.assign_player_team(d.id, 1)
    game.set_connected(d.id, False)
    assert game.serialize_for_host()["lobby"]["can_start"] is False
    with pytest.raises(GameError, match="at least 2 players"):
        game.start_game()

    # Reconnect and assign back -> 2v2 starts
    game.set_connected(d.id, True)
    game.assign_player_team(d.id, 1)
    assert game.serialize_for_host()["lobby"]["can_start"] is True
    game.start_game()
    assert game.phase == "giving_hints"


def test_rematch_keeps_disconnected_players_but_rechecks_minimum():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()
    game.set_connected(p4.id, False)
    game.reset_to_lobby()

    assert game.players[p4.id].team_id == 1
    assert game.serialize_for_host()["lobby"]["can_start"] is False
    with pytest.raises(GameError, match="at least 2 players"):
        game.start_game()


def test_wavelength_consensus_resets_when_dial_moves():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(7))
    p1 = game.join_player("A")
    p2 = game.join_player("B")
    p3 = game.join_player("C")
    p4 = game.join_player("D")
    p5 = game.join_player("E")
    for p, tid in [(p1, 0), (p2, 0), (p3, 0), (p4, 1), (p5, 1)]:
        game.assign_player_team(p.id, tid)
    game.start_game()

    game.submit_hints(p1.id, ["h1", "h2", "h3"])
    game.submit_hints(p4.id, ["x1", "x2", "x3"])
    assert game.phase == "voting"

    t0_code = game.teams[0].current_code
    for slot, d in enumerate(t0_code):
        game.update_vote_draft(p2.id, 0, slot, d)

    game.toggle_vote_agree(p2.id, 0)
    s0 = game.vote_sessions[(0, 0)]
    assert s0.agreed_by == {p2.id}
    assert s0.locked is False

    # Fix 3: Encryptor p1 does NOT see Team 0's in-progress draft or vote counts
    p1_vote_state = game.serialize_for_player(p1.id)
    assert all(not v["is_own_team"] for v in p1_vote_state["my_votes"])
    own_prog = [vp for vp in p1_vote_state["vote_progress"] if vp["is_own_team"]]
    assert own_prog and "agreed_count" not in own_prog[0]
    assert json.dumps(t0_code) not in json.dumps(p1_vote_state["my_votes"])

    alt_digit = [d for d in ("1", "2", "3", "4") if d != t0_code[0]][0]
    game.update_vote_draft(p3.id, 0, 0, alt_digit)
    assert s0.agreed_by == set()
    assert s0.locked is False

    for slot, d in enumerate(t0_code):
        game.update_vote_draft(p3.id, 0, slot, d)
    game.toggle_vote_agree(p2.id, 0)
    game.toggle_vote_agree(p3.id, 0)
    assert s0.locked is True
    # Round 1: the opposing team must also guess this code before the reveal
    assert (1, 0) in game.vote_sessions
    assert game.phase == "voting"
    lock_intercept(game, 1, 0, t0_code)
    assert game.phase == "turn_reveal"
    assert game.active_team_idx == 0
    assert game.teams[0].miscommunications == 0
    assert game.teams[1].interceptions == 0  # round-1 interceptions never score
    reveal_p5 = game.serialize_for_player(p5.id)["reveal"]
    assert reveal_p5["intercepts"][0]["practice"] is True
    assert reveal_p5["intercepts"][0]["correct"] is True
    assert reveal_p5["personal"]["kind"] == "practice_hit"
    assert game.serialize_for_player(p2.id)["reveal"]["personal"]["kind"] == "decrypt_hit"
    assert game.serialize_for_host()["teams"][1]["current_hints"] is None

    game.advance_next()
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    assert game.serialize_for_host()["teams"][1]["current_hints"] == ["x1", "x2", "x3"]

    wrong_code = list(reversed(game.teams[1].current_code))
    for slot, d in enumerate(wrong_code):
        game.update_vote_draft(p5.id, 1, slot, d)
    game.toggle_vote_agree(p5.id, 1)
    assert game.phase == "voting"
    lock_intercept(game, 0, 1, game.teams[1].current_code)

    assert game.phase == "turn_reveal"
    assert game.teams[0].interceptions == 0
    assert game.teams[0].miscommunications == 0
    assert game.teams[1].miscommunications == 1


def test_round_2_interception_and_timer_expiration():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.configure_lobby(vote_seconds=30, win_interceptions=3, lose_miscommunications=3)
    game.start_game()

    game.submit_hints(p1.id, ["a", "b", "c"])
    game.submit_hints(p3.id, ["d", "e", "f"])
    game.force_reveal_round()
    assert game.phase == "turn_reveal"
    game.advance_next()
    game.force_reveal_round()
    assert game.phase == "turn_reveal"

    game.advance_next()
    assert game.phase == "round_standings"
    assert game.serialize_for_host()["active_team"] is None
    game.advance_next()
    assert game.round_num == 2
    assert game.phase == "giving_hints"

    assert game.teams[0].encryptor_id == p2.id
    assert game.teams[1].encryptor_id == p4.id

    game.submit_hints(p2.id, ["g", "h", "i"])
    game.submit_hints(p4.id, ["j", "k", "l"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0

    game.force_reveal_round()
    game.advance_next()
    assert game.active_team_idx == 1
    assert (0, 1) in game.vote_sessions
    t1_code = game.teams[1].current_code
    lock_team_vote(game, [p1.id, p2.id], 1, t1_code)
    assert game.vote_sessions[(0, 1)].locked is True

    expired = game.check_timer_expired(now=time.time() + 100)
    assert expired is True
    assert game.phase == "turn_reveal"
    assert game.teams[0].interceptions == 1
    assert game.serialize_for_host()["status"]["game_over"] is False


def test_team_chat_isolation_and_encryptor_chat_during_opponent_turn():
    game, (p1, p2, p3, p4) = make_game_with_4_players(clue_mode="simultaneous")
    game.start_game()

    # In giving_hints (simultaneous), encryptors p1 and p3 are locked
    assert game.encryptor_locked(p1.id) is True
    assert game.encryptor_locked(p3.id) is True
    with pytest.raises(GameError, match="silent"):
        game.send_team_chat(p1.id, "hint")

    # Non-encryptor teammate p2 can chat; chat is isolated to Team 0
    game.send_team_chat(p2.id, "Lock it in!", kind="quick")
    assert len(game.serialize_for_player(p2.id)["my_team"]["chat"]) == 1
    assert game.serialize_for_player(p3.id)["my_team"]["chat"] == []
    assert "chat" not in game.serialize_for_host()["teams"][0]
    # Chat messages never expose internal player_id
    assert "player_id" not in game.serialize_for_player(p2.id)["my_team"]["chat"][0]

    game.submit_hints(p1.id, ["a", "b", "c"])
    game.submit_hints(p3.id, ["d", "e", "f"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0

    # Team 0 is decoding -> Team 0 encryptor p1 is LOCKED, but Team 1 encryptor p3 is UNLOCKED!
    assert game.encryptor_locked(p1.id) is True
    assert game.encryptor_locked(p3.id) is False
    with pytest.raises(GameError, match="silent"):
        game.send_team_chat(p1.id, "nope")
    game.send_team_chat(p3.id, "Watching Team 0!")  # allowed during opponent's turn!

    lock_team_vote(game, [p2.id], 0, game.teams[0].current_code)
    lock_intercept(game, 1, 0, game.teams[0].current_code)
    assert game.phase == "turn_reveal"
    assert game.encryptor_locked(p1.id) is False
    game.send_team_chat(p1.id, "Nice job!")

    game.advance_next()
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    # Now Team 1 is decoding -> p3 is LOCKED, p1 is UNLOCKED!
    assert game.encryptor_locked(p3.id) is True
    assert game.encryptor_locked(p1.id) is False
    game.send_team_chat(p1.id, "Let's discuss!")


def test_sequential_clue_mode_order():
    game, (p1, p2, p3, p4) = make_game_with_4_players(clue_mode="sequential")
    game.start_game()
    assert game.clue_mode == "sequential"
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 0

    with pytest.raises(GameError, match="not your team's turn"):
        game.submit_hints(p3.id, ["no", "way", "jose"])

    game.submit_hints(p1.id, ["a", "b", "c"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0
    assert game.teams[1].current_hints is None
    _assert_no_leaks(game, (p1, p2, p3, p4))

    lock_team_vote(game, [p2.id], 0, game.teams[0].current_code)
    lock_intercept(game, 1, 0, list(reversed(game.teams[0].current_code)))
    assert game.phase == "turn_reveal"
    reveal = game.serialize_for_player(p2.id)["reveal"]
    assert reveal["code"] == "".join(game.teams[0].current_code)
    assert reveal["own_guess"]["correct"] is True
    assert reveal["personal"]["kind"] == "decrypt_hit"
    _assert_no_leaks(game, (p1, p2, p3, p4))

    game.advance_next()
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 1

    game.submit_hints(p3.id, ["d", "e", "f"])
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    lock_team_vote(game, [p4.id], 1, game.teams[1].current_code)
    lock_intercept(game, 0, 1, list(reversed(game.teams[1].current_code)))
    assert game.phase == "turn_reveal"
    game.advance_next()
    game.advance_next()
    assert game.round_num == 2
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 0


def test_no_reused_clues_and_length_limit():
    game, (p1, p2, p3, p4) = make_game_with_4_players(clue_mode="simultaneous")
    game.start_game()

    # Duplicate inside same set
    with pytest.raises(GameError, match="different"):
        game.submit_hints(p1.id, ["same", "  SAME ", "other"])

    # Over 40 chars rejected (not silently truncated)
    with pytest.raises(GameError, match="40 characters"):
        game.submit_hints(p1.id, ["x" * 41, "b", "c"])

    game.submit_hints(p1.id, ["Ocean", "Forest", "Rocket"])
    game.submit_hints(p3.id, ["Apple", "Banana", "Cherry"])
    lock_team_vote(game, [p2.id], 0, game.teams[0].current_code)
    lock_intercept(game, 1, 0, game.teams[0].current_code)
    game.advance_next()
    lock_team_vote(game, [p4.id], 1, game.teams[1].current_code)
    lock_intercept(game, 0, 1, game.teams[1].current_code)
    game.advance_next()
    game.advance_next()
    assert game.round_num == 2

    # Reusing a clue from Round 1 (case/whitespace insensitive) must fail for Team 0
    with pytest.raises(GameError, match="already used"):
        game.submit_hints(p2.id, ["  ocean ", "River", "Comet"])

    # Different team MAY use a word Team 0 used (rule is per team)
    game.submit_hints(p4.id, ["ocean", "mango", "peach"])
    game.submit_hints(p2.id, ["River", "Comet", "Desert"])
    assert game.phase == "voting"


def test_duplicate_names_and_token_reconnect():
    game, (p1, p2, p3, p4) = make_game_with_4_players()

    # Duplicate name (case-insensitive, trimmed) rejected
    with pytest.raises(GameError, match="in use by a connected player"):
        game.join_player("  alice ")

    # Calling join_player with victim's id and NO token creates a new player (if name distinct)
    # and never attaches to or renames p1
    intruder = game.join_player("Mallory", player_id=p1.id, token=None)
    assert intruder.id != p1.id
    assert game.players[p1.id].name == "Alice"

    game.start_game()
    # Mid-game hijack attempt with victim id and wrong token is refused
    with pytest.raises(GameError, match="already in progress"):
        game.join_player("Hijack", player_id=p1.id, token="wrong-token")
    assert game.players[p1.id].name == "Alice"

    # Legitimate reconnect with valid token restores same player, encryptor role, and code
    code_before = game.serialize_for_player(p1.id)["my_team"]["my_code"]
    reconnected = game.join_player("Alice", player_id=p1.id, token=p1.token)
    assert reconnected.id == p1.id
    assert game.serialize_for_player(p1.id)["player"]["is_encryptor"] is True
    assert game.serialize_for_player(p1.id)["my_team"]["my_code"] == code_before


def test_only_host_sets_code_giver_before_clues():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()
    assert game.teams[0].encryptor_id == p1.id
    assert not hasattr(game, "take_encryptor")

    game.set_encryptor(p2.public_id)
    assert game.teams[0].encryptor_id == p2.id
    host_team0 = next(t for t in game.serialize_for_host()["teams"] if t["id"] == 0)
    assert [m["is_encryptor"] for m in host_team0["players"]] == [False, True]
    assert game.serialize_for_player(p2.id)["player"]["is_encryptor"] is True
    assert game.serialize_for_player(p1.id)["my_team"].get("my_code") is None

    game.submit_hints(p2.id, ["a", "b", "c"])
    with pytest.raises(GameError, match="already submitted"):
        game.set_encryptor(p1.public_id)


def test_offline_players_keep_their_team_through_start_and_rematch():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    extra = game.join_player("Eve")
    game.assign_player_team(extra.id, 0)
    game.set_connected(extra.id, False)
    game.start_game()
    assert game.players[extra.id].team_id == 0
    assert game.teams[0].encryptor_id != extra.id

    game.set_connected(extra.id, True)
    assert game.serialize_for_player(extra.id)["my_team"]["words"] == game.teams[0].words

    game.set_connected(extra.id, False)
    game.reset_to_lobby()
    assert game.players[extra.id].team_id == 0
    game.randomize_teams()
    assert game.players[extra.id].team_id is not None


def test_offline_player_reclaims_seat_by_name_mid_game():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()
    old_token = p2.token
    code_team = game.teams[0].current_code

    # Bob's phone drops and comes back without saved credentials
    game.set_connected(p2.id, False)
    back = game.join_player(" bob ")
    assert back.id == p2.id
    assert back.team_id == 0
    assert back.token != old_token
    assert game.players[p2.id].connected is True
    assert game.verify_player_token(p2.id, old_token) is False
    assert game.serialize_for_player(p2.id)["my_team"]["words"] == game.teams[0].words
    assert game.teams[0].current_code == code_team

    # A connected player's seat can never be taken by name
    with pytest.raises(GameError, match="in use by a connected player"):
        game.join_player("Carol")
    # Unknown names are still refused mid-game
    with pytest.raises(GameError, match="already in progress"):
        game.join_player("Mallory")


def test_disconnected_voter_pauses_and_no_penalty_on_force_or_kick():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.configure_lobby(vote_seconds=60)
    game.start_game()

    game.submit_hints(p1.id, ["a1", "b1", "c1"])
    game.submit_hints(p3.id, ["d1", "e1", "f1"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0

    # Sole eligible voter for Team 0 (p2) disconnects mid-vote
    game.set_connected(p2.id, False)
    host_state = game.serialize_for_host()
    assert host_state["timer"]["paused"] is True
    assert host_state["timer"]["paused_by_disconnect"] is True
    assert len(host_state["waiting_for_players"]) == 1
    assert host_state["waiting_for_players"][0]["missing_players"] == ["Bob"]

    # Force Reveal resolves as no_attempt with ZERO miscommunications!
    game.force_reveal_round()
    assert game.phase == "turn_reveal"
    assert game.teams[0].miscommunications == 0
    assert game.serialize_for_host()["reveal"]["own_guess"]["no_attempt"] is True

    # Team 1's turn: sole voter p4 disconnects, host kicks p4 -> resolves with NO miscommunication!
    game.advance_next()
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    lock_intercept(game, 0, 1, game.teams[1].current_code)
    game.set_connected(p4.id, False)
    assert len(game.serialize_for_host()["waiting_for_players"]) == 1
    game.kick_player(p4.public_id)
    assert game.phase == "turn_reveal"
    assert game.teams[1].miscommunications == 0
    assert game.serialize_for_host()["reveal"]["own_guess"]["no_attempt"] is True


def test_disconnected_voter_with_other_teammates_uses_connected_consensus():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(12))
    p1 = game.join_player("A")
    p2 = game.join_player("B")
    p3 = game.join_player("C")
    p4 = game.join_player("D")
    p5 = game.join_player("E")
    for p, tid in [(p1, 0), (p2, 0), (p3, 0), (p4, 1), (p5, 1)]:
        game.assign_player_team(p.id, tid)
    game.start_game()
    game.submit_hints(p1.id, ["a", "b", "c"])
    game.submit_hints(p4.id, ["d", "e", "f"])

    # p2 agrees, then p3 disconnects -> p2 is sole connected voter -> auto-locks immediately!
    t0_code = game.teams[0].current_code
    lock_intercept(game, 1, 0, t0_code)
    for slot, d in enumerate(t0_code):
        game.update_vote_draft(p2.id, 0, slot, d)
    game.toggle_vote_agree(p2.id, 0)
    assert game.phase == "voting"
    game.set_connected(p3.id, False)
    assert game.phase == "turn_reveal"
    assert game.teams[0].miscommunications == 0


def test_tiebreaker_hides_words_on_host_until_all_submitted_or_force_revealed():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.configure_lobby(win_interceptions=1, lose_miscommunications=1)
    game.start_game()

    game.submit_hints(p1.id, ["a1", "b1", "c1"])
    game.submit_hints(p3.id, ["d1", "e1", "f1"])
    # Both teams miscommunicate on connected voters -> tiebreaker
    wrong0 = list(reversed(game.teams[0].current_code))
    lock_team_vote(game, [p2.id], 0, wrong0)
    lock_intercept(game, 1, 0, wrong0)
    game.advance_next()
    wrong1 = list(reversed(game.teams[1].current_code))
    lock_team_vote(game, [p4.id], 1, wrong1)
    lock_intercept(game, 0, 1, wrong1)
    game.advance_next()

    assert game.phase == "tiebreaker"
    _assert_no_leaks(game, (p1, p2, p3, p4))

    # Only Team 0 submits tiebreak guess (with real words)
    t1_words = list(game.teams[1].words)
    game.submit_tiebreak_guess(p1.id, 1, t1_words)

    # Fix 2: Host payload MUST NOT contain any team's real keywords yet!
    host_state = game.serialize_for_host()
    host_json = json.dumps(host_state)
    for t in game.teams:
        for w in t.words:
            assert w not in host_json
    assert all(t["words"] is None for t in host_state["teams"])
    assert all(g["target_words"] is None for g in host_state["tiebreak"]["guesses"])

    # Verify Team 1 cannot see Team 0's real words, and Team 0 gets no target_words or scoring yet
    p1_tb = game.serialize_for_player(p1.id)
    assert all(g["target_words"] is None and g["correct_count"] is None for g in p1_tb["tiebreak"]["guesses"])
    p3_json = json.dumps(game.serialize_for_player(p3.id))
    for w in game.teams[0].words:
        assert w not in p3_json
    for other in (p1, p2, p4):
        assert other.id not in p3_json
    for rec in (p1, p2, p3, p4):
        assert rec.token not in p3_json

    # Once Team 1 also submits, host sees real words and can judge/finalize
    game.submit_tiebreak_guess(p3.id, 0, ["WRONG1", "WRONG2", "WRONG3", "WRONG4"])
    host_after = game.serialize_for_host()
    assert host_after["tiebreak"]["all_submitted"] is True
    assert host_after["teams"][0]["words"] == game.teams[0].words

    game.set_tiebreak_override(0, 1, 0, True)
    game.finalize_tiebreak()
    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[0].name]
    assert game.result["reason"] == "tiebreaker"


def test_full_4v4_interception_win_and_round_8_tiebreak():
    # 4v4 game to interception win (win_interceptions=2)
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(101))
    game.configure_lobby(win_interceptions=2, lose_miscommunications=2)
    players = [game.join_player(f"P{i}") for i in range(8)]
    for i, p in enumerate(players):
        game.assign_player_team(p.id, i % 2)
    game.start_game()
    assert len(game.team_players(0)) == 4
    assert len(game.team_players(1)) == 4

    for r in range(1, 4):
        enc0 = game.teams[0].encryptor_id
        enc1 = game.teams[1].encryptor_id
        game.submit_hints(enc0, [f"t0r{r}a", f"t0r{r}b", f"t0r{r}c"])
        game.submit_hints(enc1, [f"t1r{r}a", f"t1r{r}b", f"t1r{r}c"])

        # Team 0 turn
        t0_voters = game.eligible_voters(0, 0)
        lock_team_vote(game, t0_voters, 0, game.teams[0].current_code)
        t1_int = game.eligible_voters(1, 0)
        lock_team_vote(game, t1_int, 0, list(reversed(game.teams[0].current_code)))
        assert game.phase == "turn_reveal"
        game.advance_next()

        # Team 1 turn: Team 0 intercepts correctly in rounds 2 and 3
        t1_voters = game.eligible_voters(1, 1)
        lock_team_vote(game, t1_voters, 1, game.teams[1].current_code)
        t0_int = game.eligible_voters(0, 1)
        lock_team_vote(game, t0_int, 1, game.teams[1].current_code)
        assert game.phase == "turn_reveal"
        game.advance_next()
        assert game.teams[0].interceptions == r - 1
        if game.phase == "round_standings":
            game.advance_next()

    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[0].name]

    # Separate 2v2 game through 8 rounds -> round-cap tiebreaker
    game2, (q1, q2, q3, q4) = make_game_with_4_players()
    game2.configure_lobby(win_interceptions=10, lose_miscommunications=10)
    game2.start_game()
    for r in range(1, 9):
        enc0 = game2.teams[0].encryptor_id
        enc1 = game2.teams[1].encryptor_id
        game2.submit_hints(enc0, [f"a{r}1", f"a{r}2", f"a{r}3"])
        game2.submit_hints(enc1, [f"b{r}1", f"b{r}2", f"b{r}3"])

        lock_team_vote(game2, game2.eligible_voters(0, 0), 0, game2.teams[0].current_code)
        if game2.phase == "voting":
            game2.force_reveal_round()
        game2.advance_next()

        lock_team_vote(game2, game2.eligible_voters(1, 1), 1, game2.teams[1].current_code)
        if game2.phase == "voting":
            game2.force_reveal_round()
        game2.advance_next()
        if game2.phase == "round_standings":
            game2.advance_next()

    assert game2.round_num == 8
    assert game2.phase == "tiebreaker"
    assert game2.tiebreak["reason"] == "round_cap"

    # Host force-reveal in tiebreaker uncovers words and allows finalizing even if a team did not submit
    game2.submit_tiebreak_guess(q1.id, 1, list(game2.teams[1].words))
    assert game2.serialize_for_host()["teams"][0]["words"] is None
    game2.force_reveal_round()
    assert game2.serialize_for_host()["teams"][0]["words"] == game2.teams[0].words
    game2.finalize_tiebreak()
    assert game2.phase == "game_over"
    assert game2.result["winners"] == [game2.teams[0].name]


def test_2v2_miscommunication_loss():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.configure_lobby(win_interceptions=2, lose_miscommunications=2)
    game.start_game()

    for r in range(1, 3):
        enc0 = game.teams[0].encryptor_id
        enc1 = game.teams[1].encryptor_id
        game.submit_hints(enc0, [f"m0r{r}a", f"m0r{r}b", f"m0r{r}c"])
        game.submit_hints(enc1, [f"m1r{r}a", f"m1r{r}b", f"m1r{r}c"])

        # Team 0 gets wrong code both rounds -> 2 miscommunications -> loses at end of Round 2
        wrong0 = list(reversed(game.teams[0].current_code))
        lock_team_vote(game, game.eligible_voters(0, 0), 0, wrong0)
        lock_team_vote(game, game.eligible_voters(1, 0), 0, wrong0)
        assert game.phase == "turn_reveal"
        # Mid-round game_over must remain False even after hitting 2 miscommunications!
        assert game.serialize_for_host()["status"]["game_over"] is False
        game.advance_next()

        # Team 1 decrypts correctly both rounds
        lock_team_vote(game, game.eligible_voters(1, 1), 1, game.teams[1].current_code)
        lock_team_vote(game, game.eligible_voters(0, 1), 1, list(reversed(game.teams[1].current_code)))
        assert game.phase == "turn_reveal"
        game.advance_next()
        if game.phase == "round_standings":
            game.advance_next()

    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[1].name]
    assert game.result["losers"] == [game.teams[0].name]


def test_reveal_auto_advances_to_next_team_then_next_round():
    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.start_game()
    game.submit_hints(p1.id, ["a", "b", "c"])
    game.submit_hints(p3.id, ["d", "e", "f"])
    game.force_reveal_round()
    assert game.phase == "turn_reveal"
    assert game.serialize_for_player(p2.id)["timer"]["auto_advance_in"] == 10

    now = time.time()
    assert game.check_auto_advance(now=now + 9) is False
    assert game.phase == "turn_reveal"
    assert game.check_auto_advance(now=now + 11) is True
    assert game.phase == "voting" and game.active_team_idx == 1
    assert game.auto_advance_at is None

    game.force_reveal_round()
    assert game.check_auto_advance(now=time.time() + 11) is True
    assert game.phase == "round_standings" and game.round_num == 1
    assert game.serialize_for_player(p2.id)["timer"]["auto_advance_in"] == 10
    assert game.serialize_for_player(p1.id)["my_team"]["my_code"] is None
    assert game.check_auto_advance(now=time.time() + 11) is True
    assert game.round_num == 2 and game.phase == "giving_hints"


def test_tiebreak_forgiving_match_and_auto_finalize():
    from mac_app.game import _tiebreak_word_matches

    assert _tiebreak_word_matches("  Rockets ", "rocket")
    assert _tiebreak_word_matches("Opertion", "OPERATION")
    assert _tiebreak_word_matches("ice-cream", "Ice Cream")
    assert not _tiebreak_word_matches("cat", "car")
    assert not _tiebreak_word_matches("music", "place")

    game, (p1, p2, p3, p4) = make_game_with_4_players()
    game.configure_lobby(win_interceptions=1, lose_miscommunications=1)
    game.start_game()
    game.submit_hints(p1.id, ["a1", "b1", "c1"])
    game.submit_hints(p3.id, ["d1", "e1", "f1"])
    wrong0 = list(reversed(game.teams[0].current_code))
    lock_team_vote(game, [p2.id], 0, wrong0)
    lock_intercept(game, 1, 0, wrong0)
    game.advance_next()
    wrong1 = list(reversed(game.teams[1].current_code))
    lock_team_vote(game, [p4.id], 1, wrong1)
    lock_intercept(game, 0, 1, wrong1)
    game.advance_next()
    assert game.phase == "tiebreaker"

    t1 = game.teams[1].words
    game.submit_tiebreak_guess(p1.id, 1, [t1[0].lower() + "s", t1[1], "nope", "nada"])
    assert game.auto_advance_at is None
    game.submit_tiebreak_guess(p3.id, 0, ["x", "y", "z", "w"])
    assert game.auto_advance_at is not None
    assert game.check_auto_advance(now=time.time() + 11) is True
    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[0].name]
