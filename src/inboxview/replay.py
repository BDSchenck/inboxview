"""Claude's recorded answers, so that a run can be repeated without asking again."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from inboxview.claude import ModelBackend
from inboxview.model import BackendError

MAX_RECORDINGS = 32 * 1024 * 1024


class ReplayMiss(BackendError):
    """Nothing was recorded for exactly this question."""


def recording_key(model: str, system: str, schema: str, prompt: str) -> str:
    return hashlib.sha256(json.dumps([model, system, schema, prompt]).encode()).hexdigest()


class RecordingBackend(ModelBackend):
    """Another backend, writing down each answer it gives but none of what it was asked."""

    def __init__(self, inner: ModelBackend, path: Path) -> None:
        self.inner, self.path = inner, path
        self.name, self.model = inner.name, inner.model

    def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
        answer = self.inner.raw(system, schema, prompt)
        key = recording_key(self.model, system, schema, prompt)
        line = json.dumps({"key": key, "answer": answer}) + "\n"
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(descriptor, "ab") as file:
                file.write(line.encode())
        except OSError:
            raise BackendError("the answer could not be recorded") from None
        return answer


class ReplayBackend(ModelBackend):
    name = "replay"

    def __init__(self, path: Path, model: str) -> None:
        self.model = model
        with path.open("rb") as file:
            data = file.read(MAX_RECORDINGS + 1)
        if len(data) > MAX_RECORDINGS:
            raise ValueError("the recordings file is too large")
        self.answers: dict[str, dict[str, Any]] = {}
        for number, line in enumerate(data.splitlines(), start=1):
            try:
                row = json.loads(line)
                key, answer = row["key"], row["answer"]
                if not isinstance(key, str) or not isinstance(answer, dict):
                    raise ValueError
            except (ValueError, TypeError, KeyError, RecursionError):
                raise ValueError(f"recordings line {number} is not a recorded answer") from None
            self.answers[key] = answer

    def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
        answer = self.answers.get(recording_key(self.model, system, schema, prompt))
        if answer is None:
            raise ReplayMiss("no recorded answer for this model, prompt and mail")
        return answer
