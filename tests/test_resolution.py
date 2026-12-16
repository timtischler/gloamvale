"""RULES.md §6 (deaths) and §7 (winning)."""

from gloamvale.resolution import resolve
from gloamvale.roles import Role

W, M, V, H, T, S = Role.WEREWOLF, Role.MINION, Role.VILLAGER, Role.HUNTER, Role.TANNER, Role.SEER
P = ["A", "B", "C", "D", "E"]


def roles(*rs):
    return dict(zip(P, rs, strict=True))


def test_nobody_gets_two_votes_nobody_dies_werewolves_win():
    out = resolve(P, roles(W, V, V, S, V), {"A": "B", "B": "C", "C": "D", "D": "E", "E": "A"})
    assert out.dead == ()
    assert out.werewolf_team_wins and not out.village_wins
    assert out.winners == ("A",)


def test_werewolf_killed_village_wins():
    out = resolve(P, roles(W, M, V, S, V), {"A": "B", "B": "C", "C": "A", "D": "A", "E": "A"})
    assert out.dead == ("A",)
    assert out.village_wins and not out.werewolf_team_wins
    assert set(out.winners) == {"C", "D", "E"}


def test_tie_kills_everyone_tied():
    out = resolve(P, roles(W, V, V, S, V), {"A": "B", "B": "A", "C": "A", "D": "B", "E": "C"})
    assert set(out.killed_by_vote) == {"A", "B"}
    assert out.village_wins


def test_minion_dies_but_no_werewolf_dies_werewolf_team_wins():
    out = resolve(P, roles(W, M, V, S, V), {"A": "B", "B": "C", "C": "B", "D": "B", "E": "A"})
    assert out.dead == ("B",)
    assert out.werewolf_team_wins and not out.village_wins
    assert set(out.winners) == {"A", "B"}


def test_hunter_takes_vote_target_down():
    out = resolve(P, roles(W, H, V, S, V), {"A": "B", "B": "A", "C": "B", "D": "B", "E": "C"})
    assert out.killed_by_vote == ("B",)
    assert out.killed_by_hunter == (("B", "A"),)
    assert out.village_wins


def test_hunter_chain_through_two_hunters():
    out = resolve(P, roles(W, H, H, S, V), {"A": "B", "B": "C", "C": "A", "D": "B", "E": "D"})
    assert out.killed_by_vote == ("B",)
    assert out.killed_by_hunter == (("B", "C"), ("C", "A"))
    assert out.village_wins


def test_tanner_dies_alone_only_tanner_wins():
    out = resolve(P, roles(W, T, V, S, V), {"A": "B", "B": "C", "C": "B", "D": "B", "E": "A"})
    assert out.dead == ("B",)
    assert not out.village_wins and not out.werewolf_team_wins
    assert out.winners == ("B",)


def test_tanner_and_werewolf_both_die():
    out = resolve(P, roles(W, T, V, S, V), {"A": "B", "B": "A", "C": "B", "D": "A", "E": "C"})
    assert set(out.dead) == {"A", "B"}
    assert out.village_wins and not out.werewolf_team_wins
    assert set(out.winners) == {"B", "C", "D", "E"}


def test_no_werewolf_in_play_nobody_dies_village_wins():
    out = resolve(P, roles(V, M, V, S, V), {"A": "B", "B": "C", "C": "D", "D": "E", "E": "A"})
    assert not out.werewolf_in_play
    assert out.village_wins and not out.werewolf_team_wins


def test_no_werewolf_in_play_villager_dies_minion_wins():
    out = resolve(P, roles(V, M, V, S, V), {"A": "C", "B": "C", "C": "D", "D": "E", "E": "A"})
    assert out.dead == ("C",)
    assert not out.village_wins and out.werewolf_team_wins
    assert out.winners == ("B",)


def test_no_werewolf_in_play_only_minion_dies_village_wins():
    out = resolve(P, roles(V, M, V, S, V), {"A": "B", "B": "C", "C": "B", "D": "E", "E": "A"})
    assert out.dead == ("B",)
    assert out.village_wins and not out.werewolf_team_wins


def test_no_werewolf_in_play_minion_and_villager_die_minion_wins():
    out = resolve(P, roles(V, M, V, S, V), {"A": "B", "B": "C", "C": "B", "D": "C", "E": "A"})
    assert set(out.dead) == {"B", "C"}
    assert out.werewolf_team_wins and not out.village_wins


def test_no_werewolf_in_play_tanner_dies_minion_does_not_win():
    out = resolve(P, roles(V, M, T, S, V), {"A": "C", "B": "C", "C": "D", "D": "E", "E": "A"})
    assert out.dead == ("C",)
    assert not out.werewolf_team_wins and not out.village_wins
    assert out.winners == ("C",)


def test_uncopied_doppelganger_counts_as_village():
    out = resolve(P, roles(W, Role.DOPPELGANGER, V, S, V), {"A": "B", "B": "A", "C": "A", "D": "A", "E": "B"})
    assert out.village_wins
    assert "B" in out.winners
