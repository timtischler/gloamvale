"""The Gloamvale web site: the page itself plus one WebSocket per browser tab.

Every browser action arrives as a JSON message, becomes a ``Lobby`` call, and then every
connected browser is brought up to date (``_sync``): the room list, its own room, new chat
messages. Games run here too: people sit in ``WebSeat``s, AIs are ordinary ``LLMAgent``s,
and the moderator is exactly the one the command line uses.

Messages (JSON objects with a "type"):

  browser -> server
    hello {token?, name?}            first message; a known token resumes that person
    rename {name}    create_room {name?, size}    join_room {room}    leave_room
    ready {ready}    chat {text}     reply {id, value}   (answer to choose / speak)
    host only: room_name {name}  size {size}  add_ai {seat?}  fill_ai  remove_ai {seat}
               update_ai {seat, name?, model?, effort?, personality?}  kick {seat}
               settings {rounds?, turn_seconds?, debrief?, deck?}  start  end_game  reopen

  server -> browser
    welcome {token, user, catalog}   need_name {message}   you {user}
    rooms {rooms}   room {room|null}   chat_history {messages}   chat {message}
    game_reset   event {event, at}   choose {id, request, seconds_left?}
    speak {id, request, seconds_left?}   cancel {id, reason?}   kicked {room}   error {message}
"""

from __future__ import annotations

import asyncio
import json
import time
import traceback
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from ..llm.clients import make_client
from ..llm.config import ConfigError
from ..moderator import GameResult, GameSettings, Moderator
from ..players.base import Player
from ..players.bots import RandomBot
from ..players.llm_agent import LLMAgent
from ..protocol import FatalPlayerError
from .catalog import Catalog
from .lobby import AISpec, Lobby, LobbyError, Room, User
from .seat import WebSeat

STATIC_DIR = Path(__file__).parent / "static"
HELLO_TIMEOUT = 15.0
MAX_MESSAGE_BYTES = 64 * 1024
MAX_REPLY_CHARS = 4000
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
SECURITY_HEADERS = [
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; "
        "style-src 'self'; script-src 'self'; frame-ancestors 'none'",
    ),
]


class GameRun:
    """One game in progress (or just finished) in a room."""

    def __init__(self, room: Room):
        self.room = room
        self.seats: dict[int, WebSeat] = {}  # seat index -> a person's seat
        self.agents: list[Player] = []  # every AI, including ones that took over a seat
        self.descriptions: list[str] = []
        self.moderator: Moderator | None = None
        self.task: asyncio.Task[None] | None = None
        self.result: GameResult | None = None
        self.started = time.monotonic()


class WebServer:
    def __init__(
        self,
        catalog: Catalog,
        *,
        host: str = "127.0.0.1",
        port: int = 8000,
        runs_dir: Path | None = None,
        log: Callable[[str], None] = print,
        sweep_every: float = 10.0,
    ):
        self.catalog = catalog
        self.lobby = Lobby(catalog)
        self.host = host
        self.port = port
        self.runs_dir = runs_dir
        self.log = log
        self.sweep_every = sweep_every
        self.bound = asyncio.Event()
        self.static = {p.name: p for p in STATIC_DIR.iterdir() if p.is_file() and p.suffix in CONTENT_TYPES}
        self._catalog_dict = catalog.to_dict()
        self._room_sent: dict[str, str | None] = {}  # user id -> room id their browsers show
        self._chat_sent: dict[str, int] = {}  # room id -> last chat id pushed to its members
        self._handlers: dict[str, Callable[[User, dict[str, Any]], Any]] = {
            "rename": self._on_rename,
            "create_room": self._on_create_room,
            "join_room": self._on_join_room,
            "leave_room": self._on_leave_room,
            "ready": self._on_ready,
            "chat": self._on_chat,
            "reply": self._on_reply,
            "room_name": self._on_room_name,
            "size": self._on_size,
            "add_ai": self._on_add_ai,
            "fill_ai": self._on_fill_ai,
            "update_ai": self._on_update_ai,
            "remove_ai": self._on_remove_ai,
            "kick": self._on_kick,
            "settings": self._on_settings,
            "start": self._on_start,
            "end_game": self._on_end_game,
            "reopen": self._on_reopen,
        }

    # ------------------------------------------------------------------ running

    async def run(self, stop: asyncio.Event | None = None) -> None:
        async with serve(
            self._handle,
            self.host,
            self.port,
            process_request=self._http,
            max_size=MAX_MESSAGE_BYTES,
        ) as server:
            sockets = list(server.sockets)
            if sockets:
                self.port = sockets[0].getsockname()[1]
            self.bound.set()
            sweeper = asyncio.create_task(self._sweeper())
            try:
                await (stop.wait() if stop is not None else asyncio.get_running_loop().create_future())
            finally:
                sweeper.cancel()
                games = [r.game.task for r in self.lobby.rooms.values() if r.game and r.game.task]
                for task in games:
                    task.cancel()
                await asyncio.gather(*games, return_exceptions=True)

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(self.sweep_every)
            if self.lobby.sweep():
                await self._settle()
                await self._sync()

    # ------------------------------------------------------------------ HTTP

    def _http(self, connection: ServerConnection, request: Request) -> Response | None:
        path = urlsplit(request.path).path
        if path == "/ws":
            return None  # continue with the WebSocket handshake
        name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        file = self.static.get(name)
        if file is None:
            return _response(404, "Not Found", b"Not found", "text/plain; charset=utf-8")
        return _response(200, "OK", file.read_bytes(), CONTENT_TYPES[file.suffix])

    # ------------------------------------------------------------------ connections

    async def _handle(self, ws: ServerConnection) -> None:
        user: User | None = None
        try:
            try:
                hello = json.loads(await asyncio.wait_for(ws.recv(), HELLO_TIMEOUT))
            except (TimeoutError, ValueError):
                await _send(ws, {"type": "error", "message": "Expected a hello message."})
                return
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                await _send(ws, {"type": "error", "message": "Expected a hello message."})
                return
            try:
                user = self.lobby.connect(hello.get("token"), hello.get("name"))
            except LobbyError as exc:
                await _send(ws, {"type": "need_name", "message": str(exc)})
                return
            user.conns.add(ws)
            user.offline_since = None
            await self._greet(user, ws)
            await self._sync()  # others see this person come online
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await self._dispatch(user, ws, message)
        except ConnectionClosed:
            pass
        finally:
            if user is not None:
                user.conns.discard(ws)
                if not user.conns:
                    user.offline_since = time.time()
                    await self._sync()

    async def _greet(self, user: User, ws: ServerConnection) -> None:
        """Everything a newly opened tab needs, including a replay of the game so far."""
        await _send(ws, {"type": "welcome", "token": user.token, "user": _user(user), "catalog": self._catalog_dict})
        await _send(ws, {"type": "rooms", "rooms": self.lobby.rooms_list()})
        room = user.room
        await _send(ws, {"type": "room", "room": room.snapshot(self.catalog) if room else None})
        if room is None:
            return
        await _send(ws, {"type": "chat_history", "messages": list(room.chat)})
        seat = self._web_seat(user)
        if seat is not None:
            await _send(ws, {"type": "game_reset"})
            for message in seat.catch_up():
                await _send(ws, message)

    async def _dispatch(self, user: User, ws: ServerConnection, message: dict[str, Any]) -> None:
        handler = self._handlers.get(str(message.get("type")))
        if handler is None:
            return
        try:
            await handler(user, message)
        except LobbyError as exc:
            await _send(ws, {"type": "error", "message": str(exc)})
        await self._settle()
        await self._sync()

    # ------------------------------------------------------------------ pushing state

    async def _send_user(self, user: User, message: dict[str, Any]) -> None:
        for ws in list(user.conns):
            await _send(ws, message)

    async def _sync(self) -> None:
        """Bring every open browser up to date with the room list and its own room."""
        rooms = self.lobby.rooms_list()
        snapshots = {r.id: r.snapshot(self.catalog) for r in self.lobby.rooms.values()}
        for user in list(self.lobby.users.values()):
            if not user.conns:
                continue
            room = user.room
            messages: list[dict[str, Any]] = [{"type": "rooms", "rooms": rooms}]
            room_id = room.id if room else None
            if self._room_sent.get(user.id, "?") != room_id:
                self._room_sent[user.id] = room_id
                messages.append({"type": "room", "room": snapshots.get(room_id) if room_id else None})
                if room is not None:
                    messages.append({"type": "chat_history", "messages": list(room.chat)})
            elif room is not None:
                messages.append({"type": "room", "room": snapshots[room.id]})
                last = self._chat_sent.get(room.id, 0)
                messages += [{"type": "chat", "message": m} for m in room.chat if m["id"] > last]
            for message in messages:
                await self._send_user(user, message)
        for room in self.lobby.rooms.values():
            self._chat_sent[room.id] = room.chat[-1]["id"] if room.chat else 0
        known = {u.id for u in self.lobby.users.values()}
        for user_id in [u for u in self._room_sent if u not in known]:
            del self._room_sent[user_id]

    async def _settle(self) -> None:
        """Finish what a lobby action started: AIs take over seats people left mid-game,
        and games stop in rooms every person has left."""
        while self.lobby.handovers:
            room, index = self.lobby.handovers.pop(0)
            await self._hand_over(room, index)
        while self.lobby.closed:
            room = self.lobby.closed.pop(0)
            if room.game and room.game.task:
                room.game.task.cancel()

    # ------------------------------------------------------------------ lobby handlers

    async def _on_rename(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.rename(user, msg.get("name"))
        await self._send_user(user, {"type": "you", "user": _user(user)})

    async def _on_create_room(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.create_room(user, msg.get("name"), msg.get("size", 5))

    async def _on_join_room(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.join(user, msg.get("room"))

    async def _on_leave_room(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.leave(user)

    async def _on_ready(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.set_ready(user, msg.get("ready", True))

    async def _on_chat(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.say(user, msg.get("text"))

    async def _on_room_name(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.rename_room(user, msg.get("name"))

    async def _on_size(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.set_size(user, msg.get("size"))

    async def _on_add_ai(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.add_ai(user, msg.get("seat"))

    async def _on_fill_ai(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.fill_with_ai(user)

    async def _on_update_ai(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.update_ai(
            user,
            msg.get("seat"),
            name=msg.get("name"),
            model=msg.get("model"),
            effort=msg.get("effort"),
            personality=msg.get("personality"),
        )

    async def _on_remove_ai(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.remove_ai(user, msg.get("seat"))

    async def _on_kick(self, user: User, msg: dict[str, Any]) -> None:
        room, target = self.lobby.kick(user, msg.get("seat"))
        await self._send_user(target, {"type": "kicked", "room": room.name})

    async def _on_settings(self, user: User, msg: dict[str, Any]) -> None:
        changes = {k: msg[k] for k in ("rounds", "turn_seconds", "debrief", "deck") if k in msg}
        self.lobby.update_settings(user, **changes)

    async def _on_reopen(self, user: User, msg: dict[str, Any]) -> None:
        self.lobby.reopen(user)

    async def _on_end_game(self, user: User, msg: dict[str, Any]) -> None:
        room = user.room
        if room is None or room.host is not user:
            raise LobbyError("Only the host can end the game.")
        if room.status != "playing" or room.game is None or room.game.task is None:
            raise LobbyError("No game is running.")
        room.post(f"{user.name} ended the game.")
        room.game.task.cancel()

    async def _on_reply(self, user: User, msg: dict[str, Any]) -> None:
        seat = self._web_seat(user)
        value = msg.get("value", "")
        if seat is None or not isinstance(value, str) or len(value) > MAX_REPLY_CHARS:
            return
        seat.resolve(str(msg.get("id")), value)

    # ------------------------------------------------------------------ games

    def _web_seat(self, user: User) -> WebSeat | None:
        room = user.room
        if room is None or room.game is None:
            return None
        index = room.seat_of(user)
        return room.game.seats.get(index) if index is not None else None

    def _agent(self, spec: AISpec) -> Player:
        choice = self.catalog.get(spec.model)
        if choice is None:
            raise ConfigError(f"Unknown model {spec.model!r}.")
        return LLMAgent(spec.name, spec.personality, make_client(choice.config(spec.effort)))

    async def _on_start(self, user: User, msg: dict[str, Any]) -> None:
        room = self.lobby.start(user)
        run = GameRun(room)
        players: list[Player] = []
        try:
            for i, seat in enumerate(room.seats):
                if seat.kind == "human" and seat.user is not None:
                    web_seat = WebSeat(
                        seat.user.name,
                        partial(self._send_to_seat, room, i),
                        turn_seconds=room.settings.turn_seconds or None,
                    )
                    run.seats[i] = web_seat
                    players.append(web_seat)
                    run.descriptions.append(f"{seat.user.name}: human (web)")
                elif seat.ai is not None:
                    agent = self._agent(seat.ai)
                    run.agents.append(agent)
                    players.append(agent)
                    label = agent.llm_label if isinstance(agent, LLMAgent) else seat.ai.model
                    run.descriptions.append(f"{seat.ai.name}: {label}")
            settings = GameSettings(
                deck=room.deck(),
                discussion_rounds=room.settings.rounds,
                debrief=room.settings.debrief,
                decision_timeout=None,  # people have the room's turn timer; AIs their API timeouts
            )
            run.moderator = Moderator(players, settings, [])
        except (ConfigError, ValueError) as exc:
            self.lobby.back_to_lobby(room)
            raise LobbyError(f"The game couldn't start: {exc}") from exc
        room.game = run
        for member in room.humans:
            await self._send_user(member, {"type": "game_reset"})
        run.task = asyncio.create_task(self._play(room, run))
        self.log(f"Room {room.id}: a game started ({', '.join(room.names())}).")

    async def _send_to_seat(self, room: Room, index: int, message: dict[str, Any]) -> None:
        if index < len(room.seats):
            user = room.seats[index].user
            if user is not None:
                await self._send_user(user, message)

    async def _hand_over(self, room: Room, index: int) -> None:
        run = room.game
        if run is None or index not in run.seats or run.seats[index].delegate is not None:
            return
        seat = room.seats[index]
        assert seat.ai is not None
        try:
            agent = self._agent(seat.ai)
            label = self.catalog.get(seat.ai.model).label  # type: ignore[union-attr]
        except (ConfigError, ValueError) as exc:
            self.log(f"Room {room.id}: no AI for {seat.ai.name}'s seat ({exc}); a random bot plays it.")
            agent, label = RandomBot(seat.ai.name), "a simple bot"
        run.agents.append(agent)
        await run.seats[index].hand_to(agent)
        room.post(f"An AI ({label}) plays {seat.ai.name}'s seat from now on.")

    async def _play(self, room: Room, run: GameRun) -> None:
        assert run.moderator is not None
        try:
            run.result = await run.moderator.run()
        except asyncio.CancelledError:
            if room.game is run:
                self.lobby.back_to_lobby(room)
        except FatalPlayerError as exc:
            room.post(f"The game stopped: {exc}")
            self.lobby.back_to_lobby(room)
        except Exception as exc:  # noqa: BLE001 - never take the site down with a game
            self.log(f"Room {room.id}: the game crashed:\n{traceback.format_exc()}")
            room.post(f"The game stopped because of an error: {type(exc).__name__}: {exc}")
            self.lobby.back_to_lobby(room)
        else:
            room.status = "finished"
            self._save(room, run)
        await self._sync()

    def _save(self, room: Room, run: GameRun) -> None:
        if self.runs_dir is None or run.result is None:
            return
        from ..cli import write_run  # here, not at the top: cli imports this module

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = self.runs_dir / f"{stamp}-seed{run.result.seed}-web-{room.id}"
        try:
            write_run(out_dir, run.result, run.agents, run.descriptions)
            self.log(f"Room {room.id}: game over. Logs written to {out_dir}")
        except OSError as exc:
            self.log(f"Room {room.id}: could not write logs to {out_dir}: {exc}")


# ---------------------------------------------------------------------- helpers


def _user(user: User) -> dict[str, Any]:
    return {"id": user.id, "name": user.name}


async def _send(ws: ServerConnection, message: dict[str, Any]) -> None:
    try:
        await ws.send(json.dumps(message, ensure_ascii=False))
    except ConnectionClosed:
        pass


def _response(status: int, reason: str, body: bytes, content_type: str) -> Response:
    headers = Headers([("Content-Type", content_type), ("Content-Length", str(len(body))), *SECURITY_HEADERS])
    return Response(status, reason, headers, body)
