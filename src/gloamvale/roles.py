"""Roles, teams, night order and deck rules (RULES.md §1, §2, §4, §8, §9)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from enum import StrEnum


class Role(StrEnum):
    DOPPELGANGER = "doppelganger"
    WEREWOLF = "werewolf"
    MINION = "minion"
    MASON = "mason"
    SEER = "seer"
    ROBBER = "robber"
    TROUBLEMAKER = "troublemaker"
    DRUNK = "drunk"
    INSOMNIAC = "insomniac"
    VILLAGER = "villager"
    HUNTER = "hunter"
    TANNER = "tanner"

    @property
    def label(self) -> str:
        return self.value.capitalize()


class Team(StrEnum):
    VILLAGE = "village"
    WEREWOLF = "werewolf"
    TANNER = "tanner"


# An uncopied Doppelganger card is Village with no ability (RULES.md §2, §7.1.3).
TEAM: dict[Role, Team] = {
    Role.DOPPELGANGER: Team.VILLAGE,
    Role.WEREWOLF: Team.WEREWOLF,
    Role.MINION: Team.WEREWOLF,
    Role.MASON: Team.VILLAGE,
    Role.SEER: Team.VILLAGE,
    Role.ROBBER: Team.VILLAGE,
    Role.TROUBLEMAKER: Team.VILLAGE,
    Role.DRUNK: Team.VILLAGE,
    Role.INSOMNIAC: Team.VILLAGE,
    Role.VILLAGER: Team.VILLAGE,
    Role.HUNTER: Team.VILLAGE,
    Role.TANNER: Team.TANNER,
}

NIGHT_ORDER: tuple[Role, ...] = (
    Role.DOPPELGANGER,
    Role.WEREWOLF,
    Role.MINION,
    Role.MASON,
    Role.SEER,
    Role.ROBBER,
    Role.TROUBLEMAKER,
    Role.DRUNK,
    Role.INSOMNIAC,
)

# Roles a Doppelganger performs immediately on its own turn (RULES.md §4.1).
DOPPEL_IMMEDIATE: frozenset[Role] = frozenset(
    {Role.SEER, Role.ROBBER, Role.TROUBLEMAKER, Role.DRUNK}
)

MAX_COPIES: dict[Role, int] = {Role.WEREWOLF: 2, Role.MASON: 2, Role.VILLAGER: 3}

SUMMARY: dict[Role, str] = {
    Role.DOPPELGANGER: "Night 1: looks at another player's card and becomes that role "
    "(acting at once if it is Seer, Robber, Troublemaker or Drunk).",
    Role.WEREWOLF: "Werewolf team. Night 2: learns the other Werewolves; a lone wolf "
    "may look at one center card.",
    Role.MINION: "Werewolf team. Night 3: learns who the Werewolves are (they do not "
    "know the Minion). Wins with the Werewolves even if it dies.",
    Role.MASON: "Village. Night 4: learns who the other Masons are.",
    Role.SEER: "Village. Night 5: may look at one other player's card or two center cards.",
    Role.ROBBER: "Village. Night 6: may swap cards with another player and look at "
    "the new card, becoming that role (without its night action).",
    Role.TROUBLEMAKER: "Village. Night 7: may swap two other players' cards without "
    "looking.",
    Role.DRUNK: "Village. Night 8: must swap own card with a center card without "
    "looking, becoming that unknown role.",
    Role.INSOMNIAC: "Village. Night 9: looks at own card to see whether it changed.",
    Role.VILLAGER: "Village. No night action.",
    Role.HUNTER: "Village. If the Hunter dies, the player the Hunter voted for also dies.",
    Role.TANNER: "Own team. Wins only if the Tanner dies; a Tanner death stops the "
    "Werewolf team from winning.",
}

RECOMMENDED_ORDER: tuple[Role, ...] = (
    Role.WEREWOLF,
    Role.WEREWOLF,
    Role.SEER,
    Role.ROBBER,
    Role.TROUBLEMAKER,
    Role.VILLAGER,
    Role.DRUNK,
    Role.INSOMNIAC,
    Role.MINION,
    Role.MASON,
    Role.MASON,
    Role.HUNTER,
    Role.TANNER,
    Role.DOPPELGANGER,
    Role.VILLAGER,
    Role.VILLAGER,
)

MIN_PLAYERS = 3
MAX_PLAYERS = 10
CENTER_SIZE = 3


class DeckError(ValueError):
    pass


def parse_role(value: str | Role) -> Role:
    if isinstance(value, Role):
        return value
    key = value.strip().lower().replace("-", "").replace(" ", "").replace("_", "")
    for role in Role:
        if role.value == key:
            return role
    raise DeckError(f"Unknown role {value!r}. Known roles: {', '.join(r.value for r in Role)}")


def validate_deck(deck: Iterable[Role], n_players: int) -> list[Role]:
    deck = [parse_role(r) for r in deck]
    if not MIN_PLAYERS <= n_players <= MAX_PLAYERS:
        raise DeckError(f"Gloamvale needs {MIN_PLAYERS}-{MAX_PLAYERS} players, got {n_players}.")
    if len(deck) != n_players + CENTER_SIZE:
        raise DeckError(
            f"Deck must have players + {CENTER_SIZE} = {n_players + CENTER_SIZE} cards, "
            f"got {len(deck)}."
        )
    for role, count in Counter(deck).items():
        limit = MAX_COPIES.get(role, 1)
        if count > limit:
            raise DeckError(f"At most {limit} {role.label} card(s) allowed, got {count}.")
    return deck


def recommended_deck(n_players: int) -> list[Role]:
    """Take roles from RECOMMENDED_ORDER, adding Masons only as a pair (RULES.md §9)."""
    size = n_players + CENTER_SIZE
    deck: list[Role] = []
    skip_masons = False
    for role in RECOMMENDED_ORDER:
        if len(deck) == size:
            break
        if role is Role.MASON:
            first_mason = Role.MASON not in deck
            if skip_masons or (first_mason and size - len(deck) < 2):
                skip_masons = True
                continue
        deck.append(role)
    return validate_deck(deck, n_players)


def sort_by_night_order(roles: Iterable[Role]) -> list[Role]:
    order = {r: i for i, r in enumerate(list(NIGHT_ORDER) + [r for r in Role if r not in NIGHT_ORDER])}
    return sorted(roles, key=lambda r: order[r])


def describe_deck(deck: Iterable[Role]) -> str:
    counts = Counter(deck)
    parts = []
    for role in sort_by_night_order(counts):
        n = counts[role]
        parts.append(role.label if n == 1 else f"{role.label} x{n}")
    return ", ".join(parts)
