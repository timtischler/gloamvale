"""Whole games with random bots: invariants, determinism and failure handling."""

import asyncio
import random
from collections import Counter

import pytest

from gloamvale.moderator import GameSettings, Moderator
from gloamvale.players.base import Player
from gloamvale.players.bots import RandomBot, ScriptedPlayer
from gloamvale.protocol import Reply
from gloamvale.resolution import resolve
from gloamvale.roles import MAX_COPIES, Role, recommended_deck, validate_deck

NAMES = ["Ada", "Bram", "Cleo", "Dov", "Esme", "Finn", "Gus", "Hana", "Ivo", "Juno"]


def random_deck(rng: random.Random, n: int) -> list[Role]:
    pool = []
    for role in Role:
        pool += [role] * MAX_COPIES.get(role, 1)
    while True:
        deck = rng.sample(pool, n + 3)
        try:
            return validate_deck(deck, n)
        except ValueError:
            continue


def play(players, **kw):
    return asyncio.run(Moderator(players, GameSettings(**kw)).run())


@pytest.mark.parametrize("seed", range(300))
def test_random_games_keep_invariants(seed):
    rng = random.Random(seed)
    n = rng.randint(3, 10)
    deck = random_deck(rng, n)
    bots = [RandomBot(NAMES[i], seed=f"{seed}-{i}") for i in range(n)]
    result = play(bots, deck=deck, seed=seed, discussion_rounds=1)

    # Cards are only moved, never created or lost.
    final_faces = [c.split(" (")[0] for c in list(result.final_cards.values()) + result.center]
    assert Counter(final_faces) == Counter(r.label for r in deck)
    # Resolution matches the pure function.
    assert resolve(result.players, result.final_roles, result.votes) == result.outcome
    assert all(result.votes[p] != p for p in result.players)
    assert result.fallbacks == 0
    seqs = [e.seq for e in result.events]
    assert seqs == list(range(1, len(seqs) + 1))


def test_same_seed_same_game():
    def once():
        bots = [RandomBot(n, seed=n) for n in NAMES[:6]]
        return play(bots, seed=42, discussion_rounds=2)

    a, b = once(), once()
    assert [e.text for e in a.events] == [e.text for e in b.events]


def test_recommended_decks_are_legal():
    for n in range(3, 11):
        deck = recommended_deck(n)
        assert len(deck) == n + 3
        assert Counter(deck)[Role.MASON] in (0, 2)


class Broken(Player):
    async def choose(self, request):
        raise RuntimeError("model unavailable")

    async def speak(self, request):
        raise RuntimeError("model unavailable")


class Nonsense(Player):
    async def choose(self, request):
        return Reply("the moon")

    async def speak(self, request):
        return Reply("x" * 5000)


def test_broken_players_get_fallbacks_and_the_game_finishes():
    ps = [Broken("Ada"), Nonsense("Bram"), RandomBot("Cleo"), RandomBot("Dov")]
    result = play(ps, seed=3, discussion_rounds=1, max_speech_chars=100)
    assert result.fallbacks >= 4  # two votes + Ada's speech at least
    assert set(result.votes) == {"Ada", "Bram", "Cleo", "Dov"}
    speech = [e for e in result.events if e.kind == "speech" and e.data["speaker"] == "Bram"][0]
    assert len(speech.data["said"]) == 100
    silent = [e for e in result.events if e.kind == "speech" and e.data["speaker"] == "Ada"][0]
    assert silent.data["said"] == "(stays silent)"


def test_optional_action_falls_back_to_skip_required_to_random():
    # A is the Robber (optional) and answers nonsense: skip. B is the Drunk (required): random.
    ps = [Nonsense("A"), Nonsense("B"), ScriptedPlayer("C")]
    result = play(ps, fixed_deal=[Role(r) for r in ["robber", "drunk", "villager", "werewolf", "werewolf", "seer"]], seed=9, discussion_rounds=0)
    assert result.final_roles["A"] is Role.ROBBER
    assert result.final_roles["B"] in (Role.WEREWOLF, Role.SEER)


def test_private_events_only_reach_their_owner():
    ps = [ScriptedPlayer(n) for n in ["A", "B", "C", "D"]]
    play(ps, seed=5, discussion_rounds=1)
    for p in ps:
        for e in p.seen:
            assert e.audience in ("public", p.name)
