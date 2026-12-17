"""Networked play over real WebSocket connections on localhost."""

import asyncio
import json

from test_console import Keyboard
from websockets.asyncio.client import connect

from gloamvale.moderator import GameSettings
from gloamvale.net.client import GameClient
from gloamvale.net.server import GameServer, RemotePlayer
from gloamvale.players.bots import RandomBot
from gloamvale.players.console import ConsoleIO
from gloamvale.roles import Role

CODE = "c0de"


def deal(*roles):
    return [Role(r) for r in roles]


async def start(players, settings):
    server = GameServer(players, settings, code=CODE, port=0, log=lambda s: None)
    task = asyncio.create_task(server.run())
    await asyncio.wait_for(server.bound.wait(), 5)
    return server, task, f"ws://127.0.0.1:{server.port}"


def keyboard_client(url, name, lines, code=CODE):
    kb = Keyboard(lines)
    io = ConsoleIO(readline=kb.readline, write=kb.write)
    return GameClient(url, name, code, io=io, color=False, retries=0), kb


async def raw_bot(url, name, *, last_seq=0, stop_at_first_request=False, answer=True):
    """A bare protocol client: answers every question with the first option or 'hello'."""
    seen = []
    async with connect(url) as ws:
        await ws.send(json.dumps({"type": "hello", "name": name, "code": CODE, "last_seq": last_seq}))
        async for raw in ws:
            msg = json.loads(raw)
            seen.append(msg)
            if msg["type"] in ("choose", "speak"):
                if stop_at_first_request:
                    return seen
                if answer:
                    value = msg["request"]["options"][0]["id"] if msg["type"] == "choose" else "hello"
                    await ws.send(json.dumps({"type": "reply", "id": msg["id"], "value": value}))
            if msg["type"] in ("game_over", "error"):
                return seen
    return seen


def test_two_remote_humans_play_a_full_game():
    async def scenario():
        players = [RemotePlayer("Ann"), RemotePlayer("Ben"), RandomBot("Cid"), RandomBot("Dee")]
        settings = GameSettings(
            fixed_deal=deal("seer", "robber", "werewolf", "villager", "werewolf", "drunk", "troublemaker"),
            discussion_rounds=1,
            seed=1,
        )
        server, task, url = await start(players, settings)
        ann, ann_kb = keyboard_client(url, "Ann", ["1", "Ann here, I'm the Seer.", "Cid"])
        ben, ben_kb = keyboard_client(url, "ben", ["1", "Ben here.", "Cid"])  # names are case-insensitive
        codes = await asyncio.gather(ann.run(), ben.run())
        return await task, codes, ann_kb.text, ben_kb.text

    result, codes, ann_out, ben_out = asyncio.run(asyncio.wait_for(scenario(), 30))
    assert codes == [0, 0]
    assert result.fallbacks == 0
    assert result.votes["Ann"] == "Cid" and result.votes["Ben"] == "Cid"
    assert result.final_roles["Ben"] is Role.SEER  # Ben robbed Ann after she looked
    assert "[only you] You look at Ben's card: Robber." in ann_out
    assert "look at your new card: Seer" in ben_out
    assert "new card" not in ann_out.split("=== RESULT ===")[0]
    assert ann_out.count("Your card:") == 1 and ben_out.count("Your card:") == 1
    assert "Ann: Ann here, I'm the Seer." in ben_out
    assert "Game over" in ann_out and "Game over" in ben_out


def test_wrong_code_and_unknown_seat_are_refused():
    async def scenario():
        players = [RemotePlayer("Ann"), RandomBot("Cid"), RandomBot("Dee")]
        server, task, url = await start(players, GameSettings(seed=1, discussion_rounds=1))
        bad_code, kb1 = keyboard_client(url, "Ann", [], code="nope")
        bad_seat, kb2 = keyboard_client(url, "Zed", [])
        codes = await asyncio.gather(bad_code.run(), bad_seat.run())
        assert not server.started
        task.cancel()
        return codes, kb1.text, kb2.text

    codes, out1, out2 = asyncio.run(asyncio.wait_for(scenario(), 15))
    assert codes == [1, 1]
    assert "Wrong game code" in out1
    assert "No remote seat by that name" in out2 and "Ann" in out2


def test_unanswered_questions_time_out_and_are_cancelled():
    async def scenario():
        players = [RemotePlayer("Ann"), RandomBot("Cid"), RandomBot("Dee")]
        settings = GameSettings(
            fixed_deal=deal("seer", "werewolf", "villager", "werewolf", "robber", "drunk"),
            discussion_rounds=1,
            seed=1,
            decision_timeout=0.3,
            debrief=False,  # this test counts in-game decisions only
        )
        server, task, url = await start(players, settings)
        seen = await raw_bot(url, "Ann", answer=False)
        return await task, seen

    result, seen = asyncio.run(asyncio.wait_for(scenario(), 20))
    cancels = [m for m in seen if m["type"] == "cancel"]
    assert len(cancels) == 3  # Seer look, speech, vote
    assert result.fallbacks == 3
    assert seen[-1]["type"] == "game_over"


def test_reconnect_replays_missed_events_and_reasks_the_open_question():
    async def scenario():
        players = [RemotePlayer("Ann"), RandomBot("Cid"), RandomBot("Dee")]
        settings = GameSettings(
            fixed_deal=deal("seer", "werewolf", "villager", "werewolf", "robber", "drunk"),
            discussion_rounds=1,
            seed=1,
        )
        server, task, url = await start(players, settings)
        first = await raw_bot(url, "Ann", stop_at_first_request=True)
        last_seq = max(m["event"]["seq"] for m in first if m["type"] == "event")
        question = first[-1]
        await asyncio.sleep(0.1)  # let the server notice the drop
        second = await raw_bot(url, "Ann", last_seq=last_seq)
        return await task, first, second, last_seq, question

    result, first, second, last_seq, question = asyncio.run(asyncio.wait_for(scenario(), 20))
    assert question["type"] == "choose"
    replayed = [m["event"]["seq"] for m in second if m["type"] == "event"]
    assert replayed and min(replayed) > last_seq  # nothing shown twice
    reasked = [m for m in second if m["type"] == "choose"]
    assert reasked[0]["id"] == question["id"]
    assert result.fallbacks == 0
    assert second[-1]["type"] == "game_over"
