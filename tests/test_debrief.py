"""The post-game debrief: live, at the console, and on a saved game."""

import asyncio
import json

from test_console import Keyboard

from gloamvale.cli import write_run
from gloamvale.gameconfig import parse_config
from gloamvale.llm.clients import make_client
from gloamvale.llm.config import build_llm_config
from gloamvale.moderator import GameSettings, Moderator
from gloamvale.players.bots import RandomBot
from gloamvale.players.console import ConsoleIO, ConsolePlayer
from gloamvale.players.llm_agent import LLMAgent
from gloamvale.postgame import debrief_saved_run
from gloamvale.roles import Role

DEAL = [Role(r) for r in ["seer", "werewolf", "villager", "robber", "werewolf", "drunk", "troublemaker"]]


def agent(name):
    return LLMAgent(name, "Test personality.", make_client(build_llm_config({"provider": "mock", "model": "mock"})))


def play(players, **kw):
    settings = GameSettings(fixed_deal=DEAL, discussion_rounds=1, seed=1, **kw)
    return asyncio.run(Moderator(players, settings).run())


def test_agents_give_their_take_after_the_reveal_and_bots_pass():
    players = [agent("Ada"), agent("Bram"), RandomBot("Cleo"), agent("Dov")]
    result = play(players)
    kinds = [e.kind for e in result.events]
    assert kinds.index("debrief_start") > kinds.index("result")
    takes = [e for e in result.events if e.kind == "debrief"]
    assert [e.data["speaker"] for e in takes] == ["Ada", "Bram", "Dov"]
    # Each agent was shown the full reveal before speaking, and later agents hear earlier takes.
    dov = players[3]
    record = "\n".join(dov.memory.public)
    assert "All cards are revealed" in record and "What happened in the night" in record
    assert 'Ada said after the game: "' in record
    assert result.fallbacks == 0


def test_debrief_can_be_turned_off():
    result = play([agent("Ada"), agent("Bram"), agent("Cleo"), agent("Dov")], debrief=False)
    assert not any(e.kind.startswith("debrief") for e in result.events)


def test_console_human_may_add_a_take_or_skip():
    kb = Keyboard(["skip", "Ada did it.", "Bram", "Good game, everyone!"])
    you = ConsolePlayer("You", ConsoleIO(readline=kb.readline, write=kb.write))
    result = play([you, agent("Ada"), agent("Bram"), RandomBot("Cleo")])
    assert "=== AFTER THE GAME ===" in kb.text and "Your take on the game" in kb.text
    takes = {e.data["speaker"]: e.data["said"] for e in result.events if e.kind == "debrief"}
    assert takes["You"] == "Good game, everyone!"
    assert "Ada" in takes and "Bram" in takes


def test_debrief_a_saved_game(tmp_path):
    names = ["Ada", "Bram", "Cleo", "Dov"]
    players = [agent("Ada"), agent("Bram"), RandomBot("Cleo"), agent("Dov")]
    result = play(players, debrief=False)
    descs = ["Ada: mock/mock", "Bram: mock/mock", "Cleo: random bot", "Dov: mock/mock"]
    write_run(tmp_path, result, players, descs)

    config = parse_config(
        {
            "players": [
                {"name": n, "provider": "mock", "model": "mock", "personality": f"{n}'s personality"}
                for n in names
                if n != "Cleo"
            ]
            + [{"name": "Cleo", "type": "random"}]
        }
    )
    debrief = asyncio.run(debrief_saved_run(tmp_path, config, ask_humans=False))

    assert [name for name, _ in debrief.takes] == ["Ada", "Bram", "Dov"]
    ada = debrief.agents[0]
    assert ada.memory.private[0] == "You were dealt the Seer."  # replayed its own view
    assert ada.memory.notes  # and its notes from the game
    assert not any("dealt the Werewolf" in line for line in ada.memory.private)
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    seqs = [json.loads(line)["seq"] for line in lines]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert "## After the game" in (tmp_path / "transcript.md").read_text(encoding="utf-8")
