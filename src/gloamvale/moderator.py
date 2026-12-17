"""The deterministic moderator: setup, night, day, vote, resolution (RULES.md §3-§7).

Given the same seed and the same player answers, a game always plays out the same way.
All randomness comes from two seeded streams: one for setup/speaking order and one for
fallback choices when a player fails to answer.
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from .debrief import run_debrief
from .players.base import Player
from .protocol import (
    MODERATOR,
    PUBLIC,
    ChoiceRequest,
    Event,
    FatalPlayerError,
    Option,
    Reply,
    SpeechRequest,
)
from .resolution import Outcome, resolve
from .roles import (
    DOPPEL_IMMEDIATE,
    NIGHT_ORDER,
    TEAM,
    Role,
    describe_deck,
    recommended_deck,
    validate_deck,
)
from .table import Card, Table

EventListener = Callable[[Event], None]

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 '\-]{0,23}$")


@dataclass
class GameSettings:
    deck: list[Role] | None = None  # None: recommended_deck(len(players))
    seed: int | None = None
    discussion_rounds: int = 3
    max_speech_chars: int = 600
    decision_timeout: float | None = None  # seconds per player decision; None = wait forever
    # Skip the shuffle and deal exactly this list: players in seat order, then center 1-3.
    # Used for tests and for replaying set-up puzzles. Overrides ``deck``.
    fixed_deal: list[Role] | None = None
    # After the reveal, each player gives their take (see debrief.py). Not part of the
    # rules: it never changes the result.
    debrief: bool = True
    max_debrief_chars: int = 800


@dataclass
class Decision:
    option: Option
    reply: Reply | None
    fallback_reason: str | None = None


@dataclass
class GameResult:
    seed: int
    players: list[str]
    deck: list[Role]
    starting_roles: dict[str, Role]
    final_cards: dict[str, str]
    final_roles: dict[str, Role]
    center: list[str]
    votes: dict[str, str]
    outcome: Outcome
    events: list[Event] = field(repr=False)
    fallbacks: int = 0

    def to_dict(self) -> dict[str, Any]:
        o = self.outcome
        return {
            "seed": self.seed,
            "players": self.players,
            "deck": [r.value for r in self.deck],
            "starting_roles": {p: r.value for p, r in self.starting_roles.items()},
            "final_cards": self.final_cards,
            "final_roles": {p: r.value for p, r in self.final_roles.items()},
            "center": self.center,
            "votes": self.votes,
            "vote_counts": o.vote_counts,
            "dead": list(o.dead),
            "killed_by_hunter": [list(k) for k in o.killed_by_hunter],
            "werewolf_in_play": o.werewolf_in_play,
            "village_wins": o.village_wins,
            "werewolf_team_wins": o.werewolf_team_wins,
            "tanner_winners": list(o.tanner_winners),
            "winners": list(o.winners),
            "winning_sides": o.winning_sides(),
            "fallbacks": self.fallbacks,
        }


class Moderator:
    def __init__(
        self,
        players: Sequence[Player],
        settings: GameSettings | None = None,
        listeners: Sequence[EventListener] = (),
    ):
        self.settings = settings or GameSettings()
        self.names = [p.name for p in players]
        if len(set(self.names)) != len(self.names):
            raise ValueError(f"Player names must be unique: {self.names}")
        for name in self.names:
            if not NAME_RE.match(name):
                raise ValueError(
                    f"Bad player name {name!r}: start with a letter; letters, digits, spaces, "
                    "' and - only; at most 24 characters."
                )
        self.players = {p.name: p for p in players}
        n = len(self.names)
        if self.settings.fixed_deal:
            self.deck = validate_deck(self.settings.fixed_deal, n)
        elif self.settings.deck:
            self.deck = validate_deck(self.settings.deck, n)
        else:
            self.deck = recommended_deck(n)
        if self.settings.discussion_rounds < 0:
            raise ValueError("discussion_rounds must be >= 0")
        self.seed = (
            self.settings.seed
            if self.settings.seed is not None
            else random.SystemRandom().randrange(1, 2**31)
        )
        self._rng = random.Random(self.seed)
        self._fallback_rng = random.Random(self.seed * 7919 + 17)
        self.listeners = list(listeners)
        self.events: list[Event] = []
        self.phase = "setup"
        self.fallbacks = 0
        self.table: Table
        self.starting: dict[str, Role] = {}
        self._dealt_card: dict[str, Card] = {}
        self.doppel_player: str | None = None
        self.doppel_copied: Role | None = None
        self.night_log: list[str] = []

    # ------------------------------------------------------------------ plumbing

    async def _emit(self, kind: str, text: str, audience: str = PUBLIC, **data: Any) -> Event:
        event = Event(
            seq=len(self.events) + 1,
            phase=self.phase,
            kind=kind,
            text=text,
            audience=audience,
            data=data,
        )
        self.events.append(event)
        for listener in self.listeners:
            listener(event)
        if audience == PUBLIC:
            for name in self.names:
                await self.players[name].observe(event)
        elif audience in self.players:
            await self.players[audience].observe(event)
        return event

    async def _secret(self, text: str, **data: Any) -> None:
        """A fact only spectators see during the game; revealed in the night recap."""
        if self.phase == "night":
            self.night_log.append(text)
        await self._emit("secret", text, MODERATOR, **data)

    def _others(self, player: str) -> list[str]:
        return [p for p in self.names if p != player]

    def _awake_as(self, role: Role) -> list[str]:
        """Players who wake for ``role``: starting role holders plus a Doppelganger copy."""
        awake = [p for p in self.names if self.starting[p] is role]
        if self.doppel_copied is role and self.doppel_player is not None:
            awake.append(self.doppel_player)
        return sorted(awake, key=self.names.index)

    async def _call_player(self, coro: Any) -> Any:
        timeout = self.settings.decision_timeout
        return await (asyncio.wait_for(coro, timeout) if timeout else coro)

    async def _choose(self, player: str, request: ChoiceRequest, *, record: bool = True) -> Decision:
        reply: Reply | None = None
        reason: str | None = None
        try:
            reply = await self._call_player(self.players[player].choose(request))
        except FatalPlayerError as exc:
            raise FatalPlayerError(f"{player}: {exc}") from exc
        except Exception as exc:  # a broken player must never crash the game
            reason = f"{type(exc).__name__}: {exc}"
        option = request.find(reply.value) if reply is not None else None
        if option is None:
            if reason is None:
                reason = f"answer {reply.value if reply else None!r} is not one of the options"
            self.fallbacks += 1
            skip = request.skip_option
            if not request.required and skip is not None:
                option = skip
            else:
                choices = [o for o in request.options if o.id != "skip"] or list(request.options)
                option = self._fallback_rng.choice(choices)
        decision = Decision(option, reply, reason)
        if record:
            await self._record(player, request.kind, decision)
        return decision

    async def _record(self, player: str, what: str, decision: Decision) -> None:
        reply = decision.reply
        if reply is not None and reply.thoughts:
            await self._emit(
                "thoughts", f"{player} notes: {reply.thoughts}", MODERATOR, player=player, about=what
            )
        if decision.fallback_reason:
            await self._emit(
                "fallback",
                f"{player} gave no usable answer ({decision.fallback_reason}); "
                f"the moderator chose: {decision.option.label}",
                MODERATOR,
                player=player,
                about=what,
                reason=decision.fallback_reason,
                chosen=decision.option.id,
            )

    # ------------------------------------------------------------------ game flow

    async def run(self) -> GameResult:
        await self._setup()
        await self._night()
        await self._day()
        votes = await self._vote()
        result = await self._finish(votes)
        if self.settings.debrief:
            self.phase = "debrief"
            await run_debrief(
                self.names,
                self.players,
                self._emit,
                max_chars=self.settings.max_debrief_chars,
                timeout=self.settings.decision_timeout,
            )
            result.events = list(self.events)
        return result

    async def _setup(self) -> None:
        self.phase = "setup"
        cards = [Card(i, role) for i, role in enumerate(self.deck)]
        if not self.settings.fixed_deal:
            self._rng.shuffle(cards)
        n = len(self.names)
        self.table = Table(self.names, cards[:n], cards[n:])
        self.starting = {p: self.table.card_of(p).face for p in self.names}
        self._dealt_card = {p: self.table.card_of(p) for p in self.names}
        await self._emit(
            "setup",
            f"A game of Gloamvale begins with {n} players, in seat order: "
            f"{', '.join(self.names)}. The deck is: {describe_deck(self.deck)}. "
            f"Each player gets one card; the other 3 lie face down in the center.",
            players=list(self.names),
            deck=[r.value for r in self.deck],
            discussion_rounds=self.settings.discussion_rounds,
            seed=self.seed,
        )
        for p in self.names:
            role = self.starting[p]
            await self._emit(
                "deal",
                f"You look at your card. You are the {role.label}.",
                p,
                role=role.value,
            )
        dealt = ", ".join(f"{p}={self.starting[p].label}" for p in self.names)
        center = ", ".join(c.face.label for c in self.table.center)
        await self._secret(f"Dealt: {dealt}. Center: {center}.")

    async def _night(self) -> None:
        self.phase = "night"
        await self._emit("night_start", "Night falls. Everyone closes their eyes.")
        present = set(self.deck)
        handlers = {
            Role.DOPPELGANGER: self._doppelganger_phase,
            Role.WEREWOLF: self._werewolf_phase,
            Role.MINION: self._minion_phase,
            Role.MASON: self._mason_phase,
            Role.SEER: self._simple_phase(Role.SEER, self._seer_action),
            Role.ROBBER: self._simple_phase(Role.ROBBER, self._robber_action),
            Role.TROUBLEMAKER: self._simple_phase(Role.TROUBLEMAKER, self._troublemaker_action),
            Role.DRUNK: self._simple_phase(Role.DRUNK, self._drunk_action),
            Role.INSOMNIAC: self._simple_phase(Role.INSOMNIAC, self._insomniac_action),
        }
        for role in NIGHT_ORDER:
            if role not in present:
                continue
            await self._emit("call", f"The moderator calls the {role.label}.", role=role.value)
            await handlers[role]()
        if Role.DOPPELGANGER in present and Role.INSOMNIAC in present:
            await self._emit(
                "call", "The moderator calls the Doppelganger-Insomniac.", role="doppelganger-insomniac"
            )
            if self.doppel_copied is Role.INSOMNIAC and self.doppel_player:
                await self._insomniac_action(self.doppel_player, "Doppelganger-Insomniac")
        await self._secret(
            "End of night: "
            + ", ".join(f"{k}={v}" for k, v in self.table.snapshot().items())
            + "."
        )

    def _simple_phase(self, role: Role, action: Callable[[str, str], Any]) -> Callable[[], Any]:
        async def phase() -> None:
            for p in self.names:
                if self.starting[p] is role:
                    await action(p, role.label)

        return phase

    # ------------------------------------------------------------------ night roles

    async def _doppelganger_phase(self) -> None:
        for p in [x for x in self.names if self.starting[x] is Role.DOPPELGANGER]:
            options = [
                Option(f"copy:{q}", f"Look at {q}'s card and become that role")
                for q in self._others(p)
            ]
            request = ChoiceRequest(
                kind="night_action",
                prompt="You are the Doppelganger. Look at another player's card: you become "
                "a copy of that role for the rest of the game (its team, its win "
                "condition and its ability). Choose whose card to look at.",
                options=tuple(options),
                role=Role.DOPPELGANGER,
                acting_as="Doppelganger",
                required=True,
            )
            decision = await self._choose(p, request)
            target = decision.option.id.split(":", 1)[1]
            seen = self.table.card_of(target).face
            self.table.card_of(p).copied = seen
            self.doppel_player, self.doppel_copied = p, seen
            follow = {
                Role.WEREWOLF: " You will wake with the Werewolves.",
                Role.MINION: " You will wake with the Minion to see the Werewolves.",
                Role.MASON: " You will wake with the Masons.",
                Role.INSOMNIAC: " You will wake after the Insomniac to look at your own card.",
            }.get(seen, "")
            if seen in DOPPEL_IMMEDIATE:
                follow = f" You perform the {seen.label}'s action now."
            await self._emit(
                "night_info",
                f"You looked at {target}'s card: {seen.label}. You are now a "
                f"Doppelganger-{seen.label}: for the rest of the game you are a {seen.label}."
                + follow,
                p,
                target=target,
                copied=seen.value,
            )
            await self._secret(f"Doppelganger {p} looked at {target} and copied {seen.label}.")
            if seen in DOPPEL_IMMEDIATE:
                action = {
                    Role.SEER: self._seer_action,
                    Role.ROBBER: self._robber_action,
                    Role.TROUBLEMAKER: self._troublemaker_action,
                    Role.DRUNK: self._drunk_action,
                }[seen]
                await action(p, f"Doppelganger-{seen.label}")

    async def _werewolf_phase(self) -> None:
        wolves = self._awake_as(Role.WEREWOLF)
        for w in wolves:
            others = [x for x in wolves if x != w]
            if others:
                text = f"You open your eyes and see the other Werewolf: {', '.join(others)}."
                if len(others) > 1:
                    text = f"You open your eyes and see the other Werewolves: {', '.join(others)}."
            else:
                text = "You open your eyes. No other Werewolf is awake: you are the lone wolf."
            await self._emit("night_info", text, w, werewolves=wolves)
        await self._secret(
            f"Werewolves awake: {', '.join(wolves)}." if wolves else "No player woke as a Werewolf."
        )
        if len(wolves) == 1:
            wolf = wolves[0]
            options = [Option(f"center:{i}", f"Look at center card {i}") for i in (1, 2, 3)]
            options.append(Option("skip", "Look at nothing"))
            request = ChoiceRequest(
                kind="night_action",
                prompt="You are the only Werewolf awake. You may look at one of the three "
                "center cards.",
                options=tuple(options),
                role=Role.WEREWOLF,
                acting_as="Lone Werewolf",
                required=False,
            )
            decision = await self._choose(wolf, request)
            if decision.option.id != "skip":
                i = int(decision.option.id.split(":")[1])
                face = self.table.center_card(i).face
                await self._emit(
                    "night_info", f"You look at center card {i}: {face.label}.", wolf, center=i, saw=face.value
                )
                await self._secret(f"Lone wolf {wolf} looked at center card {i}: {face.label}.")
            else:
                await self._secret(f"Lone wolf {wolf} looked at nothing.")

    async def _minion_phase(self) -> None:
        wolves = self._awake_as(Role.WEREWOLF)
        for m in self._awake_as(Role.MINION):
            if wolves:
                text = (
                    "You open your eyes. The Werewolves raise their thumbs: "
                    f"{', '.join(wolves)}. They do not know you are the Minion."
                )
            else:
                text = (
                    "You open your eyes. No one raises a thumb: no player is a Werewolf "
                    "right now (both Werewolf cards may be in the center)."
                )
            await self._emit("night_info", text, m, werewolves=wolves)
            await self._secret(f"Minion {m} saw Werewolves: {', '.join(wolves) or 'none'}.")

    async def _mason_phase(self) -> None:
        masons = self._awake_as(Role.MASON)
        for m in masons:
            others = [x for x in masons if x != m]
            if others:
                text = f"You open your eyes and see the other Mason: {', '.join(others)}."
            else:
                text = "You open your eyes. No other Mason is awake."
            await self._emit("night_info", text, m, masons=masons)
        if masons:
            await self._secret(f"Masons awake: {', '.join(masons)}.")

    async def _seer_action(self, p: str, acting_as: str) -> None:
        options = [Option(f"player:{q}", f"Look at {q}'s card") for q in self._others(p)]
        options += [
            Option(f"center:{a}+{b}", f"Look at center cards {a} and {b}")
            for a, b in combinations((1, 2, 3), 2)
        ]
        options.append(Option("skip", "Look at nothing"))
        request = ChoiceRequest(
            kind="night_action",
            prompt=f"You are the {acting_as}. You may look at one other player's card, or at "
            "two of the three center cards.",
            options=tuple(options),
            role=Role.SEER,
            acting_as=acting_as,
            required=False,
        )
        decision = await self._choose(p, request)
        oid = decision.option.id
        if oid.startswith("player:"):
            q = oid.split(":", 1)[1]
            face = self.table.card_of(q).face
            await self._emit("night_info", f"You look at {q}'s card: {face.label}.", p, target=q, saw=face.value)
            await self._secret(f"{acting_as} {p} looked at {q}: {face.label}.")
        elif oid.startswith("center:"):
            a, b = (int(x) for x in oid.split(":")[1].split("+"))
            fa, fb = self.table.center_card(a).face, self.table.center_card(b).face
            await self._emit(
                "night_info",
                f"You look at center card {a}: {fa.label}, and center card {b}: {fb.label}.",
                p,
                center={str(a): fa.value, str(b): fb.value},
            )
            await self._secret(
                f"{acting_as} {p} looked at center {a} ({fa.label}) and {b} ({fb.label})."
            )
        else:
            await self._secret(f"{acting_as} {p} looked at nothing.")

    async def _robber_action(self, p: str, acting_as: str) -> None:
        options = [
            Option(f"rob:{q}", f"Swap your card with {q}'s card, then look at it")
            for q in self._others(p)
        ]
        options.append(Option("skip", "Do not rob anyone"))
        request = ChoiceRequest(
            kind="night_action",
            prompt=f"You are the {acting_as}. You may swap your card with another player's "
            "card and then look at your new card. You become that role (you do not "
            "perform its night action) and they become the Robber.",
            options=tuple(options),
            role=Role.ROBBER,
            acting_as=acting_as,
            required=False,
        )
        decision = await self._choose(p, request)
        if decision.option.id == "skip":
            await self._secret(f"{acting_as} {p} robbed no one.")
            return
        q = decision.option.id.split(":", 1)[1]
        self.table.swap_players(p, q)
        face = self.table.card_of(p).face
        await self._emit(
            "night_info",
            f"You swap your card with {q}'s card and look at your new card: {face.label}. "
            f"You are now the {face.label}, and {q} now holds your old card.",
            p,
            target=q,
            new_card=face.value,
        )
        await self._secret(f"{acting_as} {p} robbed {q} and is now holding {self.table.card_of(p).describe()}.")

    async def _troublemaker_action(self, p: str, acting_as: str) -> None:
        options = [
            Option(f"swap:{a}+{b}", f"Swap {a}'s and {b}'s cards")
            for a, b in combinations(self._others(p), 2)
        ]
        options.append(Option("skip", "Swap nothing"))
        request = ChoiceRequest(
            kind="night_action",
            prompt=f"You are the {acting_as}. You may swap the cards of two other players "
            "without looking at them.",
            options=tuple(options),
            role=Role.TROUBLEMAKER,
            acting_as=acting_as,
            required=False,
        )
        decision = await self._choose(p, request)
        if decision.option.id == "skip":
            await self._secret(f"{acting_as} {p} swapped nothing.")
            return
        a, b = decision.option.id.split(":", 1)[1].split("+")
        self.table.swap_players(a, b)
        await self._emit("night_info", f"You swap {a}'s and {b}'s cards without looking.", p, swapped=[a, b])
        await self._secret(f"{acting_as} {p} swapped {a} and {b}.")

    async def _drunk_action(self, p: str, acting_as: str) -> None:
        options = [Option(f"center:{i}", f"Take center card {i}") for i in (1, 2, 3)]
        request = ChoiceRequest(
            kind="night_action",
            prompt=f"You are the {acting_as}. You must swap your card with one of the center "
            "cards without looking at it. You become whatever that card is.",
            options=tuple(options),
            role=Role.DRUNK,
            acting_as=acting_as,
            required=True,
        )
        decision = await self._choose(p, request)
        i = int(decision.option.id.split(":")[1])
        self.table.swap_with_center(p, i)
        await self._emit(
            "night_info",
            f"You swap your card with center card {i} without looking at it.",
            p,
            center=i,
        )
        await self._secret(
            f"{acting_as} {p} took center card {i} ({self.table.card_of(p).describe()})."
        )

    async def _insomniac_action(self, p: str, acting_as: str) -> None:
        card = self.table.card_of(p)
        await self._emit(
            "night_info",
            f"You wake at the end of the night and look at your card: {card.face.label}.",
            p,
            saw=card.face.value,
        )
        await self._secret(f"{acting_as} {p} saw their card: {card.face.label}.")

    # ------------------------------------------------------------------ day and vote

    async def _day(self) -> None:
        self.phase = "day"
        n = len(self.names)
        rounds = self.settings.discussion_rounds
        start = self._rng.randrange(n)
        await self._emit(
            "day_start",
            f"Day breaks. There will be {rounds} round(s) of discussion; each player speaks "
            f"once per round. {self.names[start]} speaks first, then play continues in seat "
            "order; each new round starts one seat later.",
            first_speaker=self.names[start],
            rounds=rounds,
        )
        for r in range(1, rounds + 1):
            order = [self.names[(start + r - 1 + i) % n] for i in range(n)]
            await self._emit("round", f"Discussion round {r} of {rounds}.", round=r, order=order)
            for p in order:
                request = SpeechRequest(
                    round=r,
                    rounds=rounds,
                    prompt=self._speech_prompt(r, rounds),
                    max_chars=self.settings.max_speech_chars,
                )
                await self._emit("turn", f"{p} has the floor.", speaker=p, round=r)
                text, reply, reason = await self._speak(p, request)
                if reply is not None and reply.thoughts:
                    await self._emit(
                        "thoughts", f"{p} notes: {reply.thoughts}", MODERATOR, player=p, about="speech"
                    )
                if reason:
                    self.fallbacks += 1
                    await self._emit(
                        "fallback", f"{p} could not speak ({reason}).", MODERATOR, player=p, about="speech", reason=reason
                    )
                await self._emit("speech", f'{p}: "{text}"', speaker=p, round=r, said=text)

    @staticmethod
    def _speech_prompt(r: int, rounds: int) -> str:
        if r == rounds:
            return (
                f"Discussion round {r} of {rounds} (the last one before the vote). Make your "
                "final statement: who do you think everyone should vote for, and why?"
            )
        return (
            f"Discussion round {r} of {rounds}. Make your statement to the group. You may "
            "claim a role, share or invent night information, ask questions or accuse."
        )

    async def _speak(self, p: str, request: SpeechRequest) -> tuple[str, Reply | None, str | None]:
        reply: Reply | None = None
        try:
            reply = await self._call_player(self.players[p].speak(request))
        except FatalPlayerError as exc:
            raise FatalPlayerError(f"{p}: {exc}") from exc
        except Exception as exc:
            return "(stays silent)", None, f"{type(exc).__name__}: {exc}"
        text = " ".join((reply.value or "").split())
        if len(text) > request.max_chars:
            text = text[: request.max_chars - 3].rstrip() + "..."
        return (text or "(says nothing)"), reply, None

    async def _vote(self) -> dict[str, str]:
        self.phase = "vote"
        await self._emit(
            "vote_call",
            "Discussion is over. Every player now votes for one other player. All votes are "
            "revealed at the same time.",
        )

        def request_for(p: str) -> ChoiceRequest:
            return ChoiceRequest(
                kind="vote",
                prompt="Vote for one other player to eliminate. If no one gets more than one "
                "vote, nobody dies; otherwise the player(s) with the most votes die.",
                options=tuple(Option(q, f"Vote for {q}") for q in self._others(p)),
                required=True,
            )

        decisions = await asyncio.gather(
            *(self._choose(p, request_for(p), record=False) for p in self.names)
        )
        for p, decision in zip(self.names, decisions, strict=True):
            await self._record(p, "vote", decision)
        votes = {p: d.option.id for p, d in zip(self.names, decisions, strict=True)}
        await self._emit(
            "votes",
            "The votes are revealed: " + "; ".join(f"{p} votes for {votes[p]}" for p in self.names) + ".",
            votes=votes,
        )
        return votes

    # ------------------------------------------------------------------ resolution

    async def _finish(self, votes: dict[str, str]) -> GameResult:
        self.phase = "end"
        final_roles = {p: self.table.card_of(p).role for p in self.names}
        outcome = resolve(self.names, final_roles, votes)

        tally = ", ".join(f"{p}: {c}" for p, c in outcome.vote_counts.items() if c)
        if not outcome.killed_by_vote:
            death_text = f"Vote count - {tally}. No one received more than one vote, so nobody dies."
        else:
            death_text = f"Vote count - {tally}. Killed by the vote: {', '.join(outcome.killed_by_vote)}."
        for hunter, victim in outcome.killed_by_hunter:
            death_text += f" {hunter} was the Hunter and takes {victim} down too."
        await self._emit("deaths", death_text, dead=list(outcome.dead), vote_counts=outcome.vote_counts)

        lines = []
        for p in self.names:
            card = self.table.card_of(p)
            start = self.starting[p].label
            now = card.describe()
            changed = "" if card is self._dealt_card[p] else " (card changed during the night)"
            lines.append(f"{p}: started as {start}, ends as {now}{changed}")
        center = [c.describe() for c in self.table.center]
        await self._emit(
            "reveal",
            "All cards are revealed. " + "; ".join(lines) + f". Center cards: {', '.join(center)}.",
            starting={p: r.value for p, r in self.starting.items()},
            final={p: r.value for p, r in final_roles.items()},
            center=center,
        )
        if self.night_log:
            await self._emit(
                "night_recap", "What happened in the night: " + " ".join(self.night_log), steps=self.night_log
            )

        sides = outcome.winning_sides()
        if outcome.winners:
            result_text = (
                f"Winning side(s): {', '.join(sides)}. Winners: {', '.join(outcome.winners)}."
            )
        else:
            result_text = "Nobody wins."
        if not outcome.werewolf_in_play:
            result_text += " (No player ended the night as a Werewolf.)"
        teams = {p: TEAM[r].value for p, r in final_roles.items()}
        await self._emit(
            "result",
            result_text,
            winners=list(outcome.winners),
            sides=sides,
            teams=teams,
        )
        return GameResult(
            seed=self.seed,
            players=list(self.names),
            deck=list(self.deck),
            starting_roles=dict(self.starting),
            final_cards={p: self.table.card_of(p).describe() for p in self.names},
            final_roles=final_roles,
            center=center,
            votes=votes,
            outcome=outcome,
            events=list(self.events),
            fallbacks=self.fallbacks,
        )


async def play(
    players: Sequence[Player],
    settings: GameSettings | None = None,
    listeners: Sequence[EventListener] = (),
) -> GameResult:
    return await Moderator(players, settings, listeners).run()
