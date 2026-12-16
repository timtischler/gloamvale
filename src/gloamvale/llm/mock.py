"""An offline stand-in for a real model. It reads the agent's prompt, picks a legal option
at random and makes up simple statements, so the whole agent pipeline (prompt building,
JSON parsing, validation, retries) can run without API keys.

Models:
- ``mock``: always answers correctly.
- ``mock-flaky``: every other call returns unusable text, to exercise retries.
- ``mock-broken``: always returns unusable text, to exercise the moderator's fallbacks.
"""

from __future__ import annotations

import json
import random
import re

from .clients import LLMClient, LLMResponse
from .config import LLMConfig

OPTION_RE = re.compile(r'^- "([^"]+)": ', re.MULTILINE)
ROLE_RE = re.compile(r"You were dealt the (\w+)\.")

LINES = [
    "I was the {claim}. Nothing I saw points at me, so let's hear from everyone else.",
    "Honestly I'm the {claim}. {other}, you've been quiet. What were you?",
    "{other}'s story doesn't add up to me. I'm the {claim}, for what it's worth.",
    "I'll stand by it: {claim}. If two people claim the same role, one of them is lying.",
]


class MockClient(LLMClient):
    def __init__(self, config: LLMConfig):
        super().__init__(config)
        seed = config.extra_body.get("seed", config.model)
        self.rng = random.Random(f"{seed}")
        self._n = 0

    async def _complete(self, system: str, user: str) -> LLMResponse:
        self._n += 1
        model = self.config.model
        if model == "mock-broken" or (model == "mock-flaky" and self._n % 2 == 1):
            return LLMResponse(text="I would rather not answer in JSON today.", model=model)

        task = user.split("YOUR TASK", 1)[-1]
        if '"say"' in task:
            names = re.findall(r"Players in seat order: (.+?)\. You are (\w[\w '\-]*)\.", user)
            others = []
            if names:
                everyone, me = names[0]
                others = [n.strip() for n in everyone.split(",") if n.strip() != me]
            dealt = ROLE_RE.search(user)
            claim = dealt.group(1) if dealt else "Villager"
            if claim in ("Werewolf", "Minion"):
                claim = self.rng.choice(["Villager", "Seer", "Insomniac"])
            line = self.rng.choice(LINES).format(claim=claim, other=self.rng.choice(others or ["someone"]))
            payload = {"note": f"Claiming {claim}.", "say": line}
        else:
            options = OPTION_RE.findall(task)
            choice = self.rng.choice(options) if options else "skip"
            payload = {"note": f"Going with {choice}.", "choice": choice}
        text = json.dumps(payload)
        return LLMResponse(
            text=text,
            input_tokens=len(system + user) // 4,
            output_tokens=len(text) // 4,
            model=model,
            stop_reason="end_turn",
        )
