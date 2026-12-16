"""Vote counting, deaths and win conditions (RULES.md §6, §7). Pure functions, no I/O."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .roles import TEAM, Role, Team


@dataclass(frozen=True)
class Outcome:
    vote_counts: dict[str, int]
    killed_by_vote: tuple[str, ...]
    killed_by_hunter: tuple[tuple[str, str], ...]  # (hunter, victim)
    dead: tuple[str, ...]
    werewolf_in_play: bool
    village_wins: bool
    werewolf_team_wins: bool
    tanner_winners: tuple[str, ...]
    winners: tuple[str, ...]

    def winning_sides(self) -> list[str]:
        sides = []
        if self.village_wins:
            sides.append("Village")
        if self.werewolf_team_wins:
            sides.append("Werewolf team")
        if self.tanner_winners:
            sides.append("Tanner")
        return sides


def count_deaths(
    players: list[str], final_roles: dict[str, Role], votes: dict[str, str]
) -> tuple[dict[str, int], list[str], list[tuple[str, str]]]:
    """Return (vote counts, players killed by the vote, hunter kills)."""
    counts = Counter(votes[p] for p in players if p in votes)
    vote_counts = {p: counts.get(p, 0) for p in players}
    top = max(vote_counts.values(), default=0)
    if top <= 1:
        by_vote: list[str] = []
    else:
        by_vote = [p for p in players if vote_counts[p] == top]

    dead = list(by_vote)
    hunter_kills: list[tuple[str, str]] = []
    queue = [p for p in dead if final_roles[p] is Role.HUNTER]
    while queue:
        hunter = queue.pop(0)
        target = votes.get(hunter)
        if target is None or target in dead:
            continue
        dead.append(target)
        hunter_kills.append((hunter, target))
        if final_roles[target] is Role.HUNTER:
            queue.append(target)
    return vote_counts, by_vote, hunter_kills


def resolve(players: list[str], final_roles: dict[str, Role], votes: dict[str, str]) -> Outcome:
    vote_counts, by_vote, hunter_kills = count_deaths(players, final_roles, votes)
    dead = list(by_vote) + [victim for _, victim in hunter_kills]
    dead_set = set(dead)

    werewolf_in_play = any(final_roles[p] is Role.WEREWOLF for p in players)
    werewolf_died = any(final_roles[p] is Role.WEREWOLF for p in dead_set)
    tanner_died = any(final_roles[p] is Role.TANNER for p in dead_set)

    if werewolf_in_play:
        village_wins = werewolf_died
        werewolf_team_wins = not werewolf_died and not tanner_died
    else:
        non_minion_deaths = [p for p in dead_set if final_roles[p] is not Role.MINION]
        village_wins = not non_minion_deaths  # nobody died, or only Minions (§7.1.1)
        werewolf_team_wins = bool(non_minion_deaths) and not tanner_died

    tanner_winners = tuple(p for p in players if final_roles[p] is Role.TANNER and p in dead_set)
    winners = []
    for p in players:
        team = TEAM[final_roles[p]]
        if (
            (team is Team.VILLAGE and village_wins)
            or (team is Team.WEREWOLF and werewolf_team_wins)
            or (team is Team.TANNER and p in dead_set)
        ):
            winners.append(p)

    return Outcome(
        vote_counts=vote_counts,
        killed_by_vote=tuple(by_vote),
        killed_by_hunter=tuple(hunter_kills),
        dead=tuple(dead),
        werewolf_in_play=werewolf_in_play,
        village_wins=village_wins,
        werewolf_team_wins=werewolf_team_wins,
        tanner_winners=tanner_winners,
        winners=tuple(winners),
    )
