"""What a host can put in an AI seat: the model menu (configs/web.toml), efforts, and a
set of ready-made characters. Also the role descriptions the browser shows."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..llm.config import ConfigError, LLMConfig, build_llm_config
from ..roles import SUMMARY, TEAM, Role

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MENU_KEYS = ("id", "label", "efforts", "effort")

ROLE_ICONS = {
    Role.DOPPELGANGER: "🎭",
    Role.WEREWOLF: "🐺",
    Role.MINION: "🦇",
    Role.MASON: "🧱",
    Role.SEER: "🔮",
    Role.ROBBER: "🗝️",
    Role.TROUBLEMAKER: "🃏",
    Role.DRUNK: "🍺",
    Role.INSOMNIAC: "🌙",
    Role.VILLAGER: "🏡",
    Role.HUNTER: "🏹",
    Role.TANNER: "🪢",
}

# Ready-made AI characters. Hosts can edit any of them, or write their own.
CHARACTERS: list[dict[str, str]] = [
    {
        "name": "Marisol",
        "personality": "A warm, methodical schoolteacher. Likes order: asks everyone to state "
        "their role early, keeps a running tally of claims, and gently calls out "
        "contradictions. Rarely raises her voice.",
    },
    {
        "name": "Gideon",
        "personality": "A gruff blacksmith of few words. Distrustful by default, speaks in "
        "short blunt sentences, and changes his mind only when shown hard evidence.",
    },
    {
        "name": "Wren",
        "personality": "A playful traveling bard who loves a bold story. Teases people, makes "
        "dramatic accusations, and enjoys watching the table react, but will drop the act "
        "when the vote is close.",
    },
    {
        "name": "Tobias",
        "personality": "A nervous apprentice apothecary who overthinks everything. Hedges, "
        "second-guesses, and asks a lot of clarifying questions, but is quietly sharp at "
        "spotting timeline problems.",
    },
    {
        "name": "Odessa",
        "personality": "A cool-headed retired magistrate. Cross-examines people one at a "
        "time, weighs testimony like evidence, and delivers a clear verdict in the final round.",
    },
    {
        "name": "Corvin",
        "personality": "A sardonic gravedigger who suspects everyone, the loud ones most of "
        "all. Dry humor, long memory, and a habit of asking who benefits.",
    },
    {
        "name": "Ines",
        "personality": "A sharp-eyed herbalist who asks pointed questions and keeps her own "
        "counsel until she is sure, then commits hard to a read.",
    },
    {
        "name": "Bertram",
        "personality": "A pompous village mayor who loves to lead the discussion, proposes "
        "plans for everyone, and takes it personally when he is contradicted.",
    },
    {
        "name": "Sable",
        "personality": "A quiet weaver who speaks rarely, but when she does she lays out the "
        "night's timeline step by step and asks who it fits.",
    },
    {
        "name": "Pip",
        "personality": "A cheerful baker's apprentice who wants to trust everyone, remembers "
        "every claim word for word, and is crushed when someone lies.",
    },
]

TAKEOVER_PERSONALITY = (
    "A steady, sensible villager who has just taken over this seat partway through the game. "
    "Plays to win for whatever team their card is on."
)


@dataclass(frozen=True)
class ModelChoice:
    id: str
    label: str
    efforts: tuple[str, ...]
    effort: str | None
    llm: LLMConfig

    @property
    def available(self) -> bool:
        if self.llm.provider == "mock":
            return True
        if self.llm.api_key():
            return True
        # Without a key, the Anthropic SDK can still use an `ant auth login` profile.
        return self.llm.provider == "anthropic"

    def missing_key(self) -> str | None:
        if self.llm.provider in ("mock", "anthropic") or self.llm.api_key():
            return None
        return self.llm.api_key_env

    def config(self, effort: str | None) -> LLMConfig:
        if self.efforts:
            if effort not in self.efforts:
                effort = self.effort
        else:
            effort = None
        return replace(self.llm, effort=effort)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "provider": self.llm.provider,
            "model": self.llm.model,
            "efforts": list(self.efforts),
            "effort": self.effort,
            "available": self.available,
            "missing_key": self.missing_key(),
        }


@dataclass
class Catalog:
    models: list[ModelChoice]
    default_model: str
    takeover_model: str

    def get(self, model_id: str | None) -> ModelChoice | None:
        return next((m for m in self.models if m.id == model_id), None)

    @property
    def default(self) -> ModelChoice:
        return self.get(self.default_model) or self.models[0]

    @property
    def takeover(self) -> ModelChoice:
        choice = self.get(self.takeover_model)
        if choice is not None and choice.available:
            return choice
        return next((m for m in self.models if m.available), self.models[0])

    def to_dict(self) -> dict[str, Any]:
        return {
            "models": [m.to_dict() for m in self.models],
            "default_model": self.default.id,
            "takeover_model": self.takeover.id,
            "characters": CHARACTERS,
            "roles": role_info(),
        }


def role_info() -> list[dict[str, str]]:
    return [
        {
            "id": role.value,
            "label": role.label,
            "team": TEAM[role].value,
            "summary": SUMMARY[role],
            "icon": ROLE_ICONS[role],
        }
        for role in Role
    ]


def parse_catalog(data: dict[str, Any]) -> Catalog:
    raw_models = data.get("models") or []
    if not raw_models:
        raise ConfigError("The model menu needs at least one [[models]] entry.")
    models: list[ModelChoice] = []
    for i, raw in enumerate(raw_models, start=1):
        raw = dict(raw)
        model_id = str(raw.get("id", "")).strip()
        if not ID_RE.match(model_id):
            raise ConfigError(f"Model #{i}: id must be 1-32 letters, digits, - or _, got {model_id!r}.")
        if any(m.id == model_id for m in models):
            raise ConfigError(f"Model id {model_id!r} is used twice.")
        label = str(raw.get("label") or model_id)
        efforts = tuple(str(e).strip().lower() for e in raw.get("efforts", []))
        effort = raw.get("effort")
        effort = str(effort).strip().lower() if effort else (efforts[0] if efforts else None)
        if efforts and effort not in efforts:
            raise ConfigError(f"Model {model_id!r}: effort {effort!r} is not in its efforts list.")
        llm_spec = {k: v for k, v in raw.items() if k not in MENU_KEYS}
        try:
            llm = build_llm_config(llm_spec)
        except ConfigError as exc:
            raise ConfigError(f"Model {model_id!r}: {exc}") from exc
        models.append(ModelChoice(model_id, label, efforts, effort if efforts else None, llm))
    web = data.get("web", {})
    default_model = str(web.get("default_model") or models[0].id)
    takeover_model = str(web.get("takeover_model") or default_model)
    ids = {m.id for m in models}
    for key, value in (("default_model", default_model), ("takeover_model", takeover_model)):
        if value not in ids:
            raise ConfigError(f"web.{key} = {value!r} is not one of the model ids: {', '.join(sorted(ids))}.")
    return Catalog(models, default_model, takeover_model)


def load_catalog(path: str | Path | None) -> Catalog:
    if path is None:
        return parse_catalog(FALLBACK)
    with Path(path).open("rb") as fh:
        return parse_catalog(tomllib.load(fh))


# Used when configs/web.toml is missing: an offline practice AI only.
FALLBACK: dict[str, Any] = {
    "web": {"default_model": "practice", "takeover_model": "practice"},
    "models": [
        {"id": "practice", "label": "Practice AI (offline, free)", "provider": "mock", "model": "mock", "efforts": []}
    ],
}
