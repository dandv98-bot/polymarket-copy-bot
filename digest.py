"""
Event queue for the 4-hour digest.
Thread- and process-safe via fcntl.flock.
"""

import json
import os
import fcntl
import datetime

QUEUE_FILE = os.path.join(os.path.dirname(__file__), "digest_queue.json")


def _locked(path, mode, fn):
    """Run *fn(fh)* while holding an exclusive lock on *path*."""
    with open(path, mode) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            return fn(fh)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def queue_event(text: str) -> None:
    """Append a timestamped event to the digest queue."""
    if not os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE, "w") as f:
            json.dump([], f)

    def _append(fh):
        try:
            events = json.load(fh)
        except (json.JSONDecodeError, ValueError):
            events = []
        events.append({
            "ts": datetime.datetime.now().strftime("%H:%M"),
            "text": text,
        })
        fh.seek(0)
        fh.truncate()
        json.dump(events, fh)

    _locked(QUEUE_FILE, "r+", _append)


def drain_events() -> list[str]:
    """Read all queued events, clear the file, and return formatted lines."""
    if not os.path.exists(QUEUE_FILE):
        return []

    def _drain(fh):
        try:
            events = json.load(fh)
        except (json.JSONDecodeError, ValueError):
            events = []
        fh.seek(0)
        fh.truncate()
        json.dump([], fh)
        return [f"[{e['ts']}] {e['text']}" for e in events]

    return _locked(QUEUE_FILE, "r+", _drain)
