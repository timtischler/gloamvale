"""The player interface the moderator talks to. Implement this for bots, LLM agents,
console players or network clients."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..protocol import ChoiceRequest, Event, Reply, SpeechRequest


class Player(ABC):
    def __init__(self, name: str):
        self.name = name

    async def observe(self, event: Event) -> None:  # noqa: B027 - optional hook
        """Receive a public event or one addressed privately to this player."""

    @abstractmethod
    async def choose(self, request: ChoiceRequest) -> Reply:
        """Return a Reply whose ``value`` is one of ``request.options`` ids."""

    @abstractmethod
    async def speak(self, request: SpeechRequest) -> Reply:
        """Return a Reply whose ``value`` is what this player says aloud."""
