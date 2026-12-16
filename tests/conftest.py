from __future__ import annotations

import asyncio

from gloamvale.moderator import GameResult, GameSettings, Moderator
from gloamvale.players.base import Player
from gloamvale.roles import Role


def run_game(players: list[Player], deal: list[str], rounds: int = 0, seed: int = 1) -> tuple[GameResult, Moderator]:
    """Play a game with a fixed deal: players in seat order, then center 1-3."""
    settings = GameSettings(
        fixed_deal=[Role(r) for r in deal], discussion_rounds=rounds, seed=seed
    )
    moderator = Moderator(players, settings)
    result = asyncio.run(moderator.run())
    return result, moderator
