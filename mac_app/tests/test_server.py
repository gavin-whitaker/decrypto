"""End-to-end HTTP + WebSocket tests for the Decrypto LAN server."""

from fastapi.testclient import TestClient

from mac_app.game import DecryptoGame
from mac_app.server import create_app


def test_full_round_over_http_and_websockets():
    words = [f"WORD{i}" for i in range(1, 33)]
    game = DecryptoGame(wordlist=words)
    app = create_app(game)
    client = TestClient(app)

    assert client.get("/health").json() == {"ok": True}
    assert "join_url" in client.get("/api/info").json()
    assert "<svg" in client.get("/api/qr.svg").text
    assert client.get("/").status_code == 200
    assert client.get("/host").status_code == 200

    p1 = client.post("/api/join", json={"name": "Alice"}).json()["player_id"]
    p2 = client.post("/api/join", json={"name": "Bob"}).json()["player_id"]
    p3 = client.post("/api/join", json={"name": "Carol"}).json()["player_id"]
    p4 = client.post("/api/join", json={"name": "Dave"}).json()["player_id"]

    with client.websocket_connect("/ws/host") as host_ws:
        init_msg = host_ws.receive_json()
        assert init_msg["data"]["phase"] == "lobby"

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

        for pid, tid in [(p1, 0), (p2, 0), (p3, 1), (p4, 1)]:
            host_ws.send_json({"action": "assign_team", "player_id": pid, "team_id": tid})
            host_ws.receive_json()

        host_ws.send_json({"action": "start_game"})
        start_state = host_ws.receive_json()["data"]
        assert start_state["phase"] == "giving_hints"
        assert start_state["teams"][0]["words"] is None

        # Drive a full Team-0 turn through the game engine, then prove host/player WS wiring.
        game.submit_hints(p1, ["sun", "moon", "star"])
        game.submit_hints(p3, ["red", "blue", "green"])
        assert game.phase == "voting"
        assert game.active_team_idx == 0

        t0_code = game.teams[0].current_code
        for slot, d in enumerate(t0_code):
            game.update_vote_draft(p2, 0, slot, d)
        game.toggle_vote_agree(p2, 0)
        assert game.phase == "turn_reveal"
        reveal = game.serialize_for_player(p2)["reveal"]
        assert reveal["own_guess"]["correct"] is True

        with client.websocket_connect(f"/ws/player/{p4}") as ws4:
            # Initial connect broadcast
            ws4.receive_json()
            host_ws.receive_json()

            # Players can no longer advance
            ws4.send_json({"action": "next_round"})
            err = ws4.receive_json()
            assert err["type"] == "error"
            assert "Unknown player action" in err["message"]
            assert game.phase == "turn_reveal"
            assert game.active_team_idx == 0

            host_ws.send_json({"action": "next_round"})
            host_state = host_ws.receive_json()["data"]
            player_state = ws4.receive_json()["data"]
            assert game.phase == "voting"
            assert game.active_team_idx == 1
            assert host_state["phase"] == "voting"
            assert host_state["active_team_idx"] == 1
            assert player_state["phase"] == "voting"
            assert player_state["active_team_idx"] == 1

            # Finish Team 1 turn and confirm reveal payload over the wire
            t1_code = game.teams[1].current_code
            for slot, d in enumerate(t1_code):
                ws4.send_json(
                    {"action": "update_draft", "target_team_id": 1, "slot": slot, "digit": d}
                )
                ws4.receive_json()
                host_ws.receive_json()
            ws4.send_json({"action": "toggle_agree", "target_team_id": 1})
            reveal_state = ws4.receive_json()["data"]
            host_ws.receive_json()

            assert reveal_state["phase"] == "turn_reveal"
            assert reveal_state["active_team_idx"] == 1
            assert reveal_state["reveal"]["own_guess"]["correct"] is True
            assert game.teams[0].miscommunications == 0
            assert game.teams[1].miscommunications == 0
