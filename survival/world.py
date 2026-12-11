"""Client for an already-running Minecraft Java survival server."""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Lock, Thread
from time import monotonic


GAME = Path(__file__).resolve().parents[1] / "binding" / "game"


class SurvivalWorld:
    """Speak line-delimited JSON with the Mineflayer survival client."""

    def __init__(self, host: str, port: int, username: str):
        self._messages = Queue()
        self._diagnostics = deque(maxlen=12)
        self._lock = Lock()
        self._process = subprocess.Popen(
            ["node", str(GAME / "survival.js"), host, str(port), username],
            cwd=GAME, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        Thread(target=self._read_stdout, daemon=True).start()
        Thread(target=self._read_stderr, daemon=True).start()
        try:
            ready = self._receive(30)
            if ready.get("event") != "ready":
                raise RuntimeError(ready.get("error", "Minecraft bot did not spawn"))
        except BaseException:
            self.close()
            raise

    def _read_stdout(self):
        for line in self._process.stdout:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                self._messages.put(value)
        self._messages.put(None)

    def _read_stderr(self):
        for line in self._process.stderr:
            self._diagnostics.append(line.strip())

    def _receive(self, timeout):
        deadline = monotonic() + timeout
        try:
            value = self._messages.get(timeout=max(0, deadline - monotonic()))
        except Empty as exc:
            raise TimeoutError("No response from Mineflayer. " +
                               " ".join(self._diagnostics)) from exc
        if value is None:
            raise RuntimeError("Mineflayer disconnected. " + " ".join(self._diagnostics))
        return value

    def _request(self, **request):
        with self._lock:
            if self._process.poll() is not None or self._process.stdin.closed:
                raise RuntimeError("Mineflayer process is closed")
            self._process.stdin.write(json.dumps(request, ensure_ascii=True) + "\n")
            self._process.stdin.flush()
            try:
                response = self._receive(45)
            except TimeoutError:
                # A late reply cannot be matched to a later action.
                self._stop()
                raise
            if response.get("error") and "status" not in response:
                raise RuntimeError(response["error"])
            return response

    def observe(self) -> dict:
        return self._request(op="observe")

    def execute(self, skill: str, goal) -> dict:
        return self._request(op="execute", skill=skill, goal=goal)

    def atomic(self, command):
        return self._request(op="atomic", command=command)

    def read_chat_hint(self):
        return self._request(op="chat_hint").get("instruction")

    def _stop(self):
        if not self._process.stdin.closed:
            self._process.stdin.close()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

    def close(self):
        with self._lock:
            self._stop()
        self._process.stdout.close()
        self._process.stderr.close()
