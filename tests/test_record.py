"""The recorder: what it writes passes its own check, and the check can fail."""

from __future__ import annotations

import importlib.util
import math
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "record_demo.py"
if not SCRIPT.is_file():  # an sdist has the tests but not the scripts
    pytest.skip("no recorder here", allow_module_level=True)


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("record_demo", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recorder = _load()


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    demo, still = recorder.record(tmp_path_factory.mktemp("docs"))
    return demo, still


@pytest.fixture
def copies(recorded: tuple[Path, Path], tmp_path: Path) -> tuple[Path, Path]:
    demo, still = (Path(shutil.copy(p, tmp_path)) for p in recorded)
    return demo, still


def test_a_recording_passes_its_own_check(recorded: tuple[Path, Path]) -> None:
    problems = recorder.check(*recorded)
    assert problems == []
    assert recorded[0].stat().st_size <= 1_500_000


def test_the_committed_files_pass_too() -> None:
    files = [recorder.OUTPUT_DIR / name for name in ("demo.svg", "screenshot.svg")]
    if not files[0].is_file():
        pytest.skip("docs are not here")
    assert recorder.check(*files) == []


def test_the_loop_opens_with_two_still_seconds_and_lasts_about_twenty_four() -> None:
    times = recorder.frame_times()
    assert times[0] == 0.0 and len(times) == len(set(times))
    assert recorder.START_HOLD + times[1] == 2.0
    assert math.isclose(recorder.START_HOLD + recorder.LOOP_SECONDS, 24, abs_tol=1)
    assert recorder.SNAPSHOT_TIME in times


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("looks&#160;suspicious", "looks&#160;fine", "never shows 'looks suspicious'"),
        ('fill="#303030"', 'fill="#000000"', "never shows '[selected ● f  Elena Sorensen'"),
        ("asks&#160;for&#160;a&#160;decision", "asks", "never shows 'because Elena Sorensen asks"),
        ("scripted&#160;demo", "scripted&#160;show", "lacks 'scripted demo'"),
        ('width="1920"', 'width="1280"', "is not sized"),
        ("</svg>", '<image href="https://elsewhere.example/x"/></svg>', "external or active"),
        ("</svg>", "<script>1</script></svg>", "external or active"),
        ("</svg>", "", "does not parse"),
        ("catch&#160;me", "C:\\Users\\me", "path from the recording machine"),
        ("url(#f00-", "url(#gone-", "missing ids"),
    ],
)
def test_the_check_can_fail(copies: tuple[Path, Path], old: str, new: str, problem: str) -> None:
    demo, still = copies
    text = demo.read_text(encoding="utf-8")
    assert old in text
    demo.write_text(text.replace(old, new), encoding="utf-8")
    assert any(problem in found for found in recorder.check(demo, still))


@pytest.mark.parametrize(
    ("budget", "name"),
    [("MAX_DEMO_BYTES", "demo.svg"), ("MAX_SCREENSHOT_BYTES", "screenshot.svg")],
)
def test_a_recording_over_either_limit_replaces_neither_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: str, name: str
) -> None:
    monkeypatch.setattr(recorder, budget, 1000)
    monkeypatch.setattr(recorder, "frame_times", lambda: [0.0, recorder.SNAPSHOT_TIME])
    with pytest.raises(SystemExit, match=f"{name} would be over 1000 bytes"):
        recorder.record(tmp_path / "docs")
    assert not (tmp_path / "docs").exists()
    for each in ("demo.svg", "screenshot.svg"):
        (tmp_path / each).write_text("the last recording")
    with pytest.raises(SystemExit):
        recorder.record(tmp_path)
    for each in ("demo.svg", "screenshot.svg"):
        assert (tmp_path / each).read_text() == "the last recording"


def test_the_background_is_pitch_black(recorded: tuple[Path, Path]) -> None:
    for path in recorded:
        found = re.search(recorder.BACKING, path.read_text(encoding="utf-8"))
        assert found is not None and 'fill="#000000"' in found.group(0)


def test_the_story_opens_elenas_message_then_closes_it_before_the_prompt(
    recorded: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = recorder._frames(recorded[0])
    highlighted, opened = recorder.ELENA_HIGHLIGHTED, recorder.ELENA_OPENED
    first = [
        next(i for i, f in enumerate(frames) if highlighted in f),
        next(i for i, f in enumerate(frames) if opened in f),
        next(i for i, f in enumerate(frames) if "catch me up on Elena" in f),
    ]
    assert first == sorted(first) and highlighted not in frames[first[1]]
    closed = [i for i in range(first[1], first[2]) if highlighted in frames[i]]
    assert closed and not any(opened in frames[i] for i in closed)
    # And the check sees a message that is never closed.
    kept = frames[: first[1]] + [f"{f} {opened}" for f in frames[first[1] :]]
    monkeypatch.setattr(recorder, "_frames", lambda path: kept)
    problems = recorder.check(*recorded)
    assert problems == [f"demo.svg never shows {highlighted!r}"]
