"""End-to-end HTTP + WebSocket tests for the Decrypto LAN server."""

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from mac_app.game import DecryptoGame
from mac_app.server import create_app


def _join(client: TestClient, name: str, player_id: str | None = None, token: str | None = None):
    payload = {"name": name}
    if player_id is not None:
        payload["player_id"] = player_id
    if token is not None:
        payload["token"] = token
    return client.post("/api/join", json=payload)


def _lock_directly(game, guessing_team_id, target_team_id, code):
    voters = game.eligible_voters(guessing_team_id, target_team_id)
    for slot, d in enumerate(code):
        game.update_vote_draft(voters[0], target_team_id, slot, d)
    for vid in voters:
        game.toggle_vote_agree(vid, target_team_id)


def test_auth_impersonation_blocked_and_token_reconnect_works():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words)
    app = create_app(game)
    client = TestClient(app)

    r1 = _join(client, "Alice").json()
    r2 = _join(client, "Bob").json()
    r3 = _join(client, "Carol").json()
    r4 = _join(client, "Dave").json()
    assert r1["token"] and r3["token"]

    # Duplicate name refused over HTTP
    dup = _join(client, "  ALICE ")
    assert dup.status_code == 400
    assert "in use" in dup.json()["detail"].lower()

    with client.websocket_connect("/ws/host") as host_ws:
        host_ws.receive_json()
        for r, tid in [(r1, 0), (r2, 0), (r3, 1), (r4, 1)]:
            pub_id = r["state"]["player"]["public_id"]
            host_ws.send_json({"action": "assign_team", "player_id": pub_id, "team_id": tid})
            host_ws.receive_json()

        host_ws.send_json({"action": "start_game"})
        host_state = host_ws.receive_json()["data"]
        assert host_state["phase"] == "giving_hints"

        # Socket with valid player_id but MISSING token is rejected with 1008 and gets NO state
        with pytest.raises(WebSocketDisconnect) as exc_missing:
            with client.websocket_connect(f"/ws/player/{r3['player_id']}") as bad_ws:
                bad_ws.receive_json()
        assert exc_missing.value.code == 1008

        # Socket with valid player_id but WRONG token is rejected with 1008 and gets NO state
        with pytest.raises(WebSocketDisconnect) as exc_wrong:
            with client.websocket_connect(f"/ws/player/{r3['player_id']}?token=bogus") as bad_ws:
                bad_ws.receive_json()
        assert exc_wrong.value.code == 1008

        # POST /api/join with victim's id and wrong token mid-game is refused and does NOT rename victim
        hijack = _join(client, "Evil", player_id=r3["player_id"], token="bogus")
        assert hijack.status_code == 400
        assert game.players[r3["player_id"]].name == "Carol"

        # Refresh/reconnect with stored token restores Encryptor role + code
        rejoin = _join(client, "Carol", player_id=r3["player_id"], token=r3["token"])
        assert rejoin.status_code == 200
        rejoin_data = rejoin.json()
        assert rejoin_data["player_id"] == r3["player_id"]
        assert rejoin_data["state"]["player"]["is_encryptor"] is True
        assert rejoin_data["state"]["my_team"]["my_code"] is not None

        # No other player's id or any token appears in player state payload
        p1_dump = json.dumps(game.serialize_for_player(r1["player_id"]))
        for other in (r2, r3, r4):
            assert other["player_id"] not in p1_dump
        for rec in (r1, r2, r3, r4):
            assert rec["token"] not in p1_dump


def test_full_round_invalid_slot_and_host_kick_over_websockets():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words)
    app = create_app(game)
    client = TestClient(app)

    assert client.get("/health").json() == {"ok": True}
    assert "join_url" in client.get("/api/info").json()
    assert "<svg" in client.get("/api/qr.svg").text
    assert client.get("/").status_code == 200
    assert client.get("/host").status_code == 200

    r1 = _join(client, "Alice").json()
    r2 = _join(client, "Bob").json()
    r3 = _join(client, "Carol").json()
    r4 = _join(client, "Dave").json()
    r5 = _join(client, "Eve").json()

    with client.websocket_connect("/ws/host") as host_ws:
        init_msg = host_ws.receive_json()
        assert init_msg["data"]["phase"] == "lobby"

        # Host kicks Eve from lobby using public_id
        host_ws.send_json({"action": "kick_player", "player_id": r5["state"]["player"]["public_id"]})
        kicked_state = host_ws.receive_json()["data"]
        assert all(p["name"] != "Eve" for p in kicked_state["unassigned_players"])

        host_ws.send_json(
            {
                "action": "configure",
                "num_teams": 2,
                "team_names": ["Alpha", "Beta"],
                "vote_seconds": 60,
                "clue_mode": "simultaneous",
            }
        )
        cfg = host_ws.receive_json()["data"]
        assert cfg["clue_mode"] == "simultaneous"

        for r, tid in [(r1, 0), (r2, 0), (r3, 1), (r4, 1)]:
            host_ws.send_json({"action": "assign_team", "player_id": r["state"]["player"]["public_id"], "team_id": tid})
            host_ws.receive_json()

        host_ws.send_json({"action": "start_game"})
        start_state = host_ws.receive_json()["data"]
        assert start_state["phase"] == "giving_hints"
        assert start_state["teams"][0]["words"] is None

        game.submit_hints(r1["player_id"], ["sun", "moon", "star"])
        game.submit_hints(r3["player_id"], ["red", "blue", "green"])
        assert game.phase == "voting"
        assert game.active_team_idx == 0

        # Non-numeric slot must return clean error, NOT raw Python int() exception text
        with client.websocket_connect(f"/ws/player/{r2['player_id']}?token={r2['token']}") as ws2:
            ws2.receive_json()
            host_ws.receive_json()

            ws2.send_json({"action": "update_draft", "target_team_id": 0, "slot": "a", "digit": "1"})
            err = ws2.receive_json()
            assert err["type"] == "error"
            assert err["message"] == "Invalid code slot."
            assert "int()" not in err["message"]

            t0_code = game.teams[0].current_code
            _lock_directly(game, 1, 0, t0_code)
            for slot, d in enumerate(t0_code):
                ws2.send_json({"action": "update_draft", "target_team_id": 0, "slot": slot, "digit": d})
                ws2.receive_json()
                host_ws.receive_json()
            ws2.send_json({"action": "toggle_agree", "target_team_id": 0})
            reveal_msg = ws2.receive_json()["data"]
            host_ws.receive_json()
            assert reveal_msg["phase"] == "turn_reveal"
            assert reveal_msg["reveal"]["own_guess"]["correct"] is True

            # Players can no longer advance
            ws2.send_json({"action": "next_round"})
            err2 = ws2.receive_json()
            assert err2["type"] == "error"
            assert "Unknown player action" in err2["message"]

        with client.websocket_connect(f"/ws/player/{r4['player_id']}?token={r4['token']}") as ws4:
            ws4.receive_json()
            host_ws.receive_json()

            host_ws.send_json({"action": "next_round"})
            host_ws.receive_json()
            player_state = ws4.receive_json()["data"]
            assert player_state["phase"] == "voting"
            assert player_state["active_team_idx"] == 1

            t1_code = game.teams[1].current_code
            _lock_directly(game, 0, 1, t1_code)
            for slot, d in enumerate(t1_code):
                ws4.send_json({"action": "update_draft", "target_team_id": 1, "slot": slot, "digit": d})
                ws4.receive_json()
                host_ws.receive_json()
            ws4.send_json({"action": "toggle_agree", "target_team_id": 1})
            reveal_t1 = ws4.receive_json()["data"]
            host_ws.receive_json()

            assert reveal_t1["phase"] == "turn_reveal"
            assert reveal_t1["active_team_idx"] == 1
            assert reveal_t1["reveal"]["own_guess"]["correct"] is True
            assert game.teams[0].miscommunications == 0
            assert game.teams[1].miscommunications == 0
