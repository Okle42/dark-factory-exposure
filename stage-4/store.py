"""Durable storage: a snapshot of the whole state plus an append-only journal.

Every state change is written to the journal with one `os.write` before its response is
sent, so a SIGKILL of the process (disk kept) loses nothing that was answered. The snapshot
is replaced atomically (write a temporary file, then rename) on reset, import and start-up;
each snapshot names the journal generation that follows it.
"""
from __future__ import annotations

import json
import os


class Store:
    """Snapshot `snapshot.json` = {"gen": g, "doc": ...}; journal `journal.<g>` = JSON lines."""

    def __init__(self, folder: str):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.gen = 0
        self.fd: int | None = None

    def _path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def load(self) -> tuple[dict | None, list[dict]]:
        """The last snapshot's document (None when there is none) and the journal entries
        written after it. A torn last line (a write the crash interrupted, never answered)
        is dropped."""
        try:
            with open(self._path("snapshot.json"), "rb") as handle:
                snap = json.loads(handle.read())
        except FileNotFoundError:
            return None, []
        self.gen = snap["gen"]
        entries = []
        try:
            with open(self._path(f"journal.{self.gen}"), "rb") as handle:
                for line in handle:
                    if not line.endswith(b"\n"):
                        break
                    entries.append(json.loads(line))
        except FileNotFoundError:
            pass
        return snap["doc"], entries

    def snapshot(self, doc: dict) -> None:
        """Make `doc` the stored state, with an empty journal after it."""
        new = self.gen + 1
        journal = self._path(f"journal.{new}")
        fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND, 0o644)
        tmp = self._path("snapshot.tmp")
        with open(tmp, "wb") as handle:
            handle.write(json.dumps({"gen": new, "doc": doc}, separators=(",", ":")).encode())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self._path("snapshot.json"))
        if self.fd is not None:
            os.close(self.fd)
        self.fd, self.gen = fd, new
        for name in os.listdir(self.folder):
            if name.startswith("journal.") and name != f"journal.{new}":
                try:
                    os.unlink(self._path(name))
                except FileNotFoundError:
                    pass

    def append(self, entry: dict) -> None:
        """Journal one change; returns once the kernel holds it."""
        data = json.dumps(entry, separators=(",", ":")).encode() + b"\n"
        view = memoryview(data)
        while view:
            written = os.write(self.fd, view)
            view = view[written:]
