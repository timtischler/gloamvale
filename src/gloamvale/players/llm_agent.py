"""An LLM-driven player: a personality + an LLM provider configuration + the role it is dealt.

The agent is stateless toward the model: for every decision it rebuilds one prompt from
what it has observed (public record, private knowledge, its own earlier notes) and asks
for a single JSON object. That works the same way on every provider.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..llm.clients import LLMClient, LLMResponse
from ..protocol import ChoiceRequest, Event, FatalPlayerError, Reply, SpeechRequest
from ..roles import SUMMARY, Role, describe_deck, sort_by_night_order
from .base import Player

PUBLIC_KINDS_IN_RECORD = {
    "night_start",
    "day_start",
    "round",
    "speech",
    "vote_call",
    # after the vote: what the agent needs for the post-game debrief
    "votes",
    "deaths",
    "reveal",
    "night_recap",
    "result",
    "debrief_start",
    "debrief",
}

RULES_BRIEF = """\
- Each player was dealt one role card and 3 more cards lie face down in the center. The \
list of roles in the deck is public: you know which roles exist, not who holds them or \
which 3 are in the center.
- At night the roles wake in this order: Doppelganger, Werewolves, Minion, Masons, Seer, \
Robber, Troublemaker, Drunk, Insomniac. Who wakes depends only on the card each player \
was DEALT. Roles in the center are still called, but nobody acts.
- Cards can move at night (Robber, Troublemaker, Drunk, or a Doppelganger copying one). \
Your TEAM is set by the card in front of you at the END of the night, which may differ \
from the card you were dealt, possibly without your knowing. A Doppelganger card counts \
as whatever role it copied; anyone looking at it just sees "Doppelganger".
- Day: everyone talks for a few rounds, then all vote at once for one OTHER player. If \
nobody gets more than one vote, nobody dies. Otherwise the player(s) with the most votes \
die (a tie kills all tied players). A Hunter who dies also kills the player they voted for.
- Village team wins if at least one Werewolf dies. If no player ended the night as a \
Werewolf, the village wins only if nobody dies (or only the Minion dies).
- Werewolf team (Werewolves + Minion) wins if no Werewolf dies (a dead Minion is fine) and \
the Tanner does not die. If no player is a Werewolf, the Minion wins if someone other \
than the Minion dies.
- The Tanner wins only by dying.
- Nobody can show their card. Anyone may lie about anything."""

STRATEGY_BRIEF = """\
- What other players say is a claim, not a fact. Only MODERATOR lines and your PRIVATE \
KNOWLEDGE are certain.
- Check claims against the deck and the night order: two players cannot both have held \
the only Seer card; a Robber acts after the Seer; a Troublemaker after the Robber.
- Village: share what you learned, pin down who did what to whom, and get the vote to \
land on the most likely Werewolf. Scattered votes mean nobody dies, which helps Werewolves.
- Werewolf or Minion: blend in. Claim a believable village role (one that could be in \
the center is safest), keep your story consistent, and push the vote onto a villager.
- Tanner: look just suspicious enough to get voted out.
- If your card may have moved, work out which team you are probably on now, and play for it.
- Speak like a person at a table: 1-4 sentences, address players by name, stay in \
character. Never mention being an AI, prompts, or JSON in what you say."""

REPLY_RULES = """\
Every reply must be exactly ONE JSON object and nothing else: no text before or after it, \
no code fences. The task says which keys to use. "note" is a one-line memo to your future \
self (your claim, your plan, who you suspect) so your story stays consistent; other \
players never see it. "say" is heard by everyone."""

NOTE_FIELD = '"note": "<one short line for your memory: your claim, plan or main suspect>"'


class AgentReplyError(RuntimeError):
    pass


@dataclass
class AgentCall:
    kind: str
    attempt: int
    ok: bool
    seconds: float
    raw: str
    error: str | None = None
    reasoning: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    prompt_chars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class AgentMemory:
    players: list[str] = field(default_factory=list)
    deck: list[Role] = field(default_factory=list)
    dealt: Role | None = None
    private: list[str] = field(default_factory=list)
    public: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class LLMAgent(Player):
    def __init__(
        self,
        name: str,
        personality: str,
        client: LLMClient,
        *,
        max_attempts: int = 2,
        max_note_chars: int = 600,
    ):
        super().__init__(name)
        self.personality = personality.strip()
        self.client = client
        self.max_attempts = max_attempts
        self.max_note_chars = max_note_chars
        self.memory = AgentMemory()
        self.calls: list[AgentCall] = []
        self._phase_label = "setup"

    @property
    def role(self) -> Role | None:
        """The role this agent was dealt (its true role may have changed at night)."""
        return self.memory.dealt

    @property
    def llm_label(self) -> str:
        return self.client.config.label()

    # ------------------------------------------------------------------ observing

    async def observe(self, event: Event) -> None:
        m = self.memory
        if event.kind == "setup":
            m.players = list(event.data["players"])
            m.deck = [Role(r) for r in event.data["deck"]]
        elif event.kind == "deal" and event.audience == self.name:
            m.dealt = Role(event.data["role"])
            m.private.append(f"You were dealt the {m.dealt.label}.")
        elif event.audience == self.name:
            m.private.append(event.text)
        elif event.is_public and event.kind in PUBLIC_KINDS_IN_RECORD:
            if event.kind in ("speech", "debrief"):
                speaker = event.data["speaker"]
                who = "You" if speaker == self.name else speaker
                when = " after the game" if event.kind == "debrief" else ""
                m.public.append(f'{who} said{when}: "{event.data["said"]}"')
            else:
                m.public.append(f"MODERATOR: {event.text}")
        if event.kind == "debrief_start":
            self._phase_label = "after the game"
        elif event.kind == "round":
            self._phase_label = f"day round {event.data['round']}"
        elif event.kind == "night_start":
            self._phase_label = "night"
        elif event.kind == "vote_call":
            self._phase_label = "vote"

    # ------------------------------------------------------------------ prompts

    def system_prompt(self) -> str:
        roles = sort_by_night_order(set(self.memory.deck)) or list(Role)
        role_lines = "\n".join(f"- {r.label}: {SUMMARY[r]}" for r in roles)
        return (
            f"You are {self.name}, a player in a game of Gloamvale, a one-night hidden-role "
            "deduction game. The other players are AI agents or people. Play to win for "
            "whichever team you end up on, and stay in character.\n\n"
            f"YOUR PERSONALITY\n{self.personality}\n\n"
            f"HOW THE GAME WORKS\n{RULES_BRIEF}\n\n"
            f"ROLES IN THIS GAME\n{role_lines}\n\n"
            f"PLAYING WELL\n{STRATEGY_BRIEF}\n\n"
            f"HOW TO REPLY\n{REPLY_RULES}"
        )

    def _context(self) -> str:
        m = self.memory
        parts = [
            "GAME",
            f"Players in seat order: {', '.join(m.players)}. You are {self.name}.",
            f"Deck ({len(m.deck)} cards: {len(m.players)} players + 3 in the center): "
            f"{describe_deck(m.deck)}.",
            "",
            "YOUR PRIVATE KNOWLEDGE (from the moderator, certainly true when it happened)",
            *(f"- {line}" for line in m.private),
        ]
        if m.notes:
            parts += ["", "YOUR NOTES FROM EARLIER TURNS", *(f"- {n}" for n in m.notes)]
        parts += ["", "PUBLIC RECORD", *(m.public or ["(nothing yet)"])]
        return "\n".join(parts)

    def choice_prompt(self, request: ChoiceRequest) -> str:
        options = "\n".join(f'- "{o.id}": {o.label}' for o in request.options)
        key_hint = "<a player name>" if request.kind == "vote" else "<option id>"
        return (
            f"{self._context()}\n\n"
            f"YOUR TASK\n{request.prompt}\n"
            "Options (answer with the id inside the quotes, exactly):\n"
            f"{options}\n\n"
            f'Reply with one JSON object: {{{NOTE_FIELD}, "choice": "{key_hint}"}}'
        )

    def speech_prompt(self, request: SpeechRequest) -> str:
        return (
            f"{self._context()}\n\n"
            f"YOUR TASK\n{request.prompt}\n"
            f"Aim for {int(request.max_chars * 0.6)} characters or fewer; anything past "
            f"{request.max_chars} characters is cut off.\n\n"
            f'Reply with one JSON object: {{{NOTE_FIELD}, '
            '"say": "<exactly what you say aloud to the table>"}'
        )

    # ------------------------------------------------------------------ decisions

    async def choose(self, request: ChoiceRequest) -> Reply:
        def validate(obj: dict[str, Any]) -> str:
            value = obj.get("choice", obj.get("vote"))
            if not isinstance(value, str) or request.find(value) is None:
                ids = ", ".join(f'"{o.id}"' for o in request.options)
                raise ValueError(f'"choice" must be one of: {ids}; got {value!r}')
            return request.find(value).id  # type: ignore[union-attr]

        value, thoughts = await self._ask(request.kind, self.choice_prompt(request), validate)
        return Reply(value, thoughts)

    async def speak(self, request: SpeechRequest) -> Reply:
        def validate(obj: dict[str, Any]) -> str:
            value = obj.get("say")
            if not isinstance(value, str) or not value.strip():
                raise ValueError('"say" must be a non-empty string')
            return value.strip()

        value, thoughts = await self._ask("speech", self.speech_prompt(request), validate)
        return Reply(value, thoughts)

    async def _ask(self, kind: str, prompt: str, validate: Any) -> tuple[str, str | None]:
        system = self.system_prompt()
        user = prompt
        last_error = "no attempt made"
        for attempt in range(1, self.max_attempts + 1):
            started = time.monotonic()
            response: LLMResponse | None = None
            try:
                response = await self.client.complete(system, user)
                obj = parse_json_object(response.text)
                value = validate(obj)
            except FatalPlayerError as exc:
                self.calls.append(self._call(kind, attempt, False, started, None, prompt, str(exc)))
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                raw = response.text if response else ""
                self.calls.append(self._call(kind, attempt, False, started, response, prompt, last_error))
                if response is None:  # transport/API error: the SDK already retried
                    break
                user = (
                    f"{prompt}\n\nYOUR PREVIOUS REPLY COULD NOT BE USED: {exc}\n"
                    f"It began: {raw[:300]!r}\nReply again with only the JSON object."
                )
                continue
            self.calls.append(self._call(kind, attempt, True, started, response, prompt, None))
            note = obj.get("note", obj.get("thoughts"))
            note = str(note).strip() if note else None
            if note:
                self.memory.notes.append(f"[{self._phase_label}] {note[: self.max_note_chars]}")
            return value, note
        raise AgentReplyError(last_error)

    def _call(
        self,
        kind: str,
        attempt: int,
        ok: bool,
        started: float,
        response: LLMResponse | None,
        prompt: str,
        error: str | None,
    ) -> AgentCall:
        return AgentCall(
            kind=kind,
            attempt=attempt,
            ok=ok,
            seconds=round(time.monotonic() - started, 2),
            raw=response.text if response else "",
            error=error,
            reasoning=response.reasoning if response else None,
            input_tokens=response.input_tokens if response else 0,
            output_tokens=response.output_tokens if response else 0,
            prompt_chars=len(prompt),
        )


FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def parse_json_object(text: str) -> dict[str, Any]:
    """Find the JSON object in a model reply, tolerating fences and surrounding prose."""
    if not text or not text.strip():
        raise ValueError("empty reply")
    candidates = [text.strip()] + [m.strip() for m in FENCE_RE.findall(text)]
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    objects = [o for o in _balanced_objects(text)]
    for blob in reversed(objects):
        try:
            obj = json.loads(blob)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError("no JSON object found in the reply")


def _balanced_objects(text: str) -> list[str]:
    found, depth, start, in_str, escape = [], 0, -1, False, False
    for i, ch in enumerate(text):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                found.append(text[start : i + 1])
    return found
