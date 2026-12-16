"""The console human player, driven by scripted keyboard input."""

import asyncio
import threading

import pytest

from gloamvale.gameconfig import ConfigError, parse_config, with_human
from gloamvale.moderator import GameSettings, Moderator
from gloamvale.players.bots import RandomBot, ScriptedPlayer
from gloamvale.players.console import ConsoleIO, ConsolePlayer
from gloamvale.roles import Role


class Keyboard:
    """Types the next scripted line only when a prompt is open, like a person would."""

    def __init__(self, lines):
        self.lines = list(lines)
        self.output: list[str] = []
        self._prompt_open = threading.Semaphore(0)

    def write(self, text):
        self.output.append(text)
        if not text.endswith("\n"):  # prompts don't end in a newline
            self._prompt_open.release()

    def readline(self):
        if not self._prompt_open.acquire(timeout=10):
            return ""
        return self.lines.pop(0) + "\n" if self.lines else ""

    @property
    def text(self):
        return "".join(self.output)


def human(name, lines):
    kb = Keyboard(lines)
    return ConsolePlayer(name, ConsoleIO(readline=kb.readline, write=kb.write)), kb


def play(players, deal, rounds=1):
    settings = GameSettings(fixed_deal=[Role(r) for r in deal], discussion_rounds=rounds, seed=1)
    return asyncio.run(Moderator(players, settings).run())


def test_human_plays_a_full_game_and_sees_only_their_seat():
    you, kb = human("You", ["1", "I'm the Seer and Ada is a werewolf.", "Ada"])
    bots = [RandomBot("Ada"), RandomBot("Bram"), ScriptedPlayer("Cleo", night={"Robber": "rob:Bram"})]
    # Seats: You=Seer, Ada=Werewolf, Bram=Villager, Cleo=Robber. Center: Werewolf, Drunk, Troublemaker.
    result = play([you, *bots], ["seer", "werewolf", "villager", "robber", "werewolf", "drunk", "troublemaker"])

    assert result.fallbacks == 0
    assert result.votes["You"] == "Ada"
    out = kb.text
    assert "Your card: Seer." in out
    assert "[only you] You look at Ada's card: Werewolf." in out
    assert "You: I'm the Seer and Ada is a werewolf." in out
    # Nothing from other seats' private view, the spectator view, or night role calls.
    before_reveal = out.split("=== RESULT ===")[0]
    assert "Dealt:" not in before_reveal and "[secret]" not in before_reveal
    assert "robbed" not in before_reveal and "notes:" not in before_reveal
    assert "The moderator calls" not in out
    assert "(Ada is thinking...)" in out


def test_bad_input_and_commands_reprompt():
    you, kb = human("You", ["99", "?", "/log", "seer", "1", "", "Bram"])
    bots = [RandomBot("Ada"), RandomBot("Bram")]
    result = play([you, *bots], ["seer", "werewolf", "villager", "werewolf", "robber", "drunk"])
    assert result.fallbacks == 0
    assert "Please enter a number from 1 to" in kb.text
    assert "--- What you know ---" in kb.text and "--- Public record ---" in kb.text
    assert result.votes["You"] == "Bram"


def test_overlong_speech_is_refused_and_retyped():
    you, kb = human("You", ["skip", "x" * 700, "Short and sweet.", "Ada"])
    result = play([you, RandomBot("Ada"), RandomBot("Bram")], ["seer", "werewolf", "villager", "werewolf", "robber", "drunk"])
    assert "please keep it under 600" in kb.text
    speech = [e for e in result.events if e.kind == "speech" and e.data["speaker"] == "You"][0]
    assert speech.data["said"] == "Short and sweet."


def test_closed_input_falls_back_and_the_game_finishes():
    you, _ = human("You", [])
    result = play([you, RandomBot("Ada"), RandomBot("Bram")], ["drunk", "werewolf", "villager", "werewolf", "robber", "seer"])
    assert result.fallbacks >= 3  # Drunk action, speech, vote
    assert "You" in result.votes


def test_with_human_takes_a_seat_or_adds_one():
    config = parse_config(
        {"players": [{"name": "Ada", "type": "random"}, {"name": "Bram", "type": "random"}, {"name": "Cleo", "type": "random"}]}
    )
    replaced = with_human(config, "bram")
    assert [p.type for p in replaced.players] == ["random", "human", "random"]
    added = with_human(config, "Tim")
    assert [p.name for p in added.players] == ["Ada", "Bram", "Cleo", "Tim"]
    with pytest.raises(ConfigError):
        with_human(added, "Ada")
