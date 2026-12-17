# Gloamvale

A one-night hidden-role deduction game. A deterministic moderator runs the game; the
players are LLM agents (OpenAI, xAI Grok, Anthropic, Nous Research), bots, people at the
console, or people joining over the network.

- **Rules:** [RULES.md](RULES.md), the source of truth for the engine.
- **Engine:** [src/gloamvale/moderator.py](src/gloamvale/moderator.py), with
  [resolution.py](src/gloamvale/resolution.py) for votes and win conditions.
- **Agents:** [src/gloamvale/players/llm_agent.py](src/gloamvale/players/llm_agent.py) and
  [src/gloamvale/llm/](src/gloamvale/llm/).

## Quick start

Install [uv](https://docs.astral.sh/uv/), then:

```powershell
uv sync
uv run pytest -q                              # the full suite, no network
uv run gloamvale bots 6 --seed 1              # random bots, no LLMs
uv run gloamvale play configs/mock.toml       # LLM agent pipeline with an offline mock model
```

To play with real models, put keys in the environment or in a `.env` file in this folder
(it is git-ignored):

```
OPENAI_API_KEY=...
XAI_API_KEY=...
ANTHROPIC_API_KEY=...      # or run `ant auth login` instead
NOUS_API_KEY=...
```

```powershell
uv run gloamvale check configs/example.toml --ping   # one tiny request per player
uv run gloamvale play configs/example.toml
```

[configs/anthropic.toml](configs/anthropic.toml) seats four Anthropic agents (Fable 5.2,
Opus 5.5, Sonnet 5.5 and Haiku 5.5, each at a different effort) and needs only
`ANTHROPIC_API_KEY`.

A credential, unknown-model or invalid-request error (HTTP 400/401/403/404) stops the game
at once and names the player. A refusal or a garbled reply gets a moderator fallback
instead, and the game goes on.

The console shows the game as a spectator would: public events, each player's private
night information, and each agent's private notes. Use `--no-spoilers` to see only
the public table. Each game writes `runs/<time>-seed<seed>/` with `transcript.md`,
`events.jsonl`, `result.json` and `agents/<name>.jsonl`. The agent files hold every raw
model reply, retry and token count.

## After the game: the debrief

When the votes are in and every card is revealed, each player gets the full picture (all
cards, what happened in the night, the votes) and gives their take in seat order, so later
players can answer earlier ones. Agents always speak; bots pass; a person may add a line
or press Enter to skip. The takes go into the transcript under "After the game".

- Turn it off with `--no-debrief`, or `debrief = false` under `[game]`.
  `max_debrief_chars` (default 800) caps each take.
- For a game saved without a debrief (an older game, or one played with `--no-debrief`),
  run it afterward. Each agent is rebuilt with exactly what its seat saw, plus its notes:

```powershell
uv run gloamvale debrief latest                                  # the newest game in runs/
uv run gloamvale debrief runs/<folder> --config configs/anthropic.toml
```

  `--config` defaults to the config saved with the run. Seats not in the config pass.

## Playing yourself

Add `--human NAME` to any `play` command. If a seat already has that name, you take it
over; otherwise you join as an extra seat. With the recommended deck, the deck grows to
fit the extra player.

```powershell
uv run gloamvale play configs/anthropic.toml --human Tim   # you plus the four Claude agents
uv run gloamvale play configs/mock.toml --human Pip        # offline practice, replaces the bot
```

A config can also seat you directly with `type = "human"`. Only one human can play at a
console.

When you play, the console shows only what your seat may see: public events, your card,
and your own night results. The spectator view, the agents' notes and the night role
calls are hidden until the reveal. You are woken only when your role acts.

At a prompt, choose an option by number (or type its name). When it's your turn to
speak, type a line, or press Enter to stay quiet. At any prompt, `?` shows a recap of
what you know, and `/log` shows everything said so far. The full spectator transcript
is still written to `runs/` for after the game.

`decision_timeout_seconds` in the config (600 in the examples) limits how long any player
may take per decision; when it runs out, the moderator picks for them. Override it with
`--decision-timeout SECONDS`, or `--decision-timeout 0` for no limit.

### Playing through Claude, away from the computer

If you are on another device and can't see a terminal (for example, Claude Code's
desktop app followed from your phone), Claude can run the game in the background and
relay your seat through chat with [scripts/chat_relay.py](scripts/chat_relay.py):

```powershell
python scripts/chat_relay.py start      # default: configs/anthropic.toml --human You --decision-timeout 0
python scripts/chat_relay.py show       # what your seat sees, up to the next prompt
python scripts/chat_relay.py answer "1" # your choice or your words; "" stays quiet or skips
```

`start` runs until the game ends, so start it in the background. Any `play` options can
follow `start`. State lives in `runs/.relay/`.

## Play in the browser

`gloamvale web` runs a small web site where people pick a name, open tables, and play
each other and AIs, with nothing to install but a browser.

```powershell
uv run gloamvale web                    # http://127.0.0.1:8000, this computer only
uv run gloamvale web --bind 0.0.0.0     # let others on your network join
```

- **Lobby:** anyone can open a table for 3 to 10 players, or join one from the list or
  through an invite link (`/#/room/CODE`). The host fills empty seats with AIs, picks
  each one's model, effort and personality, sets the discussion rounds, an optional
  per-turn timer for people, the after-game takes and the roles. Everyone else presses
  Ready; then the host starts. The host can kick people. Mid-game, an AI plays the
  kicked person's seat from what that seat has seen so far.
- **The game:** the same moderator as the command line. Each person gets their card
  face up, a private "only you" line for each night result, and a chat-style table where
  every player has their own color, names light up when mentioned, and messages that
  mention you are marked. A reloaded page picks the game up where it was.
- **The AI menu:** [configs/web.toml](configs/web.toml) lists the models hosts may seat,
  with their efforts. A model whose API key is missing shows but can't be picked. The
  offline Practice AI costs nothing and is good for trying the site out. AI seats run on
  this computer's keys, so anyone who can reach the site can spend them: keep it on your
  own network.
- **Logs:** each finished game is written to `runs/` like a command-line game.

## Multiplayer over the network

One computer hosts: it runs the moderator and the AI seats (so only the host needs API
keys). Each remote person joins from their own terminal. Everyone needs this project
installed (`uv sync`).

```powershell
# Host: two remote seats plus the four Claude agents, open to your local network
uv run gloamvale host configs/anthropic.toml --remote Sam --remote Alex --bind 0.0.0.0
```

The host prints a game code and the exact `join` command for each seat:

```powershell
uv run gloamvale join ws://192.168.1.20:8765 --name Sam --code 3fa9c1
```

- **Seats:** `--remote NAME` takes over a config seat with that name or adds a new one.
  A config can also declare `type = "remote"` seats. The host can play too, with
  `--human NAME`. The game starts once every remote seat is filled.
- **Privacy:** each client receives only public events and its own private ones. The
  same rule applies to the AI seats. The host console shows public events only, unless
  you pass `--spoilers`.
- **Dropped connections:** if a connection drops, the client keeps retrying. Running
  `join` again also works. On reconnect, the client gets the events it missed and any
  question still waiting for an answer.
- **Decision timeout:** `decision_timeout_seconds` (600 in the example configs), or
  `--decision-timeout`, bounds how long anyone can stall. When it runs out, the moderator
  picks for that player and their prompt is closed.
- **Network:** by default the host listens on `127.0.0.1`, this computer only. Use
  `--bind 0.0.0.0` for your network; Windows may ask to allow it through the firewall.
  Traffic is plain `ws://`, so play on a trusted network or VPN. Use a tunnel with TLS
  for the internet.

The wire protocol is a handful of JSON messages, documented at the top of
[src/gloamvale/net/server.py](src/gloamvale/net/server.py).

## Configuring players

Each `[[players]]` entry has its own provider, model, effort and personality. See
[configs/example.toml](configs/example.toml).

```toml
[[players]]
name = "Wren"
provider = "xai"          # openai | xai (alias grok) | anthropic | nous | mock
model = "grok-4.7"
effort = "high"
personality = "A playful traveling bard who loves a bold story..."
```

`effort` uses each provider's own words and is sent like this:

| Provider | Sent as | Values |
|---|---|---|
| openai | `reasoning_effort` (Chat Completions) | none, low, medium, high, xhigh (depends on model) |
| xai | `reasoning_effort` (Chat Completions, `https://api.x.ai/v1`) | low, medium, high, xhigh; grok-4.3: none, low, medium |
| anthropic | `output_config.effort` (Messages API) | low, medium, high, xhigh, max |
| nous | Hermes thinking system prompt (`https://inference-api.nousresearch.com/v1`) | none = off; low, medium, high = on |

Leave `effort` out, or set it to `"default"`, to send nothing. A player can also set
`max_output_tokens` (default 16,000 for OpenAI, xAI and Anthropic). Thinking counts
against it, so a model at high effort may need more: if it runs out before writing a
reply, the log says so and the moderator falls back for that turn. Optional
`[providers.<name>]` tables override `api_key_env`, `base_url`, `max_output_tokens`,
`timeout_seconds`, `max_retries` and `extra_body` for every player on that provider.
`type = "random"` seats a non-LLM bot.

On Anthropic models that support it (Opus 5.5, Sonnet 5.5, Fable 5.x), the client turns on
server-side refusal fallbacks (`fallbacks: "default"`). If a model declines, the request is
retried on a fallback model inside the same call. Set `refusal_fallbacks = false` on a player
to turn this off.

## How it fits together

```
Moderator (deterministic, seeded)
  ├─ observe(event)        public events to everyone, private events to one player
  ├─ choose(ChoiceRequest) every legal option is listed; the player returns an option id
  └─ speak(SpeechRequest)  free text, trimmed to max_speech_chars
        │
        ├─ LLMAgent     personality + LLM client; rebuilds one prompt per decision and
        │               asks for a single JSON object; retries once on a bad reply
        ├─ ConsolePlayer   a person at this terminal; renders only its own seat's events
        ├─ RemotePlayer    a seat held over WebSocket by `gloamvale join`, which
        │                  renders through its own ConsolePlayer
        ├─ WebSeat         a person's seat on the web site (src/gloamvale/web/); can be
        │                  handed to an LLMAgent mid-game
        └─ RandomBot / ScriptedPlayer   simulations and tests
```

- **Same inputs, same game.** The moderator draws randomness from two seeded streams: one
  for the deal and speaking order, one for fallbacks. With the same seed and the same
  answers, a game replays exactly.
- **No illegal moves.** The moderator lists every legal option, so no player can make an
  illegal move. A player that errors, times out or answers off the list gets a logged
  fallback: optional actions are skipped, required ones and votes are random. A broken
  model never crashes a game.
- **Private information stays private.** Each player receives only public events and its
  own private ones. Spectator-only facts (the deal, card moves, agent thoughts) go to
  listeners and logs.
- **Notes carry over.** Each reply includes a one-line private `note` (claim, plan or
  main suspect). The agent keeps its notes for later turns, so a bluff stays consistent.
  The prompt never asks for reasoning: asking for it triggered refusals on Anthropic
  models. Spectators get the API's own thinking summary instead, in `agents/<name>.jsonl`.

## Next steps

- **Night pacing:** a human can still guess a little from how long the night takes. A
  fixed pause per role call would close that leak.
