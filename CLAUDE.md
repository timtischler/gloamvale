# Gloamvale

An original game in the one-night hidden-role genre. Keep its name, rules text, roles'
flavor and personalities its own; [RULES.md](RULES.md) is the source of truth the engine
implements. How to run and configure everything is in [README.md](README.md) and
`uv run gloamvale --help`.

## Working on the code

- `uv run pytest -q` runs the whole suite offline (mock models, real localhost WebSockets).
  It must stay green before any commit.
- **Determinism:** the moderator draws only from its two seeded streams (deal/order and
  fallbacks). New randomness goes through them, so a seed plus the same answers replays a game.
- **Seat view:** every player, human or agent, receives only public events and events
  addressed to its own name. Spectator-only facts use the MODERATOR audience and reach
  only listeners and logs. Any new display or event kind keeps to this.
- **Agent prompts ask for a one-line `note`, never for reasoning or thoughts.** Asking a
  model to write out its reasoning triggered `reasoning_extraction` refusals on Anthropic
  models (9 refusals in one game). The API's thinking summary is logged instead.
- Thinking counts against `max_output_tokens`. Haiku 5.5 at `xhigh` used all 16,000 and
  returned an empty reply, so its seat in `configs/anthropic.toml` sets 32,000.
- Tests that count exact remote decisions or cancels pass `debrief=False`, since the
  post-game debrief adds one speech request per seat.
- **Web site** (`gloamvale web`, [src/gloamvale/web/](src/gloamvale/web/)): `lobby.py` holds
  the rules and state with no networking, `server.py` the WebSocket and games, `static/`
  a plain-JavaScript page with no build step. All text from people or models goes into
  the page as text, never HTML. To try it in a browser without spending API credits,
  run it with `--models` pointing at a copy of `configs/web.toml` whose `default_model`
  and `takeover_model` are `practice`, and seat only Practice AIs.
- `.env` (API keys) and `runs/` (game logs) are git-ignored. Read neither key values nor
  credential stores; `gloamvale check CONFIG --ping` is the way to test credentials.

## Playing a game with the user

- The user often follows the session from another device and then sees no terminal tab.
  Ask, or assume remote when they say so. Run the game with
  [scripts/chat_relay.py](scripts/chat_relay.py): `start` in the background, then `show`
  and `answer` in turns. Its docstring has the defaults (no decision timeout).
- Relay the seat view faithfully: the user's card and night results, every speech quoted
  in full, the options with their numbers. Turn the user's words into the option number
  and send their speech as written; ask only when a choice is ambiguous.
- When the game ends, give the result, the card table and each agent's debrief take.
  Check `runs/<game>/agents/*.jsonl` for failed calls (empty replies, refusals) and
  report any.
- At the console instead: `uv run gloamvale play configs/anthropic.toml --human You` in a
  terminal tab the user can see.
