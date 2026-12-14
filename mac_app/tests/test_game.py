"""Unit tests for the Decrypto LAN multiplayer game engine."""

import random
import time

import pytest

from mac_app.game import DecryptoGame


def make_game_with_4_players(clue_mode: str = "simultaneous"):
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(42))
    game.configure_lobby(clue_mode=clue_mode)
    p1 = game.join_player("Alice", "p1")
    p2 = game.join_player("Bob", "p2")
    p3 = game.join_player("Carol", "p3")
    p4 = game.join_player("Dave", "p4")
    game.assign_player_team(p1.id, 0)
    game.assign_player_team(p2.id, 0)
    game.assign_player_team(p3.id, 1)
    game.assign_player_team(p4.id, 1)
    return game


def lock_own_team_correct(game, voter_id: str, team_id: int) -> None:
    code = game.teams[team_id].current_code
    for slot, d in enumerate(code):
        game.update_vote_draft(voter_id, team_id, slot, d)
    game.toggle_vote_agree(voter_id, team_id)


def test_team_locking_after_start():
    game = make_game_with_4_players()
    game.start_game()
    assert game.phase == "giving_hints"
    assert game.round_num == 1

    with pytest.raises(ValueError, match="locked"):
        game.assign_player_team("p1", 1)

    with pytest.raises(ValueError, match="reconfigure"):
        game.configure_lobby(num_teams=3)


def test_secret_isolation_between_teams_and_host():
    game = make_game_with_4_players()
    game.start_game()

    host_state = game.serialize_for_host()
    for t in host_state["teams"]:
        assert t["words"] is None
        assert t["revealed_code"] is None

    p1_state = game.serialize_for_player("p1")
    p2_state = game.serialize_for_player("p2")
    p3_state = game.serialize_for_player("p3")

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


def test_wavelength_consensus_resets_when_dial_moves():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(7))
    game.configure_lobby(clue_mode="simultaneous")
    for pid, name, tid in [("p1", "A", 0), ("p2", "B", 0), ("p3", "C", 0), ("p4", "D", 1), ("p5", "E", 1)]:
        game.join_player(name, pid)
        game.assign_player_team(pid, tid)
    game.start_game()

    game.submit_hints("p1", ["h1", "h2", "h3"])
    game.submit_hints("p4", ["x1", "x2", "x3"])
    assert game.phase == "voting"

    t0_code = game.teams[0].current_code
    for slot, d in enumerate(t0_code):
        game.update_vote_draft("p2", 0, slot, d)

    game.toggle_vote_agree("p2", 0)
    s0 = game.vote_sessions[(0, 0)]
    assert s0.agreed_by == {"p2"}
    assert s0.locked is False

    alt_digit = [d for d in ("1", "2", "3", "4") if d != t0_code[0]][0]
    game.update_vote_draft("p3", 0, 0, alt_digit)
    assert s0.agreed_by == set()
    assert s0.locked is False

    for slot, d in enumerate(t0_code):
        game.update_vote_draft("p3", 0, slot, d)
    game.toggle_vote_agree("p2", 0)
    game.toggle_vote_agree("p3", 0)
    assert s0.locked is True
    assert game.phase == "turn_reveal"
    assert game.active_team_idx == 0
    assert game.teams[0].miscommunications == 0
    assert game.serialize_for_host()["teams"][1]["current_hints"] is None

    game.advance_next()
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    assert game.serialize_for_host()["teams"][1]["current_hints"] == ["x1", "x2", "x3"]

    wrong_code = list(reversed(game.teams[1].current_code))
    for slot, d in enumerate(wrong_code):
        game.update_vote_draft("p5", 1, slot, d)
    game.toggle_vote_agree("p5", 1)

    assert game.phase == "turn_reveal"
    assert game.teams[0].miscommunications == 0
    assert game.teams[1].miscommunications == 1


def test_round_2_interception_and_timer_expiration():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.configure_lobby(vote_seconds=30, win_interceptions=3, lose_miscommunications=3, clue_mode="simultaneous")
    game.start_game()

    game.submit_hints("p1", ["a", "b", "c"])
    game.submit_hints("p3", ["d", "e", "f"])
    game.force_reveal_round()
    assert game.phase == "turn_reveal"
    game.advance_next()
    game.force_reveal_round()
    assert game.phase == "turn_reveal"

    game.advance_next()
    assert game.round_num == 2
    assert game.phase == "giving_hints"

    assert game.teams[0].encryptor_id == "p2"
    assert game.teams[1].encryptor_id == "p4"

    game.submit_hints("p2", ["g", "h", "i"])
    game.submit_hints("p4", ["j", "k", "l"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0

    game.force_reveal_round()
    game.advance_next()
    assert game.active_team_idx == 1
    assert (0, 1) in game.vote_sessions
    t1_code = game.teams[1].current_code
    for slot, d in enumerate(t1_code):
        game.update_vote_draft("p1", 1, slot, d)
    game.toggle_vote_agree("p1", 1)
    game.toggle_vote_agree("p2", 1)
    assert game.vote_sessions[(0, 1)].locked is True

    expired = game.check_timer_expired(now=time.time() + 100)
    assert expired is True
    assert game.phase == "turn_reveal"
    assert game.teams[0].interceptions == 1
    assert game.serialize_for_host()["status"]["game_over"] is False


def test_five_teams_and_team_chat_isolation():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words, rng=random.Random(99))
    game.configure_lobby(num_teams=5, clue_mode="simultaneous")
    for i in range(5):
        p = game.join_player(f"P{i}", f"p{i}")
        game.assign_player_team(p.id, i)
    game.start_game()
    assert len(game.teams) == 5

    # Solo encryptors on each team are locked until their reveal — use a non-encryptor teammate
    # by adding a second player on team 0 after start isn't allowed; chat from locked encryptor fails.
    with pytest.raises(ValueError, match="silent"):
        game.send_team_chat("p0", "Lock it in!", kind="quick")

    # Force-reveal team 0 so p0 is unlocked, then chat works
    game.force_reveal_round()  # skip team 0 clues -> voting
    game.force_reveal_round()  # lock votes -> reveal
    assert game.teams[0].turn_revealed is True
    game.send_team_chat("p0", "Lock it in!", kind="quick")
    p0_state = game.serialize_for_player("p0")
    p1_state = game.serialize_for_player("p1")
    host_state = game.serialize_for_host()

    assert len(p0_state["my_team"]["chat"]) == 1
    assert p0_state["my_team"]["chat"][0]["text"] == "Lock it in!"
    assert p1_state["my_team"]["chat"] == []
    assert "chat" not in host_state["teams"][0]


def test_sequential_clue_mode_order():
    game = make_game_with_4_players(clue_mode="sequential")
    game.start_game()
    assert game.clue_mode == "sequential"
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 0

    with pytest.raises(ValueError, match="not your team's turn"):
        game.submit_hints("p3", ["no", "no", "no"])

    game.submit_hints("p1", ["a", "b", "c"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0
    assert game.teams[1].current_hints is None

    lock_own_team_correct(game, "p2", 0)
    assert game.phase == "turn_reveal"
    reveal = game.serialize_for_player("p2")["reveal"]
    assert reveal["code"] == "".join(game.teams[0].current_code)
    assert reveal["own_guess"]["correct"] is True
    assert reveal["personal"]["kind"] == "decrypt_hit"

    game.advance_next()
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 1

    game.submit_hints("p3", ["d", "e", "f"])
    assert game.phase == "voting"
    assert game.active_team_idx == 1
    lock_own_team_correct(game, "p4", 1)
    assert game.phase == "turn_reveal"
    game.advance_next()
    assert game.round_num == 2
    assert game.phase == "giving_hints"
    assert game.active_team_idx == 0


def test_simultaneous_still_reveals_in_team_order():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.start_game()
    game.submit_hints("p1", ["a", "b", "c"])
    assert game.phase == "giving_hints"
    game.submit_hints("p3", ["d", "e", "f"])
    assert game.phase == "voting"
    assert game.active_team_idx == 0
    assert game.serialize_for_host()["teams"][1]["current_hints"] is None


def test_encryptor_lockout_until_own_reveal():
    game = make_game_with_4_players(clue_mode="sequential")
    game.start_game()
    assert game.encryptor_locked("p1") is True
    assert game.encryptor_locked("p2") is False

    with pytest.raises(ValueError, match="silent"):
        game.send_team_chat("p1", "hi")
    with pytest.raises(ValueError, match="silent"):
        game.update_team_notes("p1", "notes")

    game.send_team_chat("p2", "ok")
    game.submit_hints("p1", ["a", "b", "c"])
    assert game.encryptor_locked("p1") is True
    lock_own_team_correct(game, "p2", 0)
    assert game.phase == "turn_reveal"
    assert game.encryptor_locked("p1") is False
    game.send_team_chat("p1", "now ok")
    assert game.serialize_for_player("p1")["player"]["encryptor_locked"] is False


def test_game_does_not_end_mid_round():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.configure_lobby(win_interceptions=1, lose_miscommunications=1, clue_mode="simultaneous")
    game.start_game()

    # Round 1: force both teams to miscommunicate
    game.submit_hints("p1", ["a", "b", "c"])
    game.submit_hints("p3", ["d", "e", "f"])
    game.force_reveal_round()
    assert game.teams[0].miscommunications == 1
    assert game.serialize_for_host()["status"]["game_over"] is False
    assert game.phase == "turn_reveal"

    game.advance_next()
    game.force_reveal_round()
    assert game.teams[1].miscommunications == 1
    assert game.phase == "turn_reveal"
    assert game.serialize_for_host()["status"]["game_over"] is False

    # End of round should resolve (both lost -> score tiebreak / tiebreaker)
    game.advance_next()
    assert game.phase in ("tiebreaker", "game_over")
    if game.phase == "game_over":
        assert game.result is not None


def test_end_of_round_single_winner():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.configure_lobby(win_interceptions=1, lose_miscommunications=5, clue_mode="simultaneous")
    game.start_game()

    # Finish round 1 with no scoring
    game.submit_hints("p1", ["a", "b", "c"])
    game.submit_hints("p3", ["d", "e", "f"])
    lock_own_team_correct(game, "p2", 0)
    game.advance_next()
    lock_own_team_correct(game, "p4", 1)
    game.advance_next()
    assert game.round_num == 2

    # Round 2: Team 0 intercepts Team 1
    game.submit_hints("p2", ["g", "h", "i"])
    game.submit_hints("p4", ["j", "k", "l"])
    # Team 0 turn: correct decrypt, no intercept opportunity needed
    lock_own_team_correct(game, "p1", 0)
    # Also need team 1 intercept session locked
    if (1, 0) in game.vote_sessions and not game.vote_sessions[(1, 0)].locked:
        wrong = list(reversed(game.teams[0].current_code))
        for slot, d in enumerate(wrong):
            game.update_vote_draft("p3", 0, slot, d)
        game.toggle_vote_agree("p3", 0)
        game.toggle_vote_agree("p4", 0)
    if game.phase == "voting":
        game.force_reveal_round()
    game.advance_next()

    # Team 1 turn: Team 0 intercepts correctly
    t1_code = game.teams[1].current_code
    for slot, d in enumerate(t1_code):
        game.update_vote_draft("p1", 1, slot, d)
    game.toggle_vote_agree("p1", 1)
    game.toggle_vote_agree("p2", 1)
    # Team 1 own decrypt
    for slot, d in enumerate(t1_code):
        game.update_vote_draft("p3", 1, slot, d)
    game.toggle_vote_agree("p3", 1)
    assert game.phase == "turn_reveal"
    assert game.teams[0].interceptions == 1
    assert game.serialize_for_host()["status"]["game_over"] is False

    game.advance_next()
    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[0].name]


def test_tiebreaker_resolution():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.configure_lobby(win_interceptions=1, lose_miscommunications=1, clue_mode="simultaneous")
    game.start_game()

    # Both teams miscommunicate in round 1 → both hit lose threshold → score tie (0-1 each) → word tiebreak
    game.submit_hints("p1", ["a", "b", "c"])
    game.submit_hints("p3", ["d", "e", "f"])
    game.force_reveal_round()
    game.advance_next()
    game.force_reveal_round()
    game.advance_next()

    assert game.phase == "tiebreaker"
    assert set(game.tiebreak["tied_team_ids"]) == {0, 1}

    t0_words = list(game.teams[0].words)
    t1_words = list(game.teams[1].words)
    # Team 0 guesses all of Team 1 correctly; Team 1 guesses none correctly
    game.submit_tiebreak_guess("p1", 1, t1_words)
    game.submit_tiebreak_guess("p3", 0, ["WRONG1", "WRONG2", "WRONG3", "WRONG4"])
    assert game.tiebreak["all_submitted"] is True

    game.set_tiebreak_override(0, 1, 0, True)
    game.finalize_tiebreak()
    assert game.phase == "game_over"
    assert game.result["winners"] == [game.teams[0].name]
    assert game.result["reason"] == "tiebreaker"


def _finish_active_turn_correct_decrypt(game, voter_id: str, team_id: int) -> None:
    """Lock own-team decrypt correctly; force remaining intercept sessions if needed."""
    if game.phase != "voting":
        return
    lock_own_team_correct(game, voter_id, team_id)
    if game.phase == "voting":
        # Round 2+: opposing intercept sessions may still be open
        game.force_reveal_round()


def test_round_cap_triggers_end():
    game = make_game_with_4_players(clue_mode="simultaneous")
    game.configure_lobby(win_interceptions=10, lose_miscommunications=10, clue_mode="simultaneous")
    game.start_game()

    for _ in range(8):
        assert game.phase == "giving_hints"
        enc0 = game.teams[0].encryptor_id
        enc1 = game.teams[1].encryptor_id
        game.submit_hints(enc0, ["a", "b", "c"])
        game.submit_hints(enc1, ["d", "e", "f"])
        voter0 = "p2" if enc0 == "p1" else "p1"
        voter1 = "p4" if enc1 == "p3" else "p3"
        _finish_active_turn_correct_decrypt(game, voter0, 0)
        game.advance_next()
        _finish_active_turn_correct_decrypt(game, voter1, 1)
        game.advance_next()

    # All scores tied at 0 after 8 rounds → official word tiebreaker
    assert game.round_num == 8
    assert game.phase == "tiebreaker"
    assert game.tiebreak["reason"] == "round_cap"
