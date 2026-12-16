"""Physical state of the game: who holds which card, and the three center cards."""

from __future__ import annotations

from dataclasses import dataclass

from .roles import TEAM, Role, Team


@dataclass
class Card:
    id: int
    face: Role  # what anyone looking at the card sees
    copied: Role | None = None  # set on the Doppelganger card once it copies a role

    @property
    def role(self) -> Role:
        """The role the holder actually is (RULES.md §4.1: the copy travels with the card)."""
        if self.face is Role.DOPPELGANGER and self.copied is not None:
            return self.copied
        return self.face

    @property
    def team(self) -> Team:
        return TEAM[self.role]

    def describe(self) -> str:
        if self.face is Role.DOPPELGANGER and self.copied is not None:
            return f"Doppelganger (copied {self.copied.label})"
        return self.face.label


class Table:
    def __init__(self, players: list[str], hands: list[Card], center: list[Card]):
        if len(players) != len(hands):
            raise ValueError("one card per player")
        self.players = list(players)
        self._hands: dict[str, Card] = dict(zip(players, hands, strict=True))
        self.center: list[Card] = list(center)

    def card_of(self, player: str) -> Card:
        return self._hands[player]

    def center_card(self, index: int) -> Card:
        """``index`` is 1-based, as players see it."""
        return self.center[index - 1]

    def swap_players(self, a: str, b: str) -> None:
        if a == b:
            raise ValueError("cannot swap a player with themselves")
        self._hands[a], self._hands[b] = self._hands[b], self._hands[a]

    def swap_with_center(self, player: str, index: int) -> None:
        i = index - 1
        self._hands[player], self.center[i] = self.center[i], self._hands[player]

    def all_cards(self) -> list[Card]:
        return [self._hands[p] for p in self.players] + list(self.center)

    def snapshot(self) -> dict[str, str]:
        out = {p: self._hands[p].describe() for p in self.players}
        for i, card in enumerate(self.center, start=1):
            out[f"center {i}"] = card.describe()
        return out
