"""Messages exchanged between the moderator and players.

The moderator never calls into a player for anything except these three things:

- ``observe(event)``: a public or private event the player is allowed to see.
- ``choose(ChoiceRequest)``: pick one option id from a fixed list (night actions, votes).
- ``speak(SpeechRequest)``: say something during the day.

Every option is enumerated by the moderator, so a player can never request an illegal
move. That keeps the moderator deterministic and makes LLM, bot, console and network
players interchangeable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .roles import Role

# Event audiences. A player's name means "private to that player".
PUBLIC = "public"
MODERATOR = "moderator"  # spectator/god view only: hidden facts, agent thoughts, fallbacks


class FatalPlayerError(RuntimeError):
    """A failure that will repeat on every call (bad credentials, unknown model, invalid
    request settings). The moderator stops the game instead of substituting a fallback."""


@dataclass(frozen=True)
class Event:
    seq: int
    phase: str  # setup | night | day | vote | end
    kind: str
    text: str
    audience: str = PUBLIC
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def is_public(self) -> bool:
        return self.audience == PUBLIC

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "phase": self.phase,
            "kind": self.kind,
            "audience": self.audience,
            "text": self.text,
            "data": self.data,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Event:
        return cls(
            seq=int(d["seq"]),
            phase=str(d["phase"]),
            kind=str(d["kind"]),
            text=str(d["text"]),
            audience=str(d.get("audience", PUBLIC)),
            data=dict(d.get("data") or {}),
        )


@dataclass(frozen=True)
class Option:
    id: str
    label: str


@dataclass(frozen=True)
class ChoiceRequest:
    kind: str  # night_action | vote
    prompt: str
    options: tuple[Option, ...]
    role: Role | None = None  # the role being acted as (night only)
    acting_as: str | None = None  # e.g. "Doppelganger-Seer"
    required: bool = True  # False means a "skip" option exists and is the safe fallback

    def find(self, answer: str | None) -> Option | None:
        """Match an answer to an option by id, then by label, ignoring case and quotes."""
        if answer is None:
            return None
        norm = _norm(answer)
        for opt in self.options:
            if _norm(opt.id) == norm:
                return opt
        for opt in self.options:
            if _norm(opt.label) == norm:
                return opt
        return None

    @property
    def skip_option(self) -> Option | None:
        for opt in self.options:
            if opt.id == "skip":
                return opt
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "prompt": self.prompt,
            "options": [{"id": o.id, "label": o.label} for o in self.options],
            "role": self.role.value if self.role else None,
            "acting_as": self.acting_as,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ChoiceRequest:
        return cls(
            kind=str(d["kind"]),
            prompt=str(d["prompt"]),
            options=tuple(Option(str(o["id"]), str(o["label"])) for o in d["options"]),
            role=Role(d["role"]) if d.get("role") else None,
            acting_as=d.get("acting_as"),
            required=bool(d.get("required", True)),
        )


@dataclass(frozen=True)
class SpeechRequest:
    round: int  # 1-based; 0 for the post-game debrief
    rounds: int
    prompt: str
    max_chars: int
    kind: str = "discussion"  # discussion | debrief (after the game; empty reply = pass)

    def to_dict(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "rounds": self.rounds,
            "prompt": self.prompt,
            "max_chars": self.max_chars,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpeechRequest:
        return cls(
            int(d["round"]),
            int(d["rounds"]),
            str(d["prompt"]),
            int(d["max_chars"]),
            str(d.get("kind", "discussion")),
        )


@dataclass
class Reply:
    """A player's answer. ``thoughts`` is private reasoning shown only to spectators."""

    value: str
    thoughts: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def _norm(text: str) -> str:
    return " ".join(text.strip().strip("\"'`").lower().split())
