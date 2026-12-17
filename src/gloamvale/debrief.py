"""After the reveal, each player gives their take on the game, in seat order.

Speaking in turn (not all at once) lets later players answer earlier ones. An empty reply
means the player passes; bots pass, people may type something or press Enter.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from .players.base import Player
from .protocol import FatalPlayerError, SpeechRequest

DEBRIEF_PROMPT = (
    "The game is over and every card has been revealed: see the end of the public record "
    "for the final cards, the night's actions, the votes and who won. Give the table your "
    "take, in character. Say which card you ended up holding and whether that surprised "
    "you, what you did and why, what you read right or wrong about the others, and the "
    "moment you think decided the game. Bluffs can be dropped now. You may answer what "
    "other players have said after the game."
)

Emit = Callable[..., Awaitable[Any]]


async def run_debrief(
    names: Sequence[str],
    players: Mapping[str, Player],
    emit: Emit,
    *,
    max_chars: int = 800,
    timeout: float | None = None,
) -> list[tuple[str, str]]:
    """Ask each player for their take and emit each answer as a public ``debrief`` event.

    ``emit(kind, text, **data)`` must deliver public events to every player.
    """
    await emit(
        "debrief_start",
        "The game is over. Each player now gives their take, in seat order.",
    )
    takes: list[tuple[str, str]] = []
    for name in names:
        request = SpeechRequest(round=0, rounds=0, prompt=DEBRIEF_PROMPT, max_chars=max_chars, kind="debrief")
        await emit("turn", f"{name} has the floor.", speaker=name, round=0)
        try:
            coro = players[name].speak(request)
            reply = await (asyncio.wait_for(coro, timeout) if timeout else coro)
        except (Exception, FatalPlayerError):
            continue  # the game is over; a failed take is simply skipped
        text = " ".join((reply.value or "").split())
        if not text:
            continue
        if len(text) > max_chars:
            text = text[: max_chars - 3].rstrip() + "..."
        takes.append((name, text))
        await emit("debrief", f'{name}: "{text}"', speaker=name, said=text)
    return takes
