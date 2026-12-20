"""FastAPI + WebSocket server for Decrypto LAN multiplayer."""

from __future__ import annotations

import asyncio
import logging
import io
import os
import signal
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from mac_app.game import DecryptoGame, GameError


STATIC_DIR = Path(__file__).resolve().parent / "static"
PORT = int(os.environ.get("DECRYPTO_PORT", "8765"))


def get_lan_ip() -> str:
    """Detect the Mac's local Wi-Fi IP address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def _parse_int(value: Any, error_message: str) -> int:
    if isinstance(value, bool) or value is None:
        raise GameError(error_message)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s and (s.isdigit() or (s[0] in ("-", "+") and s[1:].isdigit())):
            return int(s)
    raise GameError(error_message)


def _parent_is_alive(parent_pid: int) -> bool:
    if os.getppid() == 1:
        return False
    try:
        os.kill(parent_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class ConnectionManager:
    """Tracks active Host and Player WebSocket connections."""

    def __init__(self, game: DecryptoGame) -> None:
        self.game = game
        self.host_sockets: set[WebSocket] = set()
        self.player_sockets: dict[str, set[WebSocket]] = {}

    async def broadcast_state(self) -> None:
        host_payload = {"type": "state", "data": self.game.serialize_for_host()}
        for ws in list(self.host_sockets):
            try:
                await ws.send_json(host_payload)
            except Exception:
                self.host_sockets.discard(ws)

        for pid, sockets in list(self.player_sockets.items()):
            player_payload = {"type": "state", "data": self.game.serialize_for_player(pid)}
            for ws in list(sockets):
                try:
                    await ws.send_json(player_payload)
                except Exception:
                    sockets.discard(ws)
            if not sockets:
                self.player_sockets.pop(pid, None)

    async def disconnect_player(self, player_id: str) -> None:
        sockets = self.player_sockets.pop(player_id, set())
        for ws in list(sockets):
            try:
                await ws.send_json({"type": "state", "data": {"role": "player", "registered": False, "phase": self.game.phase}})
            except Exception:
                pass
            try:
                await ws.close(code=1008)
            except Exception:
                pass


class JoinRequest(BaseModel):
    name: str
    player_id: str | None = None
    token: str | None = None


def create_app(game: DecryptoGame | None = None) -> FastAPI:
    game_instance = game or DecryptoGame()
    manager = ConnectionManager(game_instance)

    parent_pid_env = os.environ.get("DECRYPTO_PARENT_PID", "").strip()
    parent_pid = int(parent_pid_env) if parent_pid_env.isdigit() else None

    async def timer_loop() -> None:
        while True:
            await asyncio.sleep(0.25)
            if parent_pid is not None and not _parent_is_alive(parent_pid):
                os.kill(os.getpid(), signal.SIGTERM)
                return
            # Clients count down locally from remaining_seconds; only push on expiry.
            try:
                if game_instance.phase == "voting" and game_instance.check_timer_expired():
                    await manager.broadcast_state()
                elif game_instance.check_auto_advance():
                    await manager.broadcast_state()
            except Exception:
                logging.getLogger(__name__).exception("timer loop tick failed")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(timer_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="Decrypto LAN Host", lifespan=lifespan)
    app.state.game = game_instance
    app.state.manager = manager

    @app.middleware("http")
    async def no_cache_ui(request: Request, call_next):
        response = await call_next(request)
        if request.url.path in ("/", "/host") or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/info")
    async def info(request: Request) -> dict[str, Any]:
        lan_ip = get_lan_ip()
        port = request.url.port or PORT
        return {
            "lan_ip": lan_ip,
            "port": port,
            "join_url": f"http://{lan_ip}:{port}/",
            "mdns_url": f"http://decrypto.local:{port}/",
        }

    @app.get("/api/qr.svg")
    async def qr_svg(request: Request) -> Response:
        lan_ip = get_lan_ip()
        port = request.url.port or PORT
        url = f"http://{lan_ip}:{port}/"
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return Response(content=buf.getvalue(), media_type="image/svg+xml")

    @app.get("/")
    async def play_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "play.html")

    @app.get("/host")
    async def host_page(request: Request) -> FileResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Host view is only available on the host Mac.")
        return FileResponse(STATIC_DIR / "host.html")

    @app.post("/api/join")
    async def join_player(body: JoinRequest) -> JSONResponse:
        try:
            player = game_instance.join_player(body.name, body.player_id, body.token)
        except GameError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await manager.broadcast_state()
        return JSONResponse(
            {
                "player_id": player.id,
                "token": player.token,
                "state": game_instance.serialize_for_player(player.id),
            }
        )

    @app.websocket("/ws/host")
    async def ws_host(ws: WebSocket) -> None:
        client_host = ws.client.host if ws.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            await ws.close(code=4403)
            return

        await ws.accept()
        manager.host_sockets.add(ws)
        await ws.send_json({"type": "state", "data": game_instance.serialize_for_host()})
        try:
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    await ws.send_json({"type": "error", "message": "Invalid request."})
                    continue
                action = msg.get("action")
                try:
                    if action == "configure":
                        num_teams = msg.get("num_teams")
                        if num_teams is not None:
                            num_teams = _parse_int(num_teams, "Invalid team count.")
                        win_int = msg.get("win_interceptions")
                        if win_int is not None:
                            win_int = _parse_int(win_int, "Invalid interceptions target.")
                        lose_mis = msg.get("lose_miscommunications")
                        if lose_mis is not None:
                            lose_mis = _parse_int(lose_mis, "Invalid miscommunications limit.")
                        vote_sec = msg.get("vote_seconds", "UNCHANGED")
                        if vote_sec != "UNCHANGED" and vote_sec is not None:
                            vote_sec = _parse_int(vote_sec, "Invalid vote timer value.")
                        game_instance.configure_lobby(
                            num_teams=num_teams,
                            team_names=msg.get("team_names"),
                            vote_seconds=vote_sec,
                            win_interceptions=win_int,
                            lose_miscommunications=lose_mis,
                            clue_mode=msg.get("clue_mode"),
                        )
                    elif action == "assign_team":
                        pid = msg.get("player_id")
                        if not isinstance(pid, str) or not pid:
                            raise GameError("Invalid player.")
                        tid = msg.get("team_id")
                        if tid is not None:
                            tid = _parse_int(tid, "Invalid team.")
                        game_instance.assign_player_team(pid, tid)
                    elif action == "kick_player":
                        pid = msg.get("player_id")
                        if not isinstance(pid, str) or not pid:
                            raise GameError("Invalid player.")
                        kicked_pid = game_instance.kick_player(pid)
                        await manager.disconnect_player(kicked_pid)
                    elif action == "set_encryptor":
                        pid = msg.get("player_id")
                        if not isinstance(pid, str) or not pid:
                            raise GameError("Invalid player.")
                        game_instance.set_encryptor(pid)
                    elif action == "kick_disconnected":
                        disconnected = [p.public_id for p in list(game_instance.players.values()) if not p.connected]
                        for pub_id in disconnected:
                            try:
                                kicked_pid = game_instance.kick_player(pub_id)
                                await manager.disconnect_player(kicked_pid)
                            except GameError:
                                pass
                    elif action == "randomize_teams":
                        game_instance.randomize_teams()
                    elif action == "start_game":
                        game_instance.start_game()
                    elif action == "toggle_pause":
                        game_instance.toggle_pause_timer()
                    elif action == "force_reveal":
                        game_instance.force_reveal_round()
                    elif action == "next_round":
                        game_instance.advance_next_round()
                    elif action == "set_tiebreak_override":
                        g_tid = _parse_int(msg.get("guessing_team_id"), "Invalid guessing team.")
                        t_tid = _parse_int(msg.get("target_team_id"), "Invalid target team.")
                        slot = _parse_int(msg.get("slot"), "Invalid word slot.")
                        matched = msg.get("matched")
                        game_instance.set_tiebreak_override(
                            g_tid,
                            t_tid,
                            slot,
                            None if matched is None else bool(matched),
                        )
                    elif action == "finalize_tiebreak":
                        game_instance.finalize_tiebreak()
                    elif action == "reset_to_lobby":
                        game_instance.reset_to_lobby()
                    else:
                        raise GameError("Unknown host action.")
                    await manager.broadcast_state()
                except GameError as exc:
                    await ws.send_json({"type": "error", "message": str(exc)})
                except Exception:
                    await ws.send_json({"type": "error", "message": "Invalid request."})
        except WebSocketDisconnect:
            manager.host_sockets.discard(ws)

    @app.websocket("/ws/player/{player_id}")
    async def ws_player(ws: WebSocket, player_id: str) -> None:
        token = ws.query_params.get("token")
        if not game_instance.verify_player_token(player_id, token):
            await ws.close(code=1008)
            return

        await ws.accept()
        manager.player_sockets.setdefault(player_id, set()).add(ws)
        game_instance.set_connected(player_id, True)
        await manager.broadcast_state()

        try:
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    await ws.send_json({"type": "error", "message": "Invalid request."})
                    continue
                action = msg.get("action")
                try:
                    if action == "submit_hints":
                        game_instance.submit_hints(player_id, msg.get("hints"))
                    elif action == "update_draft":
                        target_tid = _parse_int(msg.get("target_team_id"), "Invalid target team.")
                        slot = _parse_int(msg.get("slot"), "Invalid code slot.")
                        digit = msg.get("digit")
                        if digit is not None and not isinstance(digit, str):
                            raise GameError("Digit must be 1, 2, 3, or 4.")
                        game_instance.update_vote_draft(player_id, target_tid, slot, digit)
                    elif action == "toggle_agree":
                        target_tid = _parse_int(msg.get("target_team_id"), "Invalid target team.")
                        game_instance.toggle_vote_agree(player_id, target_tid)
                    elif action == "update_notes":
                        game_instance.update_team_notes(player_id, msg.get("notes", ""))
                    elif action == "send_chat":
                        game_instance.send_team_chat(
                            player_id,
                            msg.get("text", ""),
                            msg.get("kind", "text"),
                        )
                    elif action == "submit_tiebreak_guess":
                        target_tid = _parse_int(msg.get("target_team_id"), "Invalid target team.")
                        game_instance.submit_tiebreak_guess(
                            player_id,
                            target_tid,
                            msg.get("words"),
                        )
                    else:
                        raise GameError("Unknown player action.")
                    await manager.broadcast_state()
                except GameError as exc:
                    await ws.send_json({"type": "error", "message": str(exc)})
                except Exception:
                    await ws.send_json({"type": "error", "message": "Invalid request."})
        except WebSocketDisconnect:
            sockets = manager.player_sockets.get(player_id)
            if sockets:
                sockets.discard(ws)
                if not sockets:
                    manager.player_sockets.pop(player_id, None)
                    game_instance.set_connected(player_id, False)
                    await manager.broadcast_state()

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
