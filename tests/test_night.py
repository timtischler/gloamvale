"""RULES.md §4 (night actions), using fixed deals and scripted players."""

from conftest import run_game

from gloamvale.players.bots import ScriptedPlayer
from gloamvale.roles import Role


def players(*names, **scripts):
    return [ScriptedPlayer(n, night=scripts.get(n, {})) for n in names]


def private(moderator, name):
    return [e.text for e in moderator.events if e.audience == name]


def test_robber_takes_werewolf_card():
    ps = players("A", "B", "C", A={"Robber": "rob:B"})
    result, mod = run_game(ps, ["robber", "werewolf", "villager", "werewolf", "seer", "troublemaker"])
    assert result.final_roles == {"A": Role.WEREWOLF, "B": Role.ROBBER, "C": Role.VILLAGER}
    assert any("look at your new card: Werewolf" in t for t in private(mod, "A"))
    # B started as the only werewolf, so B woke alone; the robbery comes later.
    assert any("lone wolf" in t for t in private(mod, "B"))


def test_troublemaker_swaps_two_other_players():
    ps = players("A", "B", "C", A={"Troublemaker": "swap:B+C"})
    result, _ = run_game(ps, ["troublemaker", "werewolf", "seer", "villager", "werewolf", "robber"])
    assert result.final_roles == {"A": Role.TROUBLEMAKER, "B": Role.SEER, "C": Role.WEREWOLF}


def test_drunk_swaps_with_center_without_looking():
    ps = players("A", "B", "C", A={"Drunk": "center:2"})
    result, mod = run_game(ps, ["drunk", "werewolf", "seer", "villager", "tanner", "robber"])
    assert result.final_roles["A"] is Role.TANNER
    assert result.center == ["Villager", "Drunk", "Robber"]
    assert not any("Tanner" in t for t in private(mod, "A"))


def test_insomniac_sees_card_after_being_robbed():
    ps = players("A", "B", "C", A={"Robber": "rob:B"})
    _, mod = run_game(ps, ["robber", "insomniac", "werewolf", "villager", "werewolf", "seer"])
    assert any("look at your card: Robber" in t for t in private(mod, "B"))


def test_seer_looks_at_player_or_two_center_cards():
    ps = players("A", "B", "C", A={"Seer": "center:1+3"})
    _, mod = run_game(ps, ["seer", "werewolf", "villager", "robber", "werewolf", "drunk"])
    assert any("center card 1: Robber, and center card 3: Drunk" in t for t in private(mod, "A"))

    ps = players("A", "B", "C", A={"Seer": "player:B"})
    _, mod = run_game(ps, ["seer", "werewolf", "villager", "robber", "werewolf", "drunk"])
    assert any("B's card: Werewolf" in t for t in private(mod, "A"))


def test_werewolves_see_each_other_and_minion_sees_them():
    ps = players("A", "B", "C", "D")
    _, mod = run_game(ps, ["werewolf", "minion", "werewolf", "villager", "seer", "robber", "drunk"])
    assert any("other Werewolf: C" in t for t in private(mod, "A"))
    assert any("other Werewolf: A" in t for t in private(mod, "C"))
    assert any("thumbs: A, C" in t for t in private(mod, "B"))
    assert not any("Minion" in t and "B" in t for t in private(mod, "A"))


def test_lone_wolf_may_look_at_a_center_card():
    ps = players("A", "B", "C", A={"Lone Werewolf": "center:3"})
    _, mod = run_game(ps, ["werewolf", "seer", "villager", "robber", "drunk", "werewolf"])
    assert any("center card 3: Werewolf" in t for t in private(mod, "A"))


def test_minion_with_no_werewolves_among_players():
    ps = players("A", "B", "C")
    _, mod = run_game(ps, ["minion", "seer", "villager", "werewolf", "werewolf", "robber"])
    assert any("No one raises a thumb" in t for t in private(mod, "A"))


def test_masons_see_each_other_and_a_single_mason_sees_nobody():
    ps = players("A", "B", "C")
    _, mod = run_game(ps, ["mason", "mason", "werewolf", "seer", "villager", "robber"])
    assert any("other Mason: B" in t for t in private(mod, "A"))
    ps = players("A", "B", "C")
    _, mod = run_game(ps, ["mason", "seer", "werewolf", "mason", "villager", "robber"])
    assert any("No other Mason" in t for t in private(mod, "A"))


def test_actions_follow_starting_roles_not_new_cards():
    # A robs the Seer card from B, but A does not get a Seer look; B still acts as Seer.
    ps = players("A", "B", "C", A={"Robber": "rob:B"}, B={"Seer": "player:C"})
    _, mod = run_game(ps, ["robber", "seer", "werewolf", "villager", "werewolf", "drunk"])
    assert any("C's card: Werewolf" in t for t in private(mod, "B"))
    a_requests = [r.acting_as for r in ps[0].requests if r.kind == "night_action"]
    assert a_requests == ["Robber"]


# ---------------------------------------------------------------- Doppelganger (§4.1)


def test_doppelganger_copies_robber_and_acts_immediately():
    ps = players(
        "D", "R", "W",
        D={"Doppelganger": "copy:R", "Doppelganger-Robber": "rob:W"},
        R={"Robber": "rob:W"},
    )
    result, mod = run_game(ps, ["doppelganger", "robber", "werewolf", "villager", "seer", "drunk"])
    # D took the Werewolf. W got the Doppelganger card (a Robber copy), which R then stole.
    assert result.final_roles == {"D": Role.WEREWOLF, "R": Role.ROBBER, "W": Role.ROBBER}
    assert any("look at your new card: Doppelganger" in t for t in private(mod, "R"))
    assert result.final_cards["R"] == "Doppelganger (copied Robber)"


def test_doppelganger_werewolf_wakes_with_werewolves():
    ps = players("D", "W", "M", "V", D={"Doppelganger": "copy:W"})
    result, mod = run_game(ps, ["doppelganger", "werewolf", "minion", "villager", "seer", "werewolf", "robber"])
    assert any("other Werewolf: W" in t for t in private(mod, "D"))
    assert any("other Werewolf: D" in t for t in private(mod, "W"))
    assert any("thumbs: D, W" in t for t in private(mod, "M"))
    assert result.final_roles["D"] is Role.WEREWOLF


def test_robber_stealing_doppel_werewolf_becomes_werewolf():
    ps = players("D", "W", "R", D={"Doppelganger": "copy:W"}, R={"Robber": "rob:D"})
    result, mod = run_game(ps, ["doppelganger", "werewolf", "robber", "villager", "seer", "drunk"])
    assert result.final_roles == {"D": Role.ROBBER, "W": Role.WEREWOLF, "R": Role.WEREWOLF}
    assert any("look at your new card: Doppelganger" in t for t in private(mod, "R"))


def test_doppelganger_minion_sees_werewolves():
    ps = players("D", "M", "W", D={"Doppelganger": "copy:M"})
    _, mod = run_game(ps, ["doppelganger", "minion", "werewolf", "villager", "seer", "drunk"])
    assert any("thumbs: W" in t for t in private(mod, "D"))


def test_doppelganger_mason_wakes_with_mason():
    ps = players("D", "M", "W", D={"Doppelganger": "copy:M"})
    _, mod = run_game(ps, ["doppelganger", "mason", "werewolf", "villager", "seer", "drunk"])
    assert any("other Mason: M" in t for t in private(mod, "D"))
    assert any("other Mason: D" in t for t in private(mod, "M"))


def test_doppelganger_insomniac_looks_last():
    ps = players("D", "I", "R", D={"Doppelganger": "copy:I"}, R={"Robber": "rob:D"})
    _, mod = run_game(ps, ["doppelganger", "insomniac", "robber", "werewolf", "werewolf", "seer"])
    texts = private(mod, "D")
    assert any("look at your card: Robber" in t for t in texts)
    order = [e.text for e in mod.events if e.kind == "call"]
    assert order[-1] == "The moderator calls the Doppelganger-Insomniac."


def test_doppelganger_drunk_moves_doppel_card_to_center():
    ps = players("D", "K", "W", D={"Doppelganger": "copy:K", "Doppelganger-Drunk": "center:1"}, K={"Drunk": "center:2"})
    result, _ = run_game(ps, ["doppelganger", "drunk", "werewolf", "seer", "werewolf", "villager"])
    assert result.final_roles["D"] is Role.SEER
    assert result.final_roles["K"] is Role.WEREWOLF
    assert result.center[0] == "Doppelganger (copied Drunk)"


def test_doppelganger_troublemaker_and_seer():
    ps = players("D", "T", "A", "B", D={"Doppelganger": "copy:T", "Doppelganger-Troublemaker": "swap:A+B"})
    result, _ = run_game(ps, ["doppelganger", "troublemaker", "werewolf", "villager", "seer", "werewolf", "drunk"])
    assert result.final_roles["A"] is Role.VILLAGER and result.final_roles["B"] is Role.WEREWOLF

    ps = players("D", "S", "W", D={"Doppelganger": "copy:S", "Doppelganger-Seer": "center:2+3"})
    _, mod = run_game(ps, ["doppelganger", "seer", "werewolf", "villager", "robber", "drunk"])
    assert any("center card 2: Robber, and center card 3: Drunk" in t for t in private(mod, "D"))


def test_drunk_taking_uncopied_doppelganger_is_village():
    ps = players("K", "W", "S", K={"Drunk": "center:1"}, W={"Lone Werewolf": "skip"})
    result, _ = run_game(ps, ["drunk", "werewolf", "seer", "doppelganger", "werewolf", "villager"])
    assert result.final_roles["K"] is Role.DOPPELGANGER
    assert result.to_dict()  # serializable


def test_center_roles_are_still_called():
    ps = players("A", "B", "C")
    _, mod = run_game(ps, ["villager", "werewolf", "villager", "seer", "werewolf", "robber"])
    calls = [e.data["role"] for e in mod.events if e.kind == "call"]
    assert calls == ["werewolf", "seer", "robber"]
