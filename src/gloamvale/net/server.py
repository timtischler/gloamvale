"""Host side of networked play: a WebSocket server that seats remote players.

Each remote seat is a ``RemotePlayer``: to the moderator it is an ordinary ``Player``, and
underneath it forwards ``observe`` / ``choose`` / ``speak`` to whichever client holds the
seat. A seat survives disconnects: when the client comes back it gets the events it
missed and any question still waiting for an answer.

Messages are JSON objects with a "type":

  client -> server   hello {name, code, last_seq}   reply {id, value}
  server -> client   welcome {name}   lobby {joined, waiting_for}   start
                     event {event}   choose {id, request}   speak {id, request}
                     cancel {id}   error {message}   game_over
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable, Sequence
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from ..moderator import EventListener, GameResult, GameSettings, Moderator
from ..players.base import Player
from ..protocol import ChoiceRequest, Event, Reply, SpeechRequest

HELLO_TIMEOUT = 15.0
MAX_MESSAGE_BYTES = 64 * 1024


def new_game_code() -> str:
    return secrets.token_hex(3)


class RemotePlayer(Player):
    def __init__(self, name: str):
        super().__init__(name)
        self._ws: ServerConnection | None = None
        self.connected = asyncio.Event()
        self._seen: list[dict[str, Any]] = []  # every event this seat was sent, for replay
        self._pending: dict[str, tuple[dict[str, Any], asyncio.Future[Any]]] = {}
        self._count = 0
        self._lock = asyncio.Lock()

    async def attach(self, ws: ServerConnection, last_seq: int = 0) -> None:
        """Give this seat to a connection, replacing any older one, and catch it up."""
        old, self._ws = self._ws, ws
        if old is not None and old is not ws:
            await old.close(code=4000, reason="This seat was taken over by a new connection.")
        async with self._lock:
            await self._send_now({"type": "welcome", "name": self.name})
            for event in list(self._seen):
                if event["seq"] > last_seq:
                    await self._send_now({"type": "event", "event": event})
            for message, future in list(self._pending.values()):
                if not future.done():
                    await self._send_now(message)
        self.connected.set()

    def detach(self, ws: ServerConnection) -> bool:
        if self._ws is ws:
            self._ws = None
            self.connected.clear()
            return True
        return False

    async def send(self, message: dict[str, Any]) -> None:
        async with self._lock:
            await self._send_now(message)

    async def _send_now(self, message: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(message, ensure_ascii=False))
        except ConnectionClosed:
            self.detach(ws)

    def resolve(self, request_id: str, value: Any) -> None:
        entry = self._pending.get(request_id)
        if entry is not None and not entry[1].done():
            entry[1].set_result(value)

    async def _ask(self, kind: str, payload: dict[str, Any]) -> str:
        self._count += 1
        request_id = f"{kind}-{self._count}"
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        message = {"type": kind, "id": request_id, "request": payload}
        self._pending[request_id] = (message, future)
        try:
            await self.send(message)
            return str(await future)
        except asyncio.CancelledError:  # the moderator's decision timeout ran out
            await self.send({"type": "cancel", "id": request_id})
            raise
        finally:
            self._pending.pop(request_id, None)

    # Player interface ---------------------------------------------------------

    async def observe(self, event: Event) -> None:
        data = event.to_dict()
        self._seen.append(data)
        await self.send({"type": "event", "event": data})

    async def choose(self, request: ChoiceRequest) -> Reply:
        return Reply(await self._ask("choose", request.to_dict()))

    async def speak(self, request: SpeechRequest) -> Reply:
        return Reply(await self._ask("speak", request.to_dict()))


class GameServer:
    """Waits until every remote seat is taken, then runs one game."""

    def __init__(
        self,
        players: Sequence[Player],
        settings: GameSettings,
        *,
        code: str,
        host: str = "127.0.0.1",
        port: int = 8765,
        listeners: Sequence[EventListener] = (),
        log: Callable[[str], None] = print,
    ):
        self.players = list(players)
        self.settings = settings
        self.code = code
        self.host = host
        self.port = port
        self.listeners = list(listeners)
        self.log = log
        self.remote = {p.name.lower(): p for p in self.players if isinstance(p, RemotePlayer)}
        if not self.remote:
            raise ValueError("A hosted game needs at least one remote seat.")
        self.bound = asyncio.Event()
        self.started = False
        self.finished = False
        self._lobby_changed = asyncio.Event()

    def lobby(self) -> dict[str, list[str]]:
        joined = [p.name for p in self.remote.values() if p.connected.is_set()]
        waiting = [p.name for p in self.remote.values() if not p.connected.is_set()]
        return {"joined": joined, "waiting_for": waiting}

    async def _broadcast(self, message: dict[str, Any]) -> None:
        for seat in self.remote.values():
            await seat.send(message)

    async def _reject(self, ws: ServerConnection, message: str) -> None:
        try:
            await ws.send(json.dumps({"type": "error", "message": message}))
            await ws.close(code=4001, reason=message[:120])
        except ConnectionClosed:
            pass

    async def _handle(self, ws: ServerConnection) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), HELLO_TIMEOUT))
        except (TimeoutError, ValueError, ConnectionClosed):
            await self._reject(ws, "Expected a hello message.")
            return
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            await self._reject(ws, "Expected a hello message.")
            return
        if not secrets.compare_digest(str(hello.get("code", "")), self.code):
            await self._reject(ws, "Wrong game code.")
            return
        seat = self.remote.get(str(hello.get("name", "")).strip().lower())
        if seat is None:
            open_seats = ", ".join(p.name for p in self.remote.values())
            await self._reject(ws, f"No remote seat by that name. Remote seats: {open_seats}.")
            return
        if self.finished:
            await self._reject(ws, "The game is over.")
            return
        try:
            last_seq = int(hello.get("last_seq", 0))
        except (TypeError, ValueError):
            last_seq = 0
        await seat.attach(ws, last_seq)
        self.log(f"{seat.name} connected.")
        self._lobby_changed.set()
        if not self.started:
            await self._broadcast({"type": "lobby", **self.lobby()})
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("type") == "reply":
                    seat.resolve(str(message.get("id")), message.get("value", ""))
        except ConnectionClosed:
            pass
        finally:
            if seat.detach(ws):
                self.log(f"{seat.name} disconnected.")
                self._lobby_changed.set()
                if not self.started:
                    await self._broadcast({"type": "lobby", **self.lobby()})

    async def run(self) -> GameResult:
        async with serve(self._handle, self.host, self.port, max_size=MAX_MESSAGE_BYTES) as server:
            sockets = list(server.sockets)
            if sockets:
                self.port = sockets[0].getsockname()[1]
            self.bound.set()
            while not all(p.connected.is_set() for p in self.remote.values()):
                self._lobby_changed.clear()
                await self._lobby_changed.wait()
            self.started = True
            self.log("Every seat is filled. The game begins.")
            await self._broadcast({"type": "start"})
            result = await Moderator(self.players, self.settings, self.listeners).run()
            self.finished = True
            await self._broadcast({"type": "game_over"})
            await asyncio.sleep(0.2)  # let the last messages leave before closing
            return result
