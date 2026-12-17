"""Lobby state for the web site: people, rooms, seats and the host's controls.

Nothing here touches the network or runs a game; every action either changes the state
or raises ``LobbyError`` with a message meant for the person who tried it. The server
(server.py) turns messages into these calls and pushes the new state to browsers.
"""

from __future__ import annotations

import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..roles import MAX_COPIES, MAX_PLAYERS, MIN_PLAYERS, DeckError, Role, parse_role, recommended_deck, validate_deck
from .catalog import CHARACTERS, TAKEOVER_PERSONALITY, Catalog

ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # no I or O
MAX_CHAT_CHARS = 500
MAX_PERSONALITY_CHARS = 800
MAX_ROOM_NAME = 40
TURN_LIMITS = (0, 30, 60, 120, 300)  # seconds a person has per decision; 0 = no limit
DEFAULT_PERSONALITY = "A thoughtful, plain-spoken villager who plays to win."
LOBBY_GRACE_SECONDS = 90  # a disconnected person keeps their lobby seat this long
FORGET_SECONDS = 3600  # an offline person in no room is forgotten after this


class LobbyError(ValueError):
    """An action that is not allowed; the message is shown to the person who tried it."""


def clean_name(raw: Any) -> str:
    """Make a typed name into one the moderator accepts: letters, digits, spaces, ' and -,
    starting with a letter, at most 24 characters. Other characters are dropped."""
    text = re.sub(r"[^A-Za-z0-9 '\-]", "", str(raw or ""))
    text = re.sub(r"^[^A-Za-z]+", "", text)
    text = " ".join(text.split())[:24].strip()
    if not text:
        raise LobbyError("Please type a name with at least one letter (A-Z).")
    return text


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


@dataclass(eq=False)
class User:
    id: str
    token: str
    name: str
    conns: set[Any] = field(default_factory=set)
    room: Room | None = None
    offline_since: float | None = None

    @property
    def online(self) -> bool:
        return bool(self.conns)


@dataclass
class AISpec:
    name: str
    model: str  # a catalog model id
    effort: str | None
    personality: str


@dataclass(eq=False)
class Seat:
    kind: str = "open"  # open | human | ai
    user: User | None = None
    ai: AISpec | None = None
    ready: bool = False
    taken_over: bool = False  # a person's seat an AI took over mid-game
    taken_over_at: float | None = None

    @property
    def name(self) -> str | None:
        if self.user is not None:
            return self.user.name
        if self.ai is not None:
            return self.ai.name
        return None

    def clear(self) -> None:
        self.kind, self.user, self.ai, self.ready, self.taken_over = "open", None, None, False, False
        self.taken_over_at = None


@dataclass
class RoomSettings:
    rounds: int = 3
    turn_seconds: int = 0
    debrief: bool = True
    deck: list[Role] | None = None  # None: the recommended deck for the table size


@dataclass(eq=False)
class Room:
    id: str
    name: str
    host: User
    seats: list[Seat]
    settings: RoomSettings = field(default_factory=RoomSettings)
    status: str = "lobby"  # lobby | playing | finished
    banned: set[str] = field(default_factory=set)
    chat: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))
    created: float = field(default_factory=time.time)
    game: Any = None  # the server's running game, if any
    chat_mark: int = 0  # the last chat id before the current game started
    _chat_seq: int = 0

    # ------------------------------------------------------------------ queries

    @property
    def size(self) -> int:
        return len(self.seats)

    @property
    def humans(self) -> list[User]:
        return [s.user for s in self.seats if s.kind == "human" and s.user is not None]

    def seat_of(self, user: User) -> int | None:
        return next((i for i, s in enumerate(self.seats) if s.user is user), None)

    def names(self) -> list[str]:
        return [s.name for s in self.seats if s.name]

    def name_taken(self, name: str, *, besides: Seat | None = None) -> Seat | None:
        return next((s for s in self.seats if s is not besides and s.name and _same(s.name, name)), None)

    def deck(self) -> list[Role]:
        if self.settings.deck is not None:
            return list(self.settings.deck)
        return recommended_deck(max(MIN_PLAYERS, min(self.size, MAX_PLAYERS)))

    def deck_problem(self) -> str | None:
        try:
            validate_deck(self.deck(), self.size)
        except DeckError as exc:
            return str(exc)
        return None

    def start_problem(self, catalog: Catalog) -> str | None:
        """Why the host cannot start yet, or None."""
        open_seats = sum(1 for s in self.seats if s.kind == "open")
        if open_seats:
            return f"Fill the {open_seats} open seat{'s' if open_seats > 1 else ''}: wait for people or add AIs."
        offline = [s.name for s in self.seats if s.kind == "human" and s.user and not s.user.online]
        if offline:
            return f"Waiting for {_join(offline)} to reconnect."
        unready = [s.name for s in self.seats if s.kind == "human" and s.user is not self.host and not s.ready]
        if unready:
            return f"Waiting for {_join(unready)} to get ready."
        problem = self.deck_problem()
        if problem:
            return problem
        for s in self.seats:
            if s.kind == "ai" and s.ai is not None:
                choice = catalog.get(s.ai.model)
                if choice is None or not choice.available:
                    key = choice.missing_key() if choice else None
                    return f"{s.ai.name}'s model can't be used" + (f" ({key} is not set)." if key else ".")
        return None

    # ------------------------------------------------------------------ views

    def summary(self) -> dict[str, Any]:
        """One line in the room list."""
        return {
            "id": self.id,
            "name": self.name,
            "host": self.host.name,
            "status": self.status,
            "size": self.size,
            "seats": [s.kind for s in self.seats],
            "created": self.created,
        }

    def snapshot(self, catalog: Catalog) -> dict[str, Any]:
        seats = []
        for i, s in enumerate(self.seats):
            seat: dict[str, Any] = {"index": i, "kind": s.kind, "name": s.name}
            if s.kind == "human" and s.user is not None:
                seat.update(
                    user=s.user.id,
                    ready=s.ready or s.user is self.host,
                    online=s.user.online,
                    host=s.user is self.host,
                )
            elif s.kind == "ai" and s.ai is not None:
                choice = catalog.get(s.ai.model)
                seat.update(
                    model=s.ai.model,
                    model_label=choice.label if choice else s.ai.model,
                    effort=s.ai.effort,
                    personality=s.ai.personality,
                    taken_over=s.taken_over,
                    taken_over_at=s.taken_over_at,
                    ready=True,
                )
            seats.append(seat)
        problem = self.start_problem(catalog) if self.status == "lobby" else None
        try:
            deck = [r.value for r in self.deck()]
        except DeckError:
            deck = []
        return {
            "id": self.id,
            "name": self.name,
            "host": self.host.id,
            "status": self.status,
            "size": self.size,
            "seats": seats,
            "settings": {
                "rounds": self.settings.rounds,
                "turn_seconds": self.settings.turn_seconds,
                "debrief": self.settings.debrief,
                "deck": [r.value for r in self.settings.deck] if self.settings.deck is not None else None,
            },
            "deck": deck,
            "deck_problem": self.deck_problem(),
            "chat_mark": self.chat_mark,
            "start_problem": problem,
            "can_start": self.status == "lobby" and problem is None,
        }

    # ------------------------------------------------------------------ chat

    def post(self, text: str, user: User | None = None) -> dict[str, Any]:
        self._chat_seq += 1
        message = {
            "id": self._chat_seq,
            "at": time.time(),
            "kind": "user" if user else "system",
            "user": user.id if user else None,
            "name": user.name if user else None,
            "text": text,
        }
        self.chat.append(message)
        return message


def _join(names: list[str | None]) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


class Lobby:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.users: dict[str, User] = {}  # by token
        self.rooms: dict[str, Room] = {}
        # Work for the server after an action: seats to hand to an AI mid-game, and
        # rooms that closed (every person left) while a game was running.
        self.handovers: list[tuple[Room, int]] = []
        self.closed: list[Room] = []

    # ------------------------------------------------------------------ people

    def connect(self, token: str | None, name: str | None) -> User:
        """The person behind a token, or a new person if the token is unknown."""
        user = self.users.get(str(token)) if token else None
        if user is not None:
            return user
        user = User(id=secrets.token_hex(4), token=secrets.token_urlsafe(18), name=clean_name(name))
        self.users[user.token] = user
        return user

    def rename(self, user: User, raw: Any) -> str:
        name = clean_name(raw)
        room = user.room
        if room is not None:
            if room.status == "playing":
                raise LobbyError("You can't change your name in the middle of a game.")
            seat = room.seats[room.seat_of(user)]  # type: ignore[index]
            if room.name_taken(name, besides=seat):
                raise LobbyError(f"Someone at this table is already called {name}.")
        user.name = name
        return name

    # ------------------------------------------------------------------ rooms

    def rooms_list(self) -> list[dict[str, Any]]:
        return [r.summary() for r in sorted(self.rooms.values(), key=lambda r: r.created, reverse=True)]

    def get_room(self, room_id: Any) -> Room:
        room = self.rooms.get(str(room_id or "").strip().upper())
        if room is None:
            raise LobbyError("That room doesn't exist any more.")
        return room

    def create_room(self, user: User, name: Any = None, size: Any = 5) -> Room:
        size = _int(size, "Seats", MIN_PLAYERS, MAX_PLAYERS)
        title = " ".join(str(name or "").split())[:MAX_ROOM_NAME] or f"{user.name}'s table"
        self.leave(user)
        room_id = self._new_room_id()
        room = Room(id=room_id, name=title, host=user, seats=[Seat() for _ in range(size)])
        self.rooms[room_id] = room
        self._seat(room, user, 0)
        room.post(f"{user.name} opened the room.")
        return room

    def join(self, user: User, room_id: Any) -> Room:
        room = self.get_room(room_id)
        if user.room is room:
            return room
        if user.id in room.banned:
            raise LobbyError("The host removed you from that room.")
        if room.status != "lobby":
            raise LobbyError("That room is in a game. You can join when it's back in the lobby.")
        seat_index = next((i for i, s in enumerate(room.seats) if s.kind == "open"), None)
        if seat_index is None:
            raise LobbyError("That room is full.")
        taken = room.name_taken(user.name)
        if taken is not None and taken.kind == "human":
            raise LobbyError(f"Someone in that room is already called {user.name}. Change your name to join.")
        self.leave(user)
        if taken is not None and taken.ai is not None:  # the AI gives way to the person
            taken.ai.name = self._free_ai_name(room)
        self._seat(room, user, seat_index)
        room.post(f"{user.name} joined.")
        return room

    def leave(self, user: User, *, reason: str = "left") -> Room | None:
        """Take ``user`` out of their room. Returns the room if it still exists.

        Mid-game the seat stays in the game: the server hands it to an AI first."""
        room = user.room
        if room is None:
            return None
        index = room.seat_of(user)
        user.room = None
        if index is not None:
            seat = room.seats[index]
            if room.status == "playing":
                seat.kind, seat.user, seat.taken_over, seat.ready = "ai", None, True, True
                seat.taken_over_at = time.time()
                seat.ai = self._takeover_spec(user.name)
                self.handovers.append((room, index))
            else:
                seat.clear()
        room.post(f"{user.name} {reason}.")
        if not room.humans:
            self.rooms.pop(room.id, None)
            if room.game is not None:
                self.closed.append(room)
            return None
        if room.host is user:
            room.host = room.humans[0]
            room.post(f"{room.host.name} is the host now.")
        return room

    # ------------------------------------------------------------------ host controls

    def _hosted(self, user: User) -> Room:
        room = user.room
        if room is None:
            raise LobbyError("You're not in a room.")
        if room.host is not user:
            raise LobbyError("Only the host can do that.")
        return room

    def _lobby_only(self, room: Room) -> None:
        if room.status != "lobby":
            raise LobbyError("That can only be changed in the lobby, between games.")

    def rename_room(self, user: User, name: Any) -> Room:
        room = self._hosted(user)
        title = " ".join(str(name or "").split())[:MAX_ROOM_NAME]
        if not title:
            raise LobbyError("The room needs a name.")
        room.name = title
        return room

    def set_size(self, user: User, size: Any) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        size = _int(size, "Seats", MIN_PLAYERS, MAX_PLAYERS)
        while room.size < size:
            room.seats.append(Seat())
        while room.size > size:
            index = next((i for i in range(room.size - 1, -1, -1) if room.seats[i].kind == "open"), None)
            if index is None:
                index = next((i for i in range(room.size - 1, -1, -1) if room.seats[i].kind == "ai"), None)
            if index is None:
                raise LobbyError("Every seat has a person in it. Kick someone first to make the table smaller.")
            room.seats.pop(index)
        return room

    def add_ai(self, user: User, seat: Any = None) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        if seat is None:
            index = next((i for i, s in enumerate(room.seats) if s.kind == "open"), None)
            if index is None:
                raise LobbyError("There's no open seat.")
        else:
            index = self._seat_index(room, seat)
            if room.seats[index].kind != "open":
                raise LobbyError("That seat is taken.")
        character = self._free_character(room)
        default = self.catalog.default
        room.seats[index].kind = "ai"
        room.seats[index].ai = AISpec(character["name"], default.id, default.effort, character["personality"])
        room.seats[index].ready = True
        return room

    def fill_with_ai(self, user: User) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        if not any(s.kind == "open" for s in room.seats):
            raise LobbyError("There's no open seat.")
        while any(s.kind == "open" for s in room.seats):
            self.add_ai(user)
        return room

    def update_ai(
        self,
        user: User,
        seat: Any,
        *,
        name: Any = None,
        model: Any = None,
        effort: Any = None,
        personality: Any = None,
    ) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        index = self._seat_index(room, seat)
        target = room.seats[index]
        if target.kind != "ai" or target.ai is None:
            raise LobbyError("That seat isn't an AI.")
        ai = target.ai
        if name is not None:
            new_name = clean_name(name)
            if room.name_taken(new_name, besides=target):
                raise LobbyError(f"Someone at this table is already called {new_name}.")
            ai.name = new_name
        if model is not None:
            choice = self.catalog.get(str(model))
            if choice is None:
                raise LobbyError("Unknown model.")
            if not choice.available:
                raise LobbyError(f"{choice.label} can't be used: {choice.missing_key()} is not set on the server.")
            if choice.id != ai.model:
                ai.model = choice.id
                ai.effort = choice.effort
        choice = self.catalog.get(ai.model)
        if effort is not None and choice is not None:
            value = str(effort).strip().lower()
            if not choice.efforts:
                ai.effort = None
            elif value not in choice.efforts:
                raise LobbyError(f"{choice.label} takes effort {', '.join(choice.efforts)}.")
            else:
                ai.effort = value
        if personality is not None:
            text = " ".join(str(personality).split())[:MAX_PERSONALITY_CHARS]
            ai.personality = text or DEFAULT_PERSONALITY
        return room

    def remove_ai(self, user: User, seat: Any) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        index = self._seat_index(room, seat)
        if room.seats[index].kind != "ai":
            raise LobbyError("That seat isn't an AI.")
        room.seats[index].clear()
        return room

    def kick(self, user: User, seat: Any) -> tuple[Room, User]:
        """Remove a person from the host's room for good. Mid-game an AI takes the seat
        (the server hands it over). Returns the room and the person removed."""
        room = self._hosted(user)
        index = self._seat_index(room, seat)
        target = room.seats[index].user
        if room.seats[index].kind != "human" or target is None:
            raise LobbyError("Only people can be kicked. Remove an AI instead.")
        if target is user:
            raise LobbyError("You can't kick yourself. Leave the room instead.")
        room.banned.add(target.id)
        self.leave(target, reason=f"was removed by {user.name}")
        return room, target

    def set_ready(self, user: User, ready: Any) -> Room:
        room = user.room
        if room is None:
            raise LobbyError("You're not in a room.")
        self._lobby_only(room)
        index = room.seat_of(user)
        assert index is not None
        room.seats[index].ready = bool(ready)
        return room

    def update_settings(self, user: User, **changes: Any) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        s = room.settings
        if changes.get("rounds") is not None:
            s.rounds = _int(changes["rounds"], "Discussion rounds", 1, 5)
        if changes.get("turn_seconds") is not None:
            value = _int(changes["turn_seconds"], "Turn time", 0, 3600)
            if value not in TURN_LIMITS:
                raise LobbyError(f"Turn time must be one of {', '.join(str(t) for t in TURN_LIMITS)} seconds.")
            s.turn_seconds = value
        if changes.get("debrief") is not None:
            s.debrief = bool(changes["debrief"])
        if "deck" in changes:
            deck = changes["deck"]
            if deck is None:
                s.deck = None
            else:
                if not isinstance(deck, list) or len(deck) > MAX_PLAYERS + 3:
                    raise LobbyError("The deck must be a list of roles.")
                try:
                    roles = [parse_role(str(r)) for r in deck]
                except DeckError as exc:
                    raise LobbyError(str(exc)) from exc
                for role in set(roles):
                    limit = MAX_COPIES.get(role, 1)
                    if roles.count(role) > limit:
                        raise LobbyError(f"At most {limit} {role.label} card(s).")
                s.deck = roles
        return room

    def start(self, user: User) -> Room:
        room = self._hosted(user)
        self._lobby_only(room)
        problem = room.start_problem(self.catalog)
        if problem:
            raise LobbyError(problem)
        room.status = "playing"
        room.chat_mark = room._chat_seq
        return room

    def reopen(self, user: User) -> Room:
        """After a game: back to the lobby with the same table, everyone unready."""
        room = self._hosted(user)
        if room.status != "finished":
            raise LobbyError("The game isn't over yet.")
        self.back_to_lobby(room)
        return room

    def back_to_lobby(self, room: Room) -> None:
        room.status = "lobby"
        room.game = None
        for s in room.seats:
            if s.kind == "human":
                s.ready = False
            s.taken_over, s.taken_over_at = False, None

    def say(self, user: User, text: Any) -> tuple[Room, dict[str, Any]]:
        room = user.room
        if room is None:
            raise LobbyError("You're not in a room.")
        if room.status == "playing":
            raise LobbyError("Table talk is off during the game: speak on your turn.")
        message = " ".join(str(text or "").split())
        if not message:
            raise LobbyError("Type a message first.")
        return room, room.post(message[:MAX_CHAT_CHARS], user)

    # ------------------------------------------------------------------ housekeeping

    def sweep(self, now: float | None = None) -> set[Room]:
        """Free lobby seats of people who went offline a while ago, and forget people who
        have been gone a long time. Returns the rooms that changed."""
        now = time.time() if now is None else now
        changed: set[Room] = set()
        for token, user in list(self.users.items()):
            if user.online or user.offline_since is None:
                continue
            away = now - user.offline_since
            room = user.room
            if room is not None and room.status != "playing" and away >= LOBBY_GRACE_SECONDS:
                still = self.leave(user, reason="left (disconnected)")
                changed.add(still if still is not None else room)
            if user.room is None and away >= FORGET_SECONDS:
                del self.users[token]
        return changed

    # ------------------------------------------------------------------ helpers

    def _seat(self, room: Room, user: User, index: int) -> None:
        seat = room.seats[index]
        seat.kind, seat.user, seat.ai, seat.ready, seat.taken_over = "human", user, None, False, False
        user.room = room

    def _seat_index(self, room: Room, seat: Any) -> int:
        index = _int(seat, "Seat", 0, room.size - 1)
        return index

    def _new_room_id(self) -> str:
        while True:
            room_id = "".join(secrets.choice(ROOM_ALPHABET) for _ in range(4))
            if room_id not in self.rooms:
                return room_id

    def _free_character(self, room: Room) -> dict[str, str]:
        for character in CHARACTERS:
            if not room.name_taken(character["name"]):
                return character
        return {"name": self._free_ai_name(room), "personality": DEFAULT_PERSONALITY}

    def _free_ai_name(self, room: Room) -> str:
        for character in CHARACTERS:
            if not room.name_taken(character["name"]):
                return character["name"]
        n = 1
        while room.name_taken(f"Stranger {n}"):
            n += 1
        return f"Stranger {n}"

    def _takeover_spec(self, name: str) -> AISpec:
        choice = self.catalog.takeover
        return AISpec(name, choice.id, choice.effort, TAKEOVER_PERSONALITY)


def _int(value: Any, what: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise LobbyError(f"{what} must be a number.") from None
    if not low <= number <= high:
        raise LobbyError(f"{what} must be between {low} and {high}.")
    return number
