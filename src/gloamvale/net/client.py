"""Join a hosted game from another terminal or machine.

The client is thin: every event and question from the server is handed to a local
``ConsolePlayer``, which renders it and reads the person's answer. If the connection drops,
the client reconnects and tells the server the last event it saw, so nothing is shown twice.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from ..players.console import ConsoleIO, ConsolePlayer
from ..protocol import ChoiceRequest, Event, SpeechRequest

RETRY_SECONDS = 2.0


class GameClient:
    def __init__(
        self,
        url: str,
        name: str,
        code: str,
        *,
        io: ConsoleIO | None = None,
        color: bool | None = None,
        retries: int = 30,
        say: Callable[[str], None] | None = None,
    ):
        self.url = url
        self.name = name
        self.code = code
        self.player = ConsolePlayer(name, io, color=color)
        self.retries = retries
        self.say = say or self.player.out
        self.last_seq = 0
        self._ws: ClientConnection | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._answers: dict[str, str] = {}  # answered requests, re-sent if the server asks again
        self.status: str | None = None

    async def run(self) -> int:
        """Play until the game ends. Returns 0 when the game finished, 1 on failure."""
        failures = 0
        try:
            while True:
                try:
                    async with connect(self.url, max_size=4 * 1024 * 1024) as ws:
                        self._ws = ws
                        await ws.send(
                            json.dumps(
                                {"type": "hello", "name": self.name, "code": self.code, "last_seq": self.last_seq}
                            )
                        )
                        failures = 0
                        async for raw in ws:
                            done = await self._handle(json.loads(raw))
                            if done is not None:
                                return done
                    raise ConnectionClosed(None, None)
                except (OSError, ConnectionClosed, TimeoutError) as exc:
                    self._ws = None
                    failures += 1
                    if failures > self.retries:
                        self.say(f"Could not reach the game at {self.url}.")
                        return 1
                    reason = str(exc) or type(exc).__name__
                    self.say(f"(Connection lost: {reason}. Retrying in {RETRY_SECONDS:.0f}s...)")
                    await asyncio.sleep(RETRY_SECONDS)
        finally:
            for task in self._tasks.values():
                task.cancel()

    async def _handle(self, message: dict[str, Any]) -> int | None:
        kind = message.get("type")
        if kind == "welcome":
            # Seat names match case-insensitively; use the server's spelling so private
            # events (addressed by exact seat name) are recognized as ours.
            self.name = self.player.name = str(message["name"])
            self.say(f"Connected to the game as {self.name}.")
        elif kind == "lobby":
            waiting = message.get("waiting_for") or []
            joined = ", ".join(message.get("joined") or []) or "nobody"
            if waiting:
                self.say(f"Lobby: {joined} joined; waiting for {', '.join(waiting)}.")
            else:
                self.say(f"Lobby: {joined} joined. Everyone is here.")
        elif kind == "start":
            self.say("All players are here. The game begins!")
        elif kind == "event":
            event = Event.from_dict(message["event"])
            if event.seq > self.last_seq:
                self.last_seq = event.seq
                await self.player.observe(event)
        elif kind in ("choose", "speak"):
            request_id = str(message["id"])
            if request_id in self._answers:
                await self._send_reply(request_id, self._answers[request_id])
            elif request_id not in self._tasks or self._tasks[request_id].done():
                self._tasks[request_id] = asyncio.create_task(
                    self._answer(request_id, kind, message["request"])
                )
        elif kind == "cancel":
            task = self._tasks.pop(str(message.get("id")), None)
            if task is not None and not task.done():
                task.cancel()
                self.say("\n(Time's up: the moderator decided for you.)")
        elif kind == "error":
            self.say(f"The server refused: {message.get('message')}")
            self.status = "refused"
            return 1
        elif kind == "game_over":
            self.say("\nGame over. Thanks for playing!")
            self.status = "finished"
            return 0
        return None

    async def _answer(self, request_id: str, kind: str, payload: dict[str, Any]) -> None:
        try:
            if kind == "choose":
                value = (await self.player.choose(ChoiceRequest.from_dict(payload))).value
            else:
                value = (await self.player.speak(SpeechRequest.from_dict(payload))).value
        except Exception:  # e.g. input closed: answer empty so nobody waits on us
            value = ""
        self._answers[request_id] = value
        await self._send_reply(request_id, value)

    async def _send_reply(self, request_id: str, value: str) -> None:
        ws = self._ws
        if ws is None:
            return  # sent again when the server re-asks after reconnecting
        try:
            await ws.send(json.dumps({"type": "reply", "id": request_id, "value": value}))
        except ConnectionClosed:
            pass


async def join_game(url: str, name: str, code: str, **kwargs: Any) -> int:
    return await GameClient(url, name, code, **kwargs).run()
