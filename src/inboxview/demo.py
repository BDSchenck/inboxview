"""The packaged synthetic mailbox, run through the ordinary path at a fixed time."""

from __future__ import annotations

from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from inboxview.app import build_snapshot
from inboxview.model import Snapshot
from inboxview.rules import RulesBackend

DEMO_NOW = datetime(2026, 1, 15, 16, tzinfo=timezone.utc)
DEMO_OWN = frozenset({"riley@paperlane.example", "riley.marsh@paperlane.example"})
DEV = files("inboxview") / "data" / "dev"


def materialize_dev(destination: Path) -> None:
    """Copy the synthetic mail, and nothing else, into a new folder."""
    destination.mkdir(parents=True)
    for item in (DEV / "mail").iterdir():
        if item.name.endswith(".eml"):
            (destination / item.name).write_bytes(item.read_bytes())


def demo_snapshot() -> Snapshot:
    """The synthetic mailbox judged in fresh state, the same every time."""
    with TemporaryDirectory(prefix="inboxview-", ignore_cleanup_errors=True) as temporary:
        home = Path(temporary).resolve()
        materialize_dev(home / "mail")
        return build_snapshot(
            home / "mail",
            state_home=home / "state",
            own=DEMO_OWN,
            backend=RulesBackend(),
            now=DEMO_NOW,
            demo=True,
        )
