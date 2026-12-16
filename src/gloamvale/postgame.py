"""Run the post-game debrief on a game saved in ``runs/``.

Useful for games played before the debrief existed, or played with ``--no-debrief``.
Each agent is rebuilt from the config, shown exactly what its seat saw during the game
(from ``events.jsonl``) plus its own notes (from ``agents/<name>.jsonl``), and then asked
for its take. The takes are appended to the run's logs.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .debrief import run_debrief
from .gameconfig import GameConfig
from .llm.clients import make_client
from .llm.config import ConfigError
from .players.base import Player
from .players.console import ConsolePlayer
from .players.llm_agent import LLMAgent, parse_json_object
from .protocol import PUBLIC, ChoiceRequest, Event, Reply, SpeechRequest

Listener = Callable[[Event], None]


class _Pass(Player):
    """A seat with nobody to ask (a bot, or a person who is not here): passes."""

    async def choose(self, request: ChoiceRequest) -> Reply:
        return Reply(request.options[0].id)

    async def speak(self, request: SpeechRequest) -> Reply:
        return Reply("")


@dataclass
class SavedDebrief:
    takes: list[tuple[str, str]]
    agents: list[LLMAgent]
    events: list[Event] = field(default_factory=list)


def latest_run(root: Path) -> Path:
    runs = sorted((p for p in root.iterdir() if (p / "events.jsonl").is_file()), key=lambda p: p.name)
    if not runs:
        raise ConfigError(f"No saved games in {root}.")
    return runs[-1]


def _load_run(run_dir: Path) -> tuple[list[Event], dict[str, Any]]:
    events_path, result_path = run_dir / "events.jsonl", run_dir / "result.json"
    if not events_path.is_file() or not result_path.is_file():
        raise ConfigError(f"{run_dir} is not a saved game (needs events.jsonl and result.json).")
    events = [
        Event.from_dict(json.loads(line))
        for line in events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return events, json.loads(result_path.read_text(encoding="utf-8"))


def _load_notes(run_dir: Path, agent: LLMAgent) -> None:
    path = run_dir / "agents" / f"{agent.name}.jsonl"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            call = json.loads(line)
            if not call.get("ok"):
                continue
            reply = parse_json_object(call.get("raw", ""))
        except ValueError:
            continue
        note = reply.get("note", reply.get("thoughts"))
        if note:
            agent.memory.notes.append(f"[{call.get('kind', 'turn')}] {str(note)[: agent.max_note_chars]}")


async def debrief_saved_run(
    run_dir: Path,
    config: GameConfig,
    *,
    listeners: Sequence[Listener] = (),
    ask_humans: bool = True,
) -> SavedDebrief:
    events, summary = _load_run(run_dir)
    names: list[str] = list(summary["players"])
    human_seats = {
        d.split(":", 1)[0].strip()
        for d in summary.get("players_config", [])
        if ":" in d and "human" in d.split(":", 1)[1]
    }
    specs = {s.name: s for s in config.players if s.type == "llm" and s.llm is not None}

    players: dict[str, Player] = {}
    agents: list[LLMAgent] = []
    console: ConsolePlayer | None = None
    for name in names:
        spec = specs.get(name)
        if spec is not None:
            agent = LLMAgent(name, spec.personality, make_client(spec.llm))  # type: ignore[arg-type]
            players[name] = agent
            agents.append(agent)
        elif ask_humans and console is None and name in human_seats:
            console = ConsolePlayer(name)
            players[name] = console
        else:
            players[name] = _Pass(name)
    if not agents:
        raise ConfigError(
            f"None of this game's players ({', '.join(names)}) is an LLM player in the config."
        )

    for event in events:  # rebuild what each agent saw, and nothing more
        for agent in agents:
            if event.is_public or event.audience == agent.name:
                await agent.observe(event)
    for agent in agents:
        _load_notes(run_dir, agent)

    printers = list(listeners) if console is None else []  # the console player renders itself
    seq = events[-1].seq if events else 0
    new_events: list[Event] = []

    async def emit(kind: str, text: str, audience: str = PUBLIC, **data: Any) -> Event:
        nonlocal seq
        seq += 1
        event = Event(seq=seq, phase="debrief", kind=kind, text=text, audience=audience, data=data)
        new_events.append(event)
        for printer in printers:
            printer(event)
        targets = players.values() if audience == PUBLIC else [players[audience]] if audience in players else []
        for player in targets:
            await player.observe(event)
        return event

    takes = await run_debrief(names, players, emit)
    _save(run_dir, new_events, takes, agents)
    return SavedDebrief(takes=takes, agents=agents, events=new_events)


def _save(run_dir: Path, new_events: list[Event], takes: list[tuple[str, str]], agents: list[LLMAgent]) -> None:
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
        for event in new_events:
            fh.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
    lines = ["", "## After the game", ""]
    lines += [f'- {name}: "{text}"' for name, text in takes] or ["- (nobody had anything to say)"]
    with (run_dir / "transcript.md").open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    agents_dir = run_dir / "agents"
    agents_dir.mkdir(exist_ok=True)
    for agent in agents:
        with (agents_dir / f"{agent.name}.jsonl").open("a", encoding="utf-8") as fh:
            for call in agent.calls:
                fh.write(json.dumps(call.to_dict(), ensure_ascii=False) + "\n")
