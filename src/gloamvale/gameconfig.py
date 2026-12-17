"""Load a game from a TOML file: game settings plus one entry per player."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .llm.clients import make_client
from .llm.config import ConfigError, LLMConfig, build_llm_config
from .moderator import GameSettings
from .players.base import Player
from .players.bots import RandomBot
from .players.console import ConsolePlayer
from .net.server import RemotePlayer
from .players.llm_agent import LLMAgent
from .roles import parse_role

PLAYER_TYPES = ("llm", "random", "human", "remote")


@dataclass
class PlayerSpec:
    name: str
    type: str
    personality: str = ""
    llm: LLMConfig | None = None

    def describe(self) -> str:
        if self.type == "random":
            return f"{self.name}: random bot"
        if self.type == "human":
            return f"{self.name}: human (this console)"
        if self.type == "remote":
            return f"{self.name}: human (remote, joins over the network)"
        assert self.llm is not None
        return f"{self.name}: {self.llm.label()}"


@dataclass
class GameConfig:
    settings: GameSettings
    players: list[PlayerSpec]
    source: Path | None = None


def load_dotenv(path: Path | None = None) -> list[str]:
    """Read KEY=VALUE lines from .env into the environment (existing variables win)."""
    path = path or Path.cwd() / ".env"
    loaded: list[str] = []
    if not path.is_file():
        return loaded
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def load_config(path: str | Path) -> GameConfig:
    path = Path(path)
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return parse_config(data, source=path)


def parse_config(data: dict[str, Any], source: Path | None = None) -> GameConfig:
    game = data.get("game", {})
    deck_value = game.get("deck", "recommended")
    if isinstance(deck_value, str):
        if deck_value.strip().lower() not in ("recommended", "auto", ""):
            raise ConfigError('game.deck must be "recommended" or a list of role names')
        deck = None
    else:
        deck = [parse_role(r) for r in deck_value]
    timeout = game.get("decision_timeout_seconds")
    settings = GameSettings(
        deck=deck,
        seed=game.get("seed"),
        discussion_rounds=int(game.get("discussion_rounds", 3)),
        max_speech_chars=int(game.get("max_speech_chars", 600)),
        debrief=bool(game.get("debrief", True)),
        max_debrief_chars=int(game.get("max_debrief_chars", 800)),
        decision_timeout=float(timeout) if timeout else None,
    )

    provider_overrides: dict[str, dict[str, Any]] = data.get("providers", {})
    raw_players = data.get("players", [])
    if not raw_players:
        raise ConfigError("The config needs at least 3 [[players]] entries.")
    players: list[PlayerSpec] = []
    for i, raw in enumerate(raw_players, start=1):
        raw = dict(raw)
        name = raw.pop("name", None)
        if not name:
            raise ConfigError(f"Player #{i} has no name.")
        ptype = str(raw.pop("type", "llm")).lower()
        if ptype not in PLAYER_TYPES:
            raise ConfigError(f"{name}: type must be one of {PLAYER_TYPES}, got {ptype!r}")
        personality = str(raw.pop("personality", "")).strip()
        if ptype in ("random", "human", "remote"):
            players.append(PlayerSpec(name, ptype))
            continue
        try:
            llm = build_llm_config(raw, provider_overrides)
        except ConfigError as exc:
            raise ConfigError(f"{name}: {exc}") from exc
        if not personality:
            personality = "A thoughtful, plain-spoken villager who plays to win."
        players.append(PlayerSpec(name, ptype, personality, llm))
    config = GameConfig(settings=settings, players=players, source=source)
    check_humans(config)
    return config


def check_humans(config: GameConfig) -> None:
    humans = [p.name for p in config.players if p.type == "human"]
    if len(humans) > 1:
        raise ConfigError(
            f"Only one human can play at this console, got {', '.join(humans)}. "
            "(Several humans will need the networked client.)"
        )


def with_seat(config: GameConfig, name: str, seat_type: str) -> GameConfig:
    """Make the seat called ``name`` a ``seat_type`` seat, or add one at the end of the table."""
    players = []
    found = False
    for spec in config.players:
        if spec.name.lower() == name.lower():
            players.append(PlayerSpec(spec.name, seat_type))
            found = True
        else:
            players.append(spec)
    if not found:
        players.append(PlayerSpec(name, seat_type))
    updated = GameConfig(settings=config.settings, players=players, source=config.source)
    check_humans(updated)
    return updated


def with_human(config: GameConfig, name: str) -> GameConfig:
    return with_seat(config, name, "human")


def with_remote(config: GameConfig, name: str) -> GameConfig:
    return with_seat(config, name, "remote")


def human_name(config: GameConfig) -> str | None:
    return next((p.name for p in config.players if p.type == "human"), None)


def remote_names(config: GameConfig) -> list[str]:
    return [p.name for p in config.players if p.type == "remote"]


def build_players(config: GameConfig, *, seed: int | None = None) -> list[Player]:
    players: list[Player] = []
    for spec in config.players:
        if spec.type == "random":
            players.append(RandomBot(spec.name, seed=f"{seed}-{spec.name}"))
        elif spec.type == "human":
            players.append(ConsolePlayer(spec.name))
        elif spec.type == "remote":
            players.append(RemotePlayer(spec.name))
        else:
            assert spec.llm is not None
            players.append(LLMAgent(spec.name, spec.personality, make_client(spec.llm)))
    return players


def credential_problems(config: GameConfig) -> list[str]:
    """Missing API keys, without making any network call."""
    problems = []
    for spec in config.players:
        llm = spec.llm
        if llm is None or llm.provider == "mock":
            continue
        if llm.api_key():
            continue
        if llm.provider == "anthropic":
            problems.append(
                f"{spec.name}: {llm.api_key_env} is not set (fine if you have run `ant auth login`)."
            )
        else:
            problems.append(f"{spec.name}: {llm.api_key_env} is not set ({llm.provider}).")
    return problems
