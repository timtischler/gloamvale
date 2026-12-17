"""The web site: lobby rules (no network), and whole games over real WebSockets."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from gloamvale.web.catalog import load_catalog, parse_catalog
from gloamvale.web.lobby import LOBBY_GRACE_SECONDS, Lobby, LobbyError, clean_name
from gloamvale.web.server import WebServer

MENU = {
    "web": {"default_model": "practice", "takeover_model": "practice"},
    "models": [
        {"id": "practice", "label": "Practice AI", "provider": "mock", "model": "mock", "efforts": []},
        {"id": "flaky", "label": "Flaky AI", "provider": "mock", "model": "mock-flaky", "efforts": []},
        {
            "id": "grok",
            "label": "Grok",
            "provider": "xai",
            "model": "grok-test",
            "api_key_env": "GLOAMVALE_TEST_MISSING_KEY",
            "efforts": ["low", "high"],
            "effort": "low",
        },
        {
            "id": "sonnet",
            "label": "Sonnet",
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "efforts": ["low", "medium", "high"],
            "effort": "medium",
        },
    ],
}


def catalog():
    return parse_catalog(MENU)


def lobby_with(*names):
    lobby = Lobby(catalog())
    users = [lobby.connect(None, n) for n in names]
    for u in users:
        u.conns.add(object())  # online
    return lobby, users


# ---------------------------------------------------------------------- names and menu


def test_typed_names_are_cleaned_not_refused():
    assert clean_name("  Tim!! ") == "Tim"
    assert clean_name("123 Zed") == "Zed"
    assert clean_name("Mary-Jo O'Neil") == "Mary-Jo O'Neil"
    assert clean_name("x" * 40) == "x" * 24
    with pytest.raises(LobbyError):
        clean_name("🙂🙂")


def test_menu_marks_models_without_keys(monkeypatch):
    monkeypatch.delenv("GLOAMVALE_TEST_MISSING_KEY", raising=False)
    menu = catalog()
    assert menu.get("practice").available
    assert not menu.get("grok").available and menu.get("grok").missing_key() == "GLOAMVALE_TEST_MISSING_KEY"
    assert menu.get("sonnet").config("high").effort == "high"
    assert menu.get("sonnet").config("bogus").effort == "medium"  # falls back to the model's default
    assert menu.get("practice").config("high").effort is None


def test_shipped_menu_loads():
    menu = load_catalog(Path(__file__).parent.parent / "configs" / "web.toml")
    assert menu.get(menu.default_model) is not None
    assert any(m.llm.provider == "mock" for m in menu.models)


# ---------------------------------------------------------------------- rooms


def test_room_flow_from_open_to_startable():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "", 4)
    assert room.name == "Ann's table" and room.host is ann and room.seats[0].user is ann
    lobby.join(ben, room.id.lower())  # room codes are case-insensitive
    assert room.start_problem(lobby.catalog).startswith("Fill the 2 open seats")
    with pytest.raises(LobbyError, match="Only the host"):
        lobby.fill_with_ai(ben)
    lobby.fill_with_ai(ann)
    assert [s.kind for s in room.seats] == ["human", "human", "ai", "ai"]
    assert room.start_problem(lobby.catalog) == "Waiting for Ben to get ready."
    lobby.set_ready(ben, True)
    assert room.start_problem(lobby.catalog) is None
    with pytest.raises(LobbyError, match="Only the host"):
        lobby.start(ben)
    lobby.start(ann)
    assert room.status == "playing"
    with pytest.raises(LobbyError, match="in a game"):
        lobby.join(lobby.connect(None, "Cid"), room.id)


def test_names_must_differ_at_a_table_and_ais_give_way():
    lobby, (ann, mari, ann2) = lobby_with("Ann", "Marisol", "ann")
    room = lobby.create_room(ann, "x", 5)
    lobby.add_ai(ann)
    assert room.seats[1].ai.name == "Marisol"
    lobby.join(mari, room.id)
    assert room.seats[2].user is mari
    assert room.seats[1].ai.name != "Marisol"  # the AI took another name
    with pytest.raises(LobbyError, match="already called ann"):
        lobby.join(ann2, room.id)
    with pytest.raises(LobbyError, match="already called"):
        lobby.update_ai(ann, 1, name="marisol")


def test_kick_in_the_lobby_bars_the_room():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "x", 4)
    lobby.join(ben, room.id)
    with pytest.raises(LobbyError, match="yourself"):
        lobby.kick(ann, 0)
    lobby.kick(ann, 1)
    assert ben.room is None and room.seats[1].kind == "open"
    with pytest.raises(LobbyError, match="removed you"):
        lobby.join(ben, room.id)
    assert any("was removed by Ann" in m["text"] for m in room.chat)


def test_host_passes_on_and_empty_rooms_close():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "x", 4)
    lobby.join(ben, room.id)
    lobby.add_ai(ann)
    lobby.leave(ann)
    assert room.host is ben and room.id in lobby.rooms
    lobby.leave(ben)
    assert room.id not in lobby.rooms


def test_leaving_mid_game_hands_the_seat_to_an_ai():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "x", 3)
    lobby.join(ben, room.id)
    lobby.fill_with_ai(ann)
    lobby.set_ready(ben, True)
    lobby.start(ann)
    room.game = object()
    lobby.leave(ben)
    seat = room.seats[1]
    assert seat.kind == "ai" and seat.taken_over and seat.ai.name == "Ben" and seat.ai.model == "practice"
    assert lobby.handovers == [(room, 1)]
    lobby.leave(ann)
    assert lobby.closed == [room]  # no people left: the server stops the game


def test_table_size_and_ai_settings():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "x", 3)
    lobby.join(ben, room.id)
    lobby.add_ai(ann)
    lobby.set_size(ann, 5)
    assert room.size == 5
    lobby.set_size(ann, 3)  # drops the open seats
    assert [s.kind for s in room.seats] == ["human", "human", "ai"]
    with pytest.raises(LobbyError, match="between 3 and 10"):
        lobby.set_size(ann, 11)
    with pytest.raises(LobbyError, match="can't be used"):
        lobby.update_ai(ann, 2, model="grok")
    lobby.update_ai(ann, 2, model="sonnet", effort="high", personality="  Loud.  ")
    ai = room.seats[2].ai
    assert (ai.model, ai.effort, ai.personality) == ("sonnet", "high", "Loud.")
    with pytest.raises(LobbyError, match="takes effort"):
        lobby.update_ai(ann, 2, effort="max")
    lobby.update_ai(ann, 2, model="practice")
    assert room.seats[2].ai.effort is None


def test_shrinking_drops_open_seats_then_ais_but_never_people():
    lobby, (ann, ben, cid, dee) = lobby_with("Ann", "Ben", "Cid", "Dee")
    room = lobby.create_room(ann, "x", 5)
    lobby.join(ben, room.id)
    lobby.add_ai(ann)
    lobby.set_size(ann, 3)  # the open seats go first, then the AI
    assert [s.kind for s in room.seats] == ["human", "human", "ai"]
    lobby.set_size(ann, 4)
    lobby.join(cid, room.id)
    lobby.set_size(ann, 3)
    assert [s.name for s in room.seats] == ["Ann", "Ben", "Cid"]
    lobby.set_size(ann, 4)
    lobby.join(dee, room.id)
    with pytest.raises(LobbyError, match="Kick someone"):
        lobby.set_size(ann, 3)


def test_custom_decks_are_checked():
    lobby, (ann,) = lobby_with("Ann")
    room = lobby.create_room(ann, "x", 3)
    lobby.fill_with_ai(ann)
    lobby.update_settings(ann, deck=["werewolf", "werewolf", "seer", "robber", "villager"])
    assert "6 cards" in room.start_problem(lobby.catalog)
    with pytest.raises(LobbyError, match="At most 2 Werewolf"):
        lobby.update_settings(ann, deck=["werewolf"] * 3 + ["seer", "robber", "villager"])
    with pytest.raises(LobbyError, match="Unknown role"):
        lobby.update_settings(ann, deck=["dragon"])
    lobby.update_settings(ann, deck=["werewolf", "werewolf", "seer", "robber", "troublemaker", "villager"])
    assert room.start_problem(lobby.catalog) is None
    with pytest.raises(LobbyError, match="Turn time"):
        lobby.update_settings(ann, turn_seconds=45)
    lobby.update_settings(ann, deck=None, rounds=2, turn_seconds=60, debrief=False)
    assert (room.settings.deck, room.settings.rounds, room.settings.turn_seconds, room.settings.debrief) == (None, 2, 60, False)


def test_people_who_drop_out_of_a_lobby_lose_their_seat_after_a_while():
    lobby, (ann, ben) = lobby_with("Ann", "Ben")
    room = lobby.create_room(ann, "x", 4)
    lobby.join(ben, room.id)
    ben.conns.clear()
    ben.offline_since = 1000.0
    assert lobby.sweep(now=1000.0 + LOBBY_GRACE_SECONDS - 1) == set()
    assert lobby.sweep(now=1000.0 + LOBBY_GRACE_SECONDS) == {room}
    assert ben.room is None and room.seats[1].kind == "open"


# ---------------------------------------------------------------------- over the network


class Browser:
    """A scripted browser tab: speaks the site's WebSocket protocol."""

    def __init__(self, url: str, name: str | None, token: str | None = None, *, auto: bool = True):
        self.url, self.name, self.token, self.auto = url, name, token, auto
        self.messages: list[dict] = []
        self.room: dict | None = None
        self.user: dict | None = None
        self.answered = 0
        self.ws = None
        self.reader: asyncio.Task | None = None

    async def open(self) -> Browser:
        self.ws = await connect(self.url)
        await self.send("hello", name=self.name, token=self.token)
        self.reader = asyncio.create_task(self._read())
        await self.until(lambda b: b.user is not None or b.got("need_name"))
        return self

    async def close(self) -> None:
        await self.ws.close()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)

    async def send(self, kind: str, **data) -> None:
        await self.ws.send(json.dumps({"type": kind, **data}))

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                self.messages.append(msg)
                if msg["type"] == "welcome":
                    self.token, self.user = msg["token"], msg["user"]
                elif msg["type"] == "room":
                    self.room = msg["room"]
                elif msg["type"] in ("choose", "speak") and self.auto:
                    await self.answer(msg)
        except ConnectionClosed:
            pass

    async def answer(self, msg: dict) -> None:
        if msg["type"] == "choose":
            options = [o["id"] for o in msg["request"]["options"]]
            value = next((o for o in options if o != "skip"), options[0])
        else:
            value = "Good game." if msg["request"]["kind"] == "debrief" else f"I'm {self.name}, and I'm a Villager."
        self.answered += 1
        await self.send("reply", id=msg["id"], value=value)

    def got(self, kind: str) -> list[dict]:
        return [m for m in self.messages if m["type"] == kind]

    def events(self, kind: str | None = None) -> list[dict]:
        return [m["event"] for m in self.got("event") if kind is None or m["event"]["kind"] == kind]

    async def until(self, check, timeout: float = 20.0) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not check(self):
            if loop.time() > end:
                raise AssertionError(f"timed out; last messages: {[m['type'] for m in self.messages[-8:]]}")
            await asyncio.sleep(0.01)


async def start_server(runs: Path | None = None) -> tuple[WebServer, asyncio.Event, asyncio.Task, str]:
    server = WebServer(catalog(), port=0, runs_dir=runs, log=lambda s: None, sweep_every=3600)
    stop = asyncio.Event()
    task = asyncio.create_task(server.run(stop))
    await asyncio.wait_for(server.bound.wait(), 5)
    return server, stop, task, f"ws://127.0.0.1:{server.port}/ws"


def run(scenario):
    return asyncio.run(asyncio.wait_for(scenario(), 60))


def finished(b: Browser) -> bool:
    return b.room is not None and b.room["status"] == "finished"


def test_two_people_and_two_ais_play_a_whole_game(tmp_path):
    async def scenario():
        server, stop, task, url = await start_server(tmp_path)
        ann = await Browser(url, "Ann").open()
        ben = await Browser(url, "Ben").open()
        await ann.send("create_room", name="Fireside", size=4)
        await ann.until(lambda b: b.room is not None)
        room_id = ann.room["id"]
        await ben.until(lambda b: any(r["id"] == room_id for r in (b.got("rooms")[-1]["rooms"] if b.got("rooms") else [])))
        await ben.send("join_room", room=room_id)
        await ben.until(lambda b: b.room is not None and b.room["id"] == room_id)
        await ann.send("fill_ai")
        await ann.send("settings", rounds=1)
        await ann.send("start")  # Ben is not ready yet
        await ann.until(lambda b: any("get ready" in m["message"] for m in b.got("error")))
        await ben.send("ready", ready=True)
        await ann.until(lambda b: b.room["can_start"])
        await ann.send("chat", text="Good luck, everyone!")
        await ann.send("start")
        await ann.until(finished, timeout=40)
        await ben.until(finished, timeout=40)
        stop.set()
        await task
        return ann, ben

    ann, ben = run(scenario)
    for b in (ann, ben):
        kinds = [e["kind"] for e in b.events()]
        for kind in ("setup", "deal", "night_start", "day_start", "speech", "votes", "reveal", "result", "debrief"):
            assert kind in kinds, (b.name, kind)
        assert all(e["audience"] in ("public", b.name) for e in b.events())  # seat view only
        assert len(b.events("deal")) == 1
        assert all("at" in m for m in b.got("event"))
        assert b.answered >= 3  # speech, vote, take
    said = [e["data"]["said"] for e in ann.events("speech")]
    assert "I'm Ben, and I'm a Villager." in said
    assert any(m["message"]["text"] == "Good luck, everyone!" for m in ben.got("chat"))
    runs = list(tmp_path.iterdir())
    assert len(runs) == 1 and (runs[0] / "transcript.md").is_file() and (runs[0] / "agents").is_dir()


def test_host_kicks_a_slow_player_mid_game_and_an_ai_finishes_their_seat():
    async def scenario():
        server, stop, task, url = await start_server()
        ann = await Browser(url, "Ann").open()
        ben = await Browser(url, "Ben", auto=False).open()  # never answers
        await ann.send("create_room", size=3)
        await ann.until(lambda b: b.room is not None)
        await ben.send("join_room", room=ann.room["id"])
        await ben.until(lambda b: b.room is not None)
        await ann.send("fill_ai")
        await ben.send("ready", ready=True)
        await ann.until(lambda b: b.room["can_start"])
        await ann.send("settings", rounds=1)
        await ann.send("start")
        await ben.until(lambda b: b.got("choose") or b.got("speak"), timeout=30)
        ben_seat = next(s["index"] for s in ann.room["seats"] if s["name"] == "Ben")
        await ann.send("kick", seat=ben_seat)
        await ben.until(lambda b: b.got("kicked") and b.room is None)
        await ann.until(finished, timeout=40)
        stop.set()
        await task
        return ann, ben

    ann, ben = run(scenario)
    seat = next(s for s in ann.room["seats"] if s["name"] == "Ben")
    assert seat["kind"] == "ai" and seat["taken_over"]
    chat = [m["message"]["text"] for m in ann.got("chat")]
    assert "Ben was removed by Ann." in chat
    assert any(t.startswith("An AI (Practice AI) plays Ben's seat") for t in chat)
    assert "Ben" in ann.events("votes")[0]["data"]["votes"]  # the AI voted for Ben's seat
    assert not ben.got("event") or ben.events()[-1]["kind"] != "result"  # Ben saw nothing after leaving


def test_a_reloaded_tab_gets_the_game_so_far_and_the_open_question():
    async def scenario():
        server, stop, task, url = await start_server()
        ann = await Browser(url, "Ann", auto=False).open()
        await ann.send("create_room", size=3)
        await ann.until(lambda b: b.room is not None)
        await ann.send("fill_ai")
        await ann.send("start")
        await ann.until(lambda b: b.got("choose") or b.got("speak"), timeout=30)
        first = (ann.got("choose") + ann.got("speak"))[0]
        seen = len(ann.got("event"))
        token = ann.token
        await ann.close()
        again = await Browser(url, None, token=token, auto=True).open()
        await again.until(finished, timeout=40)
        stop.set()
        await task
        return first, seen, again

    first, seen, again = run(scenario)
    types = [m["type"] for m in again.messages]
    assert types[:3] == ["welcome", "rooms", "room"]
    assert "game_reset" in types
    replayed = again.got("event")
    assert len(replayed) >= seen
    asked = again.got(first["type"])
    assert asked and asked[0]["id"] == first["id"]  # the same question, asked again


def test_unknown_token_without_a_name_asks_for_one():
    async def scenario():
        server, stop, task, url = await start_server()
        tab = await Browser(url, None, token="nope").open()
        stop.set()
        await task
        return tab

    tab = run(scenario)
    assert tab.got("need_name") and tab.user is None


def test_the_site_serves_its_page_and_nothing_else():
    async def scenario():
        server, stop, task, url = await start_server()
        base = f"http://127.0.0.1:{server.port}"

        def fetch(path):
            try:
                with urllib.request.urlopen(base + path, timeout=5) as resp:
                    return resp.status, resp.headers.get("Content-Type"), resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, None, b""

        results = [await asyncio.to_thread(fetch, p) for p in ("/", "/app.js", "/style.css", "/../pyproject.toml", "/server.py")]
        stop.set()
        await task
        return results

    page, js, css, escape, source = run(scenario)
    assert page[0] == 200 and page[1].startswith("text/html") and b"/app.js" in page[2]
    assert js[0] == 200 and js[1].startswith("text/javascript")
    assert css[0] == 200 and css[1].startswith("text/css")
    assert escape[0] == 404 and source[0] == 404


def test_a_person_who_runs_out_of_time_gets_the_moderators_fallback():
    from gloamvale.protocol import SpeechRequest
    from gloamvale.web.seat import WebSeat

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    async def scenario():
        seat = WebSeat("Ann", send, turn_seconds=0.05)
        with pytest.raises(TimeoutError):
            await seat.speak(SpeechRequest(1, 1, "Speak.", 100))
        return seat

    seat = asyncio.run(scenario())
    assert sent[0]["type"] == "speak" and 0 <= sent[0]["seconds_left"] <= 0.1
    assert sent[-1] == {"type": "cancel", "id": sent[0]["id"], "reason": "time"}
    assert not seat.pending


def test_an_ai_that_takes_a_seat_answers_the_question_left_open():
    from gloamvale.players.bots import RandomBot
    from gloamvale.protocol import ChoiceRequest, Event, Option
    from gloamvale.web.seat import WebSeat

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    async def scenario():
        seat = WebSeat("Ann", send)
        await seat.observe(Event(1, "setup", "setup", "A game begins.", data={"players": ["Ann", "Ben", "Cid"], "deck": []}))
        request = ChoiceRequest("vote", "Vote.", (Option("Ben", "Vote for Ben"), Option("Cid", "Vote for Cid")))
        asking = asyncio.create_task(seat.choose(request))
        await asyncio.sleep(0.01)
        assert sent[-1]["type"] == "choose"
        await seat.hand_to(RandomBot("Ann", seed=1))
        reply = await asyncio.wait_for(asking, 2)
        await seat.observe(Event(2, "day", "speech", "Ben: hi", data={"speaker": "Ben", "said": "hi"}))
        return reply, seat

    reply, seat = asyncio.run(scenario())
    assert reply.value in ("Ben", "Cid")
    assert seat.delegate is not None and len(seat.seen) == 2
    assert [m["type"] for m in sent] == ["event", "choose"]  # nothing more reaches the person who left
