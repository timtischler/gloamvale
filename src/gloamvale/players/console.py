"""A person playing at the terminal.

The console player renders exactly what its seat is allowed to see: public events and
its own private events. That is the same stream a network client will get later, so this
class doubles as the reference for a remote human UI.

Night role calls are not shown live: with LLM players, the pause after a call would
reveal whether some player holds that role.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable

from ..protocol import ChoiceRequest, Event, Reply, SpeechRequest
from ..roles import SUMMARY, Role, describe_deck, sort_by_night_order
from .base import Player

HELP = "Commands at any prompt:  ?  recap of what you know   /log  everything said so far"


class ConsoleIO:
    """Line input read on a daemon thread, so model calls keep running while a person
    types and Ctrl+C never hangs on a blocked read. Lines typed while no prompt is open
    are discarded."""

    def __init__(
        self,
        readline: Callable[[], str] | None = None,
        write: Callable[[str], None] | None = None,
        discard_typeahead: bool | None = None,
    ):
        self._readline = readline or sys.stdin.readline
        self._write = write
        self._queue: asyncio.Queue[str] | None = None
        self._eof = False
        # At a keyboard, lines typed before a prompt opened are stale. Piped input is not.
        if discard_typeahead is None:
            discard_typeahead = readline is None and sys.stdin.isatty()
        self._discard_typeahead = discard_typeahead

    def write(self, text: str) -> None:
        if self._write is not None:
            self._write(text)
        else:
            sys.stdout.write(text)
            sys.stdout.flush()

    def _start(self) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._queue = queue

        def pump() -> None:
            while True:
                try:
                    line = self._readline()
                except Exception:
                    line = ""
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, line)
                except RuntimeError:  # event loop closed: the game is over
                    return
                if line == "":
                    return

        threading.Thread(target=pump, daemon=True, name="console-input").start()

    async def ask(self, prompt: str) -> str:
        if self._eof:
            raise EOFError("console input is closed")
        if self._queue is None:
            self._start()
        assert self._queue is not None
        while self._discard_typeahead and not self._queue.empty():
            if self._queue.get_nowait() == "":
                self._eof = True
                raise EOFError("console input is closed")
        self.write(prompt)
        line = await self._queue.get()
        if line == "":
            self._eof = True
            raise EOFError("console input is closed")
        return line.rstrip("\r\n")


class Style:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def __call__(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text


class ConsolePlayer(Player):
    def __init__(self, name: str, io: ConsoleIO | None = None, color: bool | None = None):
        super().__init__(name)
        self.io = io or ConsoleIO()
        if color is None:
            color = io is None and sys.stdout.isatty()
        self.s = Style(color)
        self.players: list[str] = []
        self.deck: list[Role] = []
        self.dealt: Role | None = None
        self.private: list[str] = []
        self.public: list[str] = []

    # ------------------------------------------------------------------ output

    def out(self, text: str = "") -> None:
        self.io.write(text + "\n")

    def header(self, title: str) -> None:
        self.out("")
        self.out(self.s("1", f"=== {title} ==="))

    async def observe(self, event: Event) -> None:
        mine = event.audience == self.name
        if not (event.is_public or mine):
            return  # never render anything this seat may not see
        kind = event.kind
        if mine:
            self.private.append(event.text if kind != "deal" else f"You were dealt the {event.data['role'].capitalize()}.")
        elif kind in ("speech", "debrief"):
            self.public.append(f"{event.data['speaker']}: {event.data['said']}")
        elif kind not in ("call", "turn"):
            self.public.append(event.text)

        if kind == "setup":
            self.players = list(event.data["players"])
            self.deck = [Role(r) for r in event.data["deck"]]
            self.header("GLOAMVALE")
            self.out(event.text)
            self.out(f"You are {self.name}. {HELP}")
        elif kind == "deal":
            role = Role(event.data["role"])
            self.dealt = role
            self.out(self.s("1;34", f"Your card: {role.label}.") + f" {SUMMARY[role]}")
        elif mine:
            self.out(self.s("34", f"[only you] {event.text}"))
        elif kind == "night_start":
            self.header("NIGHT")
            self.out(event.text + " The other roles act in secret; you'll be woken if you have something to do.")
        elif kind == "call":
            return
        elif kind == "day_start":
            self.header("DAY")
            self.out(event.text)
        elif kind == "round":
            self.out(self.s("2", event.text))
        elif kind == "turn":
            if event.data.get("speaker") != self.name:
                self.out(self.s("2", f"  ({event.data['speaker']} is thinking...)"))
        elif kind in ("speech", "debrief"):
            who = "You" if event.data["speaker"] == self.name else event.data["speaker"]
            self.out(self.s("1;36", f"{who}: ") + event.data["said"])
        elif kind == "debrief_start":
            self.header("AFTER THE GAME")
            self.out(event.text)
        elif kind == "vote_call":
            self.header("VOTE")
            self.out(event.text)
        elif kind == "deaths":
            self.header("RESULT")
            self.out(event.text)
        elif kind == "result":
            won = self.name in event.data.get("winners", [])
            self.out(self.s("1;32", event.text))
            self.out(self.s("1", "You win!" if won else "You lose."))
        else:
            self.out(event.text)

    def recap(self) -> None:
        self.out("")
        self.out(self.s("1", "--- What you know ---"))
        self.out(f"Seats: {', '.join(self.players)}. You are {self.name}.")
        self.out(f"Deck: {describe_deck(self.deck)} (3 of these are in the center).")
        for line in self.private:
            self.out(f"  - {line}")
        self.out("Roles in this game:")
        for role in sort_by_night_order(set(self.deck)):
            self.out(f"  {role.label}: {SUMMARY[role]}")
        self.out("Remember: your team is set by the card you hold at the END of the night.")

    def log(self) -> None:
        self.out("")
        self.out(self.s("1", "--- Public record ---"))
        for line in self.public or ["(nothing yet)"]:
            self.out(f"  {line}")

    def _command(self, text: str) -> bool:
        cmd = text.strip().lower()
        if cmd in ("?", "/?", "/help", "/recap", "help"):
            self.recap()
            return True
        if cmd in ("/log", "/history"):
            self.log()
            return True
        return False

    # ------------------------------------------------------------------ decisions

    async def choose(self, request: ChoiceRequest) -> Reply:
        options = request.options
        self.out("")
        if request.kind == "vote":
            self.out(self.s("1;33", ">> Your vote"))
        else:
            self.out(self.s("1;33", f">> You wake up: {request.acting_as or 'night action'}"))
        self.out(request.prompt)
        for i, option in enumerate(options, start=1):
            self.out(f"  {i}. {option.label}")
        while True:
            answer = (await self.io.ask(f"Choose 1-{len(options)} (? for recap): ")).strip()
            if not answer or self._command(answer):
                continue
            option = None
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                option = options[int(answer) - 1]
            else:
                option = request.find(answer)
            if option is not None:
                if request.kind == "vote":
                    self.out("Vote cast. Waiting for everyone else...")
                else:
                    self.out("You close your eyes.")
                return Reply(option.id)
            self.out(f"Please enter a number from 1 to {len(options)}.")

    async def speak(self, request: SpeechRequest) -> Reply:
        self.out("")
        if request.kind == "debrief":
            self.out(self.s("1;33", ">> Your take on the game (optional)"))
            self.out("Everything is revealed. Anything to say to the table?")
            prompt = "Say (Enter to skip): "
        else:
            self.out(self.s("1;33", f">> Your turn to speak (round {request.round} of {request.rounds})"))
            self.out(request.prompt)
            prompt = "Say (Enter to stay quiet, ? for recap): "
        while True:
            line = await self.io.ask(prompt)
            if self._command(line):
                continue
            text = " ".join(line.split())
            if len(text) > request.max_chars:
                self.out(f"That's {len(text)} characters; please keep it under {request.max_chars}.")
                continue
            return Reply(text)
