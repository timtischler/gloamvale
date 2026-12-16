"""Gloamvale: a one-night hidden-role deduction game with a deterministic moderator and
pluggable players (LLM agents, bots, and later humans)."""

from .moderator import GameResult, GameSettings, Moderator, play
from .protocol import ChoiceRequest, Event, Option, Reply, SpeechRequest
from .roles import Role, Team, recommended_deck

__all__ = [
    "ChoiceRequest",
    "Event",
    "GameResult",
    "GameSettings",
    "Moderator",
    "Option",
    "Reply",
    "Role",
    "SpeechRequest",
    "Team",
    "play",
    "recommended_deck",
]


def main() -> None:
    from .cli import main as cli_main

    cli_main()
