"""Non-LLM players: a seeded random bot (for simulations) and a scripted player (for tests)."""

from __future__ import annotations

import random
from collections.abc import Callable

from ..protocol import ChoiceRequest, Event, Reply, SpeechRequest
from ..roles import TEAM, Role, Team
from .base import Player


class RandomBot(Player):
    """Picks random legal options. Claims its starting role truthfully if it starts on the
    Village team; otherwise claims a random Village role from the deck."""

    def __init__(self, name: str, seed: int | str | None = None):
        super().__init__(name)
        self.rng = random.Random(seed if seed is not None else name)
        self.role: Role | None = None
        self.deck: list[Role] = []
        self.private: list[str] = []
        self._claim: str | None = None

    async def observe(self, event: Event) -> None:
        if event.kind == "setup":
            self.deck = [Role(r) for r in event.data["deck"]]
        elif event.kind == "deal" and event.audience == self.name:
            self.role = Role(event.data["role"])
        elif event.audience == self.name:
            self.private.append(event.text)

    async def choose(self, request: ChoiceRequest) -> Reply:
        return Reply(self.rng.choice(request.options).id)

    async def speak(self, request: SpeechRequest) -> Reply:
        if request.kind == "debrief":
            return Reply("")  # bots pass after the game
        if self._claim is None:
            if self.role is not None and TEAM[self.role] is Team.VILLAGE:
                self._claim = self.role.label
            else:
                village = [r for r in self.deck if TEAM[r] is Team.VILLAGE] or [Role.VILLAGER]
                self._claim = self.rng.choice(village).label
        if request.round == 1:
            return Reply(f"I'm the {self._claim}.")
        return Reply(f"I still say I'm the {self._claim}.")


ChoicePolicy = Callable[[ChoiceRequest], str]


class ScriptedPlayer(Player):
    """Answers from a script, for tests.

    ``night`` maps an ``acting_as`` label (e.g. "Seer", "Doppelganger-Robber") to an option id.
    ``vote`` is the name to vote for. Missing entries fall back to ``default`` or "skip".
    """

    def __init__(
        self,
        name: str,
        night: dict[str, str] | None = None,
        vote: str | None = None,
        default: ChoicePolicy | None = None,
        say: str = "...",
    ):
        super().__init__(name)
        self.night = night or {}
        self.vote_for = vote
        self.default = default
        self.say = say
        self.seen: list[Event] = []
        self.requests: list[ChoiceRequest] = []

    async def observe(self, event: Event) -> None:
        self.seen.append(event)

    def private_texts(self) -> list[str]:
        return [e.text for e in self.seen if e.audience == self.name]

    async def choose(self, request: ChoiceRequest) -> Reply:
        self.requests.append(request)
        if request.kind == "vote" and self.vote_for is not None:
            return Reply(self.vote_for)
        if request.acting_as in self.night:
            return Reply(self.night[request.acting_as])
        if self.default is not None:
            return Reply(self.default(request))
        return Reply("skip" if request.skip_option else request.options[0].id)

    async def speak(self, request: SpeechRequest) -> Reply:
        return Reply(self.say)
