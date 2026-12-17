"""Command line: run games from a config, run bot-only games, check a config.

    gloamvale play configs/example.toml
    gloamvale play configs/mock.toml --seed 3
    gloamvale bots 6 --seed 1
    gloamvale check configs/example.toml [--ping]
    gloamvale host configs/anthropic.toml --remote Sam --bind 0.0.0.0
    gloamvale join ws://HOST:8765 --name Sam --code CODE
    gloamvale debrief latest --config configs/anthropic.toml
    gloamvale web [--bind 0.0.0.0] [--port 8000]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .gameconfig import (
    GameConfig,
    build_players,
    credential_problems,
    human_name,
    load_config,
    load_dotenv,
    remote_names,
    with_human,
    with_remote,
)
from .net.client import join_game
from .net.server import GameServer, new_game_code
from .postgame import debrief_saved_run, latest_run
from .llm.clients import make_client
from .llm.config import ConfigError
from .moderator import GameResult, GameSettings, Moderator
from .players.bots import RandomBot
from .players.llm_agent import LLMAgent
from .protocol import MODERATOR, PUBLIC, Event, FatalPlayerError

NAMES = ["Ada", "Bram", "Cleo", "Dov", "Esme", "Finn", "Gus", "Hana", "Ivo", "Juno"]


class Style:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def __call__(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text


def console_listener(spoilers: bool, color: bool) -> Callable[[Event], None]:
    s = Style(color)
    headers = {
        "setup": "=== SETUP ===",
        "night_start": "=== NIGHT ===",
        "day_start": "=== DAY ===",
        "vote_call": "=== VOTE ===",
        "deaths": "=== RESULT ===",
        "debrief_start": "=== AFTER THE GAME ===",
    }

    def on_event(e: Event) -> None:
        if e.kind in headers:
            print("\n" + s("1", headers[e.kind]))
        if e.audience == PUBLIC:
            if e.kind in ("speech", "debrief"):
                print(s("1;36", f"{e.data['speaker']}: ") + e.data["said"])
            elif e.kind == "call":
                print(s("2", e.text))
            elif e.kind == "turn":
                return
            elif e.kind == "result":
                print(s("1;32", e.text))
            else:
                print(e.text)
        elif not spoilers:
            return
        elif e.audience == MODERATOR:
            if e.kind == "thoughts":
                print(s("2;35", f"    ({e.text})"))
            elif e.kind == "fallback":
                print(s("33", f"    [!] {e.text}"))
            else:
                print(s("2;33", f"    [secret] {e.text}"))
        else:
            print(s("2;34", f"    [to {e.audience}] {e.text}"))

    return on_event


def write_run(
    out_dir: Path,
    result: GameResult,
    players: list,
    config_desc: list[str],
    config_path: Path | None = None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "events.jsonl").open("w", encoding="utf-8") as fh:
        for e in result.events:
            fh.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")
    summary = result.to_dict()
    summary["players_config"] = config_desc
    if config_path is not None:
        summary["config"] = str(config_path)
    (out_dir / "result.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    lines = [f"# Gloamvale game (seed {result.seed})", "", "## Players", ""]
    lines += [f"- {d}" for d in config_desc]
    lines += ["", "## Transcript (spectator view)", ""]
    for e in result.events:
        if e.kind == "turn":
            continue
        if e.audience == PUBLIC:
            lines.append(f"- {e.text}")
        elif e.audience == MODERATOR:
            lines.append(f"  - *[{e.kind}] {e.text}*")
        else:
            lines.append(f"  - *[to {e.audience}] {e.text}*")
    (out_dir / "transcript.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    agents_dir = out_dir / "agents"
    for p in players:
        if isinstance(p, LLMAgent):
            agents_dir.mkdir(exist_ok=True)
            with (agents_dir / f"{p.name}.jsonl").open("w", encoding="utf-8") as fh:
                for call in p.calls:
                    fh.write(json.dumps(call.to_dict(), ensure_ascii=False) + "\n")


def print_usage(players: list, result: GameResult) -> None:
    agents = [p for p in players if isinstance(p, LLMAgent)]
    if not agents:
        return
    print("\nModel usage:")
    for a in agents:
        u = a.client.usage
        failed = sum(1 for c in a.calls if not c.ok)
        print(
            f"  {a.name:<10} {a.llm_label:<45} calls {u.calls:>3}  in {u.input_tokens:>7}  "
            f"out {u.output_tokens:>6}  bad replies {failed}  API errors {u.errors}"
        )
    print(f"  Moderator fallbacks: {result.fallbacks}")


async def run_game(
    config: GameConfig, *, spoilers: bool, color: bool, out_root: Path | None, quiet: bool
) -> GameResult:
    seed = config.settings.seed
    players = build_players(config, seed=seed)
    human = human_name(config)
    # With a person at the table, the console shows only their seat's view (the
    # ConsolePlayer renders it); the spectator listener would spoil the game.
    listeners = [] if (quiet or human) else [console_listener(spoilers, color)]
    print("Players:")
    for spec in config.players:
        print(f"  {spec.describe()}")
    if human:
        print(f"\nYou are playing as {human}. Agents can take a while to answer; "
              "press Ctrl+C to quit.")
    moderator = Moderator(players, config.settings, listeners)
    started = time.monotonic()
    result = await moderator.run()
    finish_run(config, players, result, started, out_root)
    return result


def finish_run(
    config: GameConfig, players: list, result: GameResult, started: float, out_root: Path | None
) -> None:
    print(f"\nGame finished in {time.monotonic() - started:.1f}s (seed {result.seed}).")
    print_usage(players, result)
    if out_root is not None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = out_root / f"{stamp}-seed{result.seed}"
        write_run(out_dir, result, players, [s.describe() for s in config.players], config.source)
        print(f"Logs written to {out_dir}")


def _lan_address() -> str | None:
    try:
        address = socket.gethostbyname(socket.gethostname())
    except OSError:
        return None
    return None if address.startswith("127.") else address


async def host_game(
    config: GameConfig,
    *,
    bind: str,
    port: int,
    code: str,
    spoilers: bool,
    color: bool,
    out_root: Path | None,
) -> GameResult:
    players = build_players(config, seed=config.settings.seed)
    human = human_name(config)
    listeners = [] if human else [console_listener(spoilers, color)]
    server = GameServer(players, config.settings, code=code, host=bind, port=port, listeners=listeners)
    print("Players:")
    for spec in config.players:
        print(f"  {spec.describe()}")
    task = asyncio.create_task(server.run())
    bound = asyncio.create_task(server.bound.wait())
    await asyncio.wait({task, bound}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()  # raises the bind error, e.g. port already in use
    host_for_url = bind
    if bind in ("0.0.0.0", "::", ""):
        host_for_url = _lan_address() or socket.gethostname()
    print(f"\nHosting on {bind}:{server.port}. Game code: {code}")
    print("Each remote player runs:")
    for name in remote_names(config):
        print(f"  uv run gloamvale join ws://{host_for_url}:{server.port} --name {name} --code {code}")
    if bind.startswith("127."):
        print("(Only this computer can connect. Use --bind 0.0.0.0 to accept players on your network.)")
    if not human and not spoilers:
        print("(This console shows public events only. Use --spoilers for the full spectator view.)")
    print("\nWaiting for players to join...")
    started = time.monotonic()
    result = await task
    finish_run(config, players, result, started, out_root)
    return result


async def serve_web(models: Path, *, bind: str, port: int, out_root: Path | None) -> None:
    from .web.catalog import load_catalog
    from .web.server import WebServer

    if models.is_file():
        catalog = load_catalog(models)
    else:
        print(f"warning: {models} not found; only the offline practice AI is on the menu.", file=sys.stderr)
        catalog = load_catalog(None)
    print("AI menu:")
    for choice in catalog.models:
        missing = choice.missing_key()
        note = f"  (unavailable: {missing} is not set)" if missing else ""
        print(f"  {choice.label:<32} {choice.llm.provider}/{choice.llm.model}{note}")
    server = WebServer(catalog, host=bind, port=port, runs_dir=out_root)
    task = asyncio.create_task(server.run())
    bound = asyncio.create_task(server.bound.wait())
    await asyncio.wait({task, bound}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()  # raises the bind error, e.g. port already in use
    print(f"\nGloamvale is open at http://127.0.0.1:{server.port}" if bind in ("127.0.0.1", "localhost")
          else f"\nGloamvale is listening on {bind}:{server.port}")
    if bind in ("0.0.0.0", "::", ""):
        lan = _lan_address()
        if lan:
            print(f"Others on your network open http://{lan}:{server.port}")
    elif bind.startswith("127."):
        print("(Only this computer can connect. Use --bind 0.0.0.0 to let others on your network join.)")
    print("Press Ctrl+C to stop.")
    await task


async def ping(config: GameConfig) -> int:
    failures = 0
    for spec in config.players:
        if spec.llm is None:
            continue
        try:
            client = make_client(spec.llm)
            started = time.monotonic()
            resp = await client.complete(
                "You are a connectivity check. Reply with exactly: {\"ok\": true}",
                "Reply now.",
            )
            print(f"  OK   {spec.name}: {spec.llm.label()} -> {resp.text[:60]!r} ({time.monotonic() - started:.1f}s)")
        except Exception as exc:
            failures += 1
            print(f"  FAIL {spec.name}: {spec.llm.label()} -> {type(exc).__name__}: {exc}")
    return failures


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> None:
    _configure_stdout()
    parser = argparse.ArgumentParser(prog="gloamvale", description="Gloamvale game runner")
    sub = parser.add_subparsers(dest="command", required=True)

    p_play = sub.add_parser("play", help="play a game from a TOML config")
    p_play.add_argument("config", type=Path)
    p_play.add_argument("--seed", type=int)
    p_play.add_argument("--rounds", type=int, help="override discussion rounds")
    p_play.add_argument("--out", type=Path, default=Path("runs"), help="log directory (default: runs)")
    p_play.add_argument("--no-logs", action="store_true")
    p_play.add_argument("--no-spoilers", action="store_true", help="show only public events")
    p_play.add_argument("--no-color", action="store_true")
    p_play.add_argument("--quiet", action="store_true", help="print only the summary")
    p_play.add_argument(
        "--human",
        metavar="NAME",
        help="play yourself: take over the seat with this name, or add a new seat",
    )
    p_play.add_argument("--no-debrief", action="store_true", help="skip the players' takes after the game")
    p_play.add_argument(
        "--decision-timeout", type=float, metavar="SECONDS",
        help="seconds a player may take per decision; 0 means no limit (overrides the config)",
    )

    p_bots = sub.add_parser("bots", help="play a game with random bots (no LLMs)")
    p_bots.add_argument("players", type=int)
    p_bots.add_argument("--seed", type=int)
    p_bots.add_argument("--rounds", type=int, default=1)
    p_bots.add_argument("--no-spoilers", action="store_true")
    p_bots.add_argument("--no-color", action="store_true")

    p_check = sub.add_parser("check", help="validate a config and its credentials")
    p_check.add_argument("config", type=Path)
    p_check.add_argument("--ping", action="store_true", help="send one tiny request per player")

    p_host = sub.add_parser("host", help="host a networked game that remote players join")
    p_host.add_argument("config", type=Path)
    p_host.add_argument(
        "--remote", metavar="NAME", action="append", default=[],
        help="a seat for a remote player (repeatable); takes over a seat with that name or adds one",
    )
    p_host.add_argument("--human", metavar="NAME", help="also play yourself at this console")
    p_host.add_argument("--no-debrief", action="store_true", help="skip the players' takes after the game")
    p_host.add_argument(
        "--decision-timeout", type=float, metavar="SECONDS",
        help="seconds a player may take per decision; 0 means no limit (overrides the config)",
    )
    p_host.add_argument("--bind", default="127.0.0.1", help="address to listen on (0.0.0.0 for your network)")
    p_host.add_argument("--port", type=int, default=8765)
    p_host.add_argument("--code", help="game code players must give (default: random)")
    p_host.add_argument("--seed", type=int)
    p_host.add_argument("--rounds", type=int)
    p_host.add_argument("--spoilers", action="store_true", help="show the spectator view on the host console")
    p_host.add_argument("--out", type=Path, default=Path("runs"))
    p_host.add_argument("--no-logs", action="store_true")
    p_host.add_argument("--no-color", action="store_true")

    p_join = sub.add_parser("join", help="join a hosted game")
    p_join.add_argument("url", help="e.g. ws://192.168.1.20:8765")
    p_join.add_argument("--name", required=True, help="your seat name, as the host set it")
    p_join.add_argument("--code", required=True, help="the game code the host shows")
    p_join.add_argument("--no-color", action="store_true")

    p_web = sub.add_parser("web", help="run the web site: open rooms, fill seats with people or AIs, play")
    p_web.add_argument(
        "--models", type=Path, default=Path("configs/web.toml"),
        help="the AI model menu hosts pick from (default: configs/web.toml)",
    )
    p_web.add_argument("--bind", default="127.0.0.1", help="address to listen on (0.0.0.0 for your network)")
    p_web.add_argument("--port", type=int, default=8000)
    p_web.add_argument("--out", type=Path, default=Path("runs"), help="log directory (default: runs)")
    p_web.add_argument("--no-logs", action="store_true")

    p_debrief = sub.add_parser("debrief", help="ask the agents of a finished, saved game for their take")
    p_debrief.add_argument("run", help='a folder in runs/, or "latest"')
    p_debrief.add_argument("--config", type=Path, help="the game's config (default: the one saved with the run)")
    p_debrief.add_argument("--runs", type=Path, default=Path("runs"), help="where saved games live")
    p_debrief.add_argument("--no-human", action="store_true", help="don't ask a human seat for a take")
    p_debrief.add_argument("--no-color", action="store_true")

    args = parser.parse_args(argv)
    load_dotenv()
    color = sys.stdout.isatty() and not getattr(args, "no_color", False)

    try:
        if args.command == "play":
            config = load_config(args.config)
            if args.human:
                config = with_human(config, args.human)
            settings = config.settings
            if args.seed is not None:
                settings = replace(settings, seed=args.seed)
            if args.rounds is not None:
                settings = replace(settings, discussion_rounds=args.rounds)
            if args.no_debrief:
                settings = replace(settings, debrief=False)
            if args.decision_timeout is not None:
                settings = replace(
                    settings, decision_timeout=args.decision_timeout if args.decision_timeout > 0 else None
                )
            config = replace(config, settings=settings)
            problems = credential_problems(config)
            for problem in problems:
                print(f"warning: {problem}", file=sys.stderr)
            asyncio.run(
                run_game(
                    config,
                    spoilers=not args.no_spoilers,
                    color=color,
                    out_root=None if args.no_logs else args.out,
                    quiet=args.quiet,
                )
            )
        elif args.command == "bots":
            n = args.players
            if not 3 <= n <= len(NAMES):
                parser.error(f"players must be between 3 and {len(NAMES)}")
            bots = [RandomBot(NAMES[i], seed=f"{args.seed}-{i}") for i in range(n)]
            settings = GameSettings(seed=args.seed, discussion_rounds=args.rounds)
            moderator = Moderator(bots, settings, [console_listener(not args.no_spoilers, color)])
            asyncio.run(moderator.run())
        elif args.command == "check":
            config = load_config(args.config)
            print(f"Config OK: {len(config.players)} players, "
                  f"{config.settings.discussion_rounds} discussion round(s).")
            for spec in config.players:
                print(f"  {spec.describe()}")
            problems = credential_problems(config)
            for problem in problems:
                print(f"  missing: {problem}")
            if args.ping:
                print("Pinging models (sends one short request each):")
                sys.exit(1 if asyncio.run(ping(config)) else 0)
        elif args.command == "host":
            config = load_config(args.config)
            if args.human:
                config = with_human(config, args.human)
            for name in args.remote:
                config = with_remote(config, name)
            if not remote_names(config):
                parser.error("add at least one --remote NAME seat (or type = \"remote\" in the config)")
            settings = config.settings
            if args.seed is not None:
                settings = replace(settings, seed=args.seed)
            if args.rounds is not None:
                settings = replace(settings, discussion_rounds=args.rounds)
            if args.no_debrief:
                settings = replace(settings, debrief=False)
            if args.decision_timeout is not None:
                settings = replace(
                    settings, decision_timeout=args.decision_timeout if args.decision_timeout > 0 else None
                )
            config = replace(config, settings=settings)
            for problem in credential_problems(config):
                print(f"warning: {problem}", file=sys.stderr)
            asyncio.run(
                host_game(
                    config,
                    bind=args.bind,
                    port=args.port,
                    code=args.code or new_game_code(),
                    spoilers=args.spoilers,
                    color=color,
                    out_root=None if args.no_logs else args.out,
                )
            )
        elif args.command == "debrief":
            run_dir = latest_run(args.runs) if args.run == "latest" else Path(args.run)
            config_path = args.config
            if config_path is None:
                saved = json.loads((run_dir / "result.json").read_text(encoding="utf-8")).get("config")
                if not saved:
                    parser.error("this run has no saved config path; pass --config")
                config_path = Path(saved)
            config = load_config(config_path)
            print(f"Debriefing {run_dir} with the agents from {config_path}...")
            debrief = asyncio.run(
                debrief_saved_run(
                    run_dir,
                    config,
                    listeners=[console_listener(False, color)],
                    ask_humans=not args.no_human,
                )
            )
            print("\nModel usage:")
            for agent in debrief.agents:
                u = agent.client.usage
                print(f"  {agent.name:<10} {agent.llm_label:<45} calls {u.calls:>3}  "
                      f"in {u.input_tokens:>7}  out {u.output_tokens:>6}")
            print(f"Saved to {run_dir / 'transcript.md'} (and events.jsonl).")
        elif args.command == "web":
            asyncio.run(
                serve_web(
                    args.models,
                    bind=args.bind,
                    port=args.port,
                    out_root=None if args.no_logs else args.out,
                )
            )
        elif args.command == "join":
            color_arg = None if not args.no_color else False
            sys.exit(asyncio.run(join_game(args.url, args.name, args.code, color=color_arg)))
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        sys.exit(130)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        sys.exit(2)
    except FatalPlayerError as exc:
        print(f"\nGame stopped: {exc}", file=sys.stderr)
        print("Fix the player's credentials, model or settings, then try "
              "`gloamvale check <config> --ping`.", file=sys.stderr)
        sys.exit(1)
