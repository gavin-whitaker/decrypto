"""FastAPI + WebSocket server for Decrypto LAN multiplayer."""

from __future__ import annotations

import asyncio
import io
import os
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

from mac_app.game import DecryptoGame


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


class JoinRequest(BaseModel):
    name: str
    player_id: str | None = None


def create_app(game: DecryptoGame | None = None) -> FastAPI:
    game_instance = game or DecryptoGame()
    manager = ConnectionManager(game_instance)

    async def timer_loop() -> None:
        while True:
            await asyncio.sleep(1.0)
            if game_instance.phase == "voting":
                if game_instance.check_timer_expired():
                    await manager.broadcast_state()
                elif game_instance.vote_deadline is not None:
                    await manager.broadcast_state()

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
            player = game_instance.join_player(body.name, body.player_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await manager.broadcast_state()
        return JSONResponse(
            {
                "player_id": player.id,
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
                action = msg.get("action")
                try:
                    if action == "configure":
                        game_instance.configure_lobby(
                            num_teams=msg.get("num_teams"),
                            team_names=msg.get("team_names"),
                            vote_seconds=msg.get("vote_seconds", "UNCHANGED"),
                            win_interceptions=msg.get("win_interceptions"),
                            lose_miscommunications=msg.get("lose_miscommunications"),
                            clue_mode=msg.get("clue_mode"),
                        )
                    elif action == "assign_team":
                        game_instance.assign_player_team(msg["player_id"], msg.get("team_id"))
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
                        matched = msg.get("matched")
                        game_instance.set_tiebreak_override(
                            int(msg["guessing_team_id"]),
                            int(msg["target_team_id"]),
                            int(msg["slot"]),
                            None if matched is None else bool(matched),
                        )
                    elif action == "finalize_tiebreak":
                        game_instance.finalize_tiebreak()
                    elif action == "reset_to_lobby":
                        game_instance.reset_to_lobby()
                    else:
                        raise ValueError(f"Unknown host action: {action}")
                    await manager.broadcast_state()
                except (ValueError, KeyError) as exc:
                    await ws.send_json({"type": "error", "message": str(exc)})
        except WebSocketDisconnect:
            manager.host_sockets.discard(ws)

    @app.websocket("/ws/player/{player_id}")
    async def ws_player(ws: WebSocket, player_id: str) -> None:
        if player_id not in game_instance.players:
            await ws.close(code=4404)
            return
        await ws.accept()
        manager.player_sockets.setdefault(player_id, set()).add(ws)
        game_instance.set_connected(player_id, True)
        await manager.broadcast_state()

        try:
            while True:
                msg = await ws.receive_json()
                action = msg.get("action")
                try:
                    if action == "take_encryptor":
                        game_instance.take_encryptor(player_id)
                    elif action == "submit_hints":
                        game_instance.submit_hints(player_id, msg.get("hints", []))
                    elif action == "update_draft":
                        game_instance.update_vote_draft(
                            player_id,
                            int(msg["target_team_id"]),
                            int(msg["slot"]),
                            msg.get("digit"),
                        )
                    elif action == "toggle_agree":
                        game_instance.toggle_vote_agree(player_id, int(msg["target_team_id"]))
                    elif action == "update_notes":
                        game_instance.update_team_notes(player_id, msg.get("notes", ""))
                    elif action == "send_chat":
                        game_instance.send_team_chat(
                            player_id,
                            msg.get("text", ""),
                            msg.get("kind", "text"),
                        )
                    elif action == "submit_tiebreak_guess":
                        game_instance.submit_tiebreak_guess(
                            player_id,
                            int(msg["target_team_id"]),
                            msg.get("words", []),
                        )
                    else:
                        raise ValueError(f"Unknown player action: {action}")
                    await manager.broadcast_state()
                except (ValueError, KeyError, TypeError) as exc:
                    await ws.send_json({"type": "error", "message": str(exc)})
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
