"""Play a human seat through a chat assistant, for when the player can't see a terminal.

The game runs as a background process with its console output going to a file. The
assistant reads that file, shows the player what their seat sees, and types the player's
answers back in. State lives in runs/.relay/ (git-ignored).

    python scripts/chat_relay.py start [gloamvale play options]   # run in the background
    python scripts/chat_relay.py show                              # new output, up to the next prompt
    python scripts/chat_relay.py answer "TEXT"                     # send one line, then show

`start` defaults to: configs/anthropic.toml --human You --decision-timeout 0
(no decision limit, since chat replies can be slow). `answer ""` sends an empty line,
which means "stay quiet" when speaking and "skip" for the post-game take.
`show` waits up to RELAY_WAIT seconds (default 540) for the agents.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "runs" / ".relay"
GAME = STATE / "game.txt"
ANSWERS = STATE / "answers.txt"
OFFSET = STATE / "offset.txt"
PROMPT = re.compile(rb"(Choose 1-\d+ \(\? for recap\): |Say \(Enter to [^)]*\): )$")
DONE = (b"Logs written to", b"Game stopped:", b"Traceback", b"[relay] game exited")
DEFAULT_ARGS = ["configs/anthropic.toml", "--human", "You", "--decision-timeout", "0"]


def start(args: list[str]) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    ANSWERS.write_text("", encoding="utf-8")
    OFFSET.unlink(missing_ok=True)
    uv = shutil.which("uv") or "uv"
    cmd = [uv, "run", "gloamvale", "play", *(args or DEFAULT_ARGS), "--no-color"]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    with GAME.open("wb") as out:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT, env=env)
        assert proc.stdin is not None
        sent = 0
        while proc.poll() is None:
            data = ANSWERS.read_bytes()
            if len(data) > sent:
                chunk = data[sent:]
                end = chunk.rfind(b"\n") + 1  # only whole lines
                if end:
                    proc.stdin.write(chunk[:end])
                    proc.stdin.flush()
                    sent += end
            time.sleep(0.5)
    with GAME.open("ab") as out:
        out.write(f"\n[relay] game exited with code {proc.returncode}\n".encode())
    return proc.returncode


def show() -> None:
    offset = int(OFFSET.read_text()) if OFFSET.exists() else 0
    deadline = time.time() + float(os.environ.get("RELAY_WAIT", "540"))
    while True:
        data = GAME.read_bytes() if GAME.exists() else b""
        new = data[offset:]
        if new and (PROMPT.search(data[-300:]) or any(d in new for d in DONE)):
            break
        if time.time() > deadline:
            new += b"\n(still waiting for the other players; run `show` again)"
            break
        time.sleep(2)
    sys.stdout.buffer.write(new + b"\n")
    sys.stdout.flush()
    OFFSET.write_text(str(len(data)))


def answer(text: str) -> None:
    with ANSWERS.open("a", encoding="utf-8") as fh:
        fh.write(text.replace("\n", " ") + "\n")
    time.sleep(2)
    show()


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("start", "show", "answer"):
        sys.exit(__doc__)
    command = sys.argv[1]
    if command == "start":
        sys.exit(start(sys.argv[2:]))
    elif command == "show":
        show()
    else:
        answer(sys.argv[2] if len(sys.argv) > 2 else "")


if __name__ == "__main__":
    main()
