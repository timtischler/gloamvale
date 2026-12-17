"""A person's seat in a web game.

To the moderator a ``WebSeat`` is an ordinary ``Player``. Underneath, it forwards
``observe`` / ``choose`` / ``speak`` to the browser of whoever sits there, keeps every
event it was sent so a reloaded page can catch up, and can be handed to an AI partway
through a game (when the host kicks someone, or a person leaves).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..players.base import Player
from ..protocol import ChoiceRequest, Event, Reply, SpeechRequest

Send = Callable[[dict[str, Any]], Awaitable[None]]

TAKEOVER = object()  # resolves a waiting question when an AI takes the seat


@dataclass
class Pending:
    message: dict[str, Any]
    future: asyncio.Future[Any]
    deadline: float | None  # loop time


class WebSeat(Player):
    def __init__(self, name: str, send: Send, *, turn_seconds: float | None = None):
        super().__init__(name)
        self._send = send
        self.turn_seconds = turn_seconds or None
        self.seen: list[dict[str, Any]] = []
        self.seen_at: list[float] = []  # when each event happened (wall clock), for ordering
        self.pending: dict[str, Pending] = {}
        self.delegate: Player | None = None
        self._count = 0

    # ------------------------------------------------------------------ browser side

    def catch_up(self) -> list[dict[str, Any]]:
        """Messages that bring a freshly loaded page up to date: every event so far, then
        any question still waiting for an answer."""
        messages = [{"type": "event", "event": e, "at": at} for e, at in zip(self.seen, self.seen_at, strict=True)]
        for pending in self.pending.values():
            if not pending.future.done():
                messages.append(self._with_time_left(pending))
        return messages

    def resolve(self, request_id: str, value: Any) -> bool:
        pending = self.pending.get(request_id)
        if pending is None or pending.future.done():
            return False
        pending.future.set_result(value)
        return True

    async def hand_to(self, agent: Player) -> None:
        """Let ``agent`` play this seat from now on. It first sees everything the seat
        has seen, so it knows its card, its night and the discussion so far."""
        self._send = _nowhere
        i = 0
        while i < len(self.seen):
            await agent.observe(Event.from_dict(self.seen[i]))
            i += 1
        self.delegate = agent  # no await since the last replayed event: nothing is missed
        for pending in list(self.pending.values()):
            if not pending.future.done():
                pending.future.set_result(TAKEOVER)

    # ------------------------------------------------------------------ Player interface

    async def observe(self, event: Event) -> None:
        self.seen.append(event.to_dict())
        self.seen_at.append(time.time())
        if self.delegate is not None:
            await self.delegate.observe(event)
        else:
            await self._send({"type": "event", "event": self.seen[-1], "at": self.seen_at[-1]})

    async def choose(self, request: ChoiceRequest) -> Reply:
        while True:
            if self.delegate is not None:
                return await self.delegate.choose(request)
            value = await self._ask("choose", request.to_dict())
            if value is not TAKEOVER:
                return Reply(str(value))

    async def speak(self, request: SpeechRequest) -> Reply:
        while True:
            if self.delegate is not None:
                return await self.delegate.speak(request)
            value = await self._ask("speak", request.to_dict())
            if value is not TAKEOVER:
                return Reply(str(value))

    # ------------------------------------------------------------------ plumbing

    def _with_time_left(self, pending: Pending) -> dict[str, Any]:
        message = dict(pending.message)
        if pending.deadline is not None:
            left = pending.deadline - asyncio.get_running_loop().time()
            message["seconds_left"] = max(0.0, round(left, 1))
        return message

    async def _ask(self, kind: str, payload: dict[str, Any]) -> Any:
        self._count += 1
        request_id = f"{kind}-{self._count}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        deadline = loop.time() + self.turn_seconds if self.turn_seconds else None
        pending = Pending({"type": kind, "id": request_id, "request": payload}, future, deadline)
        self.pending[request_id] = pending
        try:
            await self._send(self._with_time_left(pending))
            if self.turn_seconds:
                return await asyncio.wait_for(future, self.turn_seconds)
            return await future
        except TimeoutError:
            await self._send({"type": "cancel", "id": request_id, "reason": "time"})
            raise TimeoutError("ran out of time") from None
        except asyncio.CancelledError:
            await self._send({"type": "cancel", "id": request_id})
            raise
        finally:
            self.pending.pop(request_id, None)


async def _nowhere(message: dict[str, Any]) -> None:
    return None
