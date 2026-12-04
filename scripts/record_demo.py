"""Record ``inboxview --demo --with-manager`` as an animated 1080p SVG, using only Rich.

Adapted from agentview's scripts/record_demo.py (MIT, Copyright (c) 2026 Bryson Schenck).

The demo is stepped with a fixed clock, so frames are reproducible. Each is the real readout beside
the scripted session, drawn by Rich and exported as SVG. The frames are stacked in one file and shown
one after another with a CSS animation, which GitHub renders in an ``<img>`` tag.

    python scripts/record_demo.py            # writes docs/demo.svg and docs/screenshot.svg
    python scripts/record_demo.py --check    # validate the committed files and a fresh recording
"""

from __future__ import annotations

import argparse
import html
import io
import math
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

from rich.console import Console
from rich.terminal_theme import SVG_EXPORT_THEME, TerminalTheme

from inboxview.demo import (
    LOOP_SECONDS,
    SNAPSHOT_TIME,
    START_HOLD,
    STEPS,
    TYPING,
    DemoWorld,
    draw_with_manager,
)
from inboxview.render import SELECTED
from inboxview.watch import Shown, View

# Rich draws a cell 12.2 px wide and a row 24.4 px tall, plus window chrome, so 156 x 42 cells is
# 1922 x 1075 px: the SVG is then pinned to exactly 1920 x 1080.
WIDTH, HEIGHT = 156, 42
SIZE = (1920, 1080)
CELL = 12.2
# Each frame stays up this long under the next one, so a late browser never shows an empty window.
OVERLAP = 1.0
TYPING_STEP = 0.125
MAX_DEMO_BYTES = 1_500_000
MAX_SCREENSHOT_BYTES = 200_000
TITLE = "inboxview --demo --with-manager"
# Rich's window background rectangle, copied behind all frames.
BACKING = r'<rect fill="#[0-9a-fA-F]{6}" stroke="rgba\(255,255,255,0\.35\)"[^>]*/>'
# Everything Rich's export and combine() write; anything else is not expected in the file.
TAGS = {"svg", "title", "style", "defs", "clipPath", "rect", "g", "circle", "text", "use"}
# What must appear on screen, in this order. A pair is a frame that shows the first and not the
# second: here, Elena Sorensen's row still highlighted once her message is closed.
ELENA_HIGHLIGHTED = "[selected ● f  Elena Sorensen"
ELENA_OPENED = "because Elena Sorensen asks for a decision"
STORY: tuple[str | tuple[str, str], ...] = (
    "scripted demo",
    ELENA_HIGHLIGHTED,
    ELENA_OPENED,
    "“Which would you like us to do?”",
    (ELENA_HIGHLIGHTED, ELENA_OPENED),
    "catch me up on Elena's message",
    "inboxview list",
    "inboxview explain f",
    "needs a decision from you",
    "tell Elena we want the stickers",
    "Do you want to proceed?",
    "inboxview draft f --for",
    "To: elena@cobaltpress.example",
    "It was not sent",
    "what about Greta's message",
    "inboxview done f",
    "you marked it done",
    "inboxview explain p",
    "looks suspicious",
)
STILL = ("scripted demo", "NEEDS YOU", "CLEARED", "ACTIVITY", "TODAY", "looks suspicious")
FONTS = "ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "docs"
# Rich's SVG colours on a pitch-black terminal.
_PALETTE = [
    SVG_EXPORT_THEME.foreground_color,
    *(SVG_EXPORT_THEME.ansi_colors[i] for i in range(16)),
]
_RGB = [(c.red, c.green, c.blue) for c in _PALETTE]
THEME = TerminalTheme((0, 0, 0), _RGB[0], _RGB[1:9], _RGB[9:])


def render_frames(times: list[float]) -> list[str]:
    """One standalone SVG per moment of the script."""
    frames: list[str] = []
    with DemoWorld() as world:
        for index, seconds in enumerate(times):
            world.advance_to(seconds)
            console = Console(
                record=True,
                width=WIDTH,
                height=HEIGHT,
                file=io.StringIO(),
                force_terminal=True,
                color_system="truecolor",
                legacy_windows=False,
                markup=False,
                highlight=False,
                emoji=False,
            )
            shown = Shown(world.snapshot(), world.session())
            console.print(draw_with_manager(shown, View(), WIDTH, HEIGHT))
            svg = console.export_svg(title=TITLE, unique_id=f"f{index:02d}", theme=THEME)
            frames.append(_local_fonts(svg))
    return frames


def _local_fonts(svg: str) -> str:
    """Drop Rich's web-font download; a local monospace stack keeps the SVG self-contained."""
    svg = re.sub(r"<!--.*?-->", "", svg, flags=re.DOTALL)
    svg = re.sub(r"@font-face\s*\{[^}]*\}", "", svg)
    svg = svg.replace("Fira Code", FONTS)
    # Rich defines no clip path for the last row but refers to one.
    ids = set(re.findall(r'id="([^"]+)"', svg))
    svg = re.sub(
        r' clip-path="url\(#([^)]+)\)"', lambda m: m.group(0) if m.group(1) in ids else "", svg
    )
    # Local monospace fonts are narrower than Rich's 12.2 px cell. Stretch the glyphs to the cell
    # rather than spacing them out, so box-drawing lines are solid instead of dashed.
    return svg.replace(" textLength=", ' lengthAdjust="spacingAndGlyphs" textLength=')


def frame_times() -> list[float]:
    """When each frame is drawn: at every step, while a prompt is typed, and each second between
    while something on the screen is moving."""
    times = {0.0} | {step.at for step in STEPS}
    for start, _, seconds in TYPING:
        times |= {start + i * TYPING_STEP for i in range(math.ceil(seconds / TYPING_STEP) + 1)}
    for second in range(1, int(LOOP_SECONDS)):
        if all(abs(second - other) > 0.25 for other in times):
            times.add(float(second))
    return sorted(times)


def share(frames: list[str]) -> tuple[list[str], str, str]:
    """The frames with every distinct row of text and every style stored once: their bodies, the
    CSS, and the definitions the bodies refer to. Frames differ in a few rows out of 42, so this is
    most of the file."""
    css: dict[str, str] = {}  # rule -> class
    rows: dict[str, str] = {}  # row -> id
    bodies: list[str] = []
    definitions = ""

    def row(match: re.Match[str]) -> str:
        name = rows.setdefault(match.group(0), f"r{len(rows)}")
        return f'<use href="#{name}"/>'

    for index, frame in enumerate(frames):
        own = f"f{index:02d}"
        style = re.search(r"<style>(.*?)</style>", frame, re.DOTALL)
        defs = re.search(r"<defs>.*?</defs>", frame, re.DOTALL)
        if style is None or defs is None:
            raise ValueError("frame has no styles or no clip paths")
        body = frame[frame.index(">", frame.index("<svg")) + 1 : frame.rindex("</svg>")]
        body = body.replace(style.group(0), "").replace(defs.group(0), "")
        if index == 0:  # every frame has the same clip paths
            definitions = defs.group(0).removesuffix("</defs>")
        for name, rule in re.findall(rf"\.({own}-\w+) \{{([^}}]*)\}}", style.group(1)):
            shared = css.setdefault(" ".join(rule.split()), f"s{len(css)}")
            body = body.replace(f'class="{name}"', f'class="{shared}"')
        body = body.replace(f"url(#{own}-", "url(#f00-")
        body = re.sub(r">\s+<", "><", body)
        same_row = r'<text [^>]*? x="[^>]*?\by="([\d.]+)"[^>]*>[^<]*</text>'
        more = r'(?:<text [^>]*? x="[^>]*?\by="\1"[^>]*>[^<]*</text>)*'
        bodies.append(re.sub(same_row + more, row, body))
    stored = "".join(f'<g id="{name}">{text}</g>' for text, name in rows.items())
    styles = "".join(f".{name}{{{rule}}}" for rule, name in css.items())
    return bodies, styles, re.sub(r">\s+<", "><", definitions) + stored + "</defs>"


def combine(frames: list[str], durations: list[float], still_index: int) -> str:
    """Stack frames into one SVG that shows frame ``i`` for ``durations[i]`` in a loop.

    Each frame stays visible ``OVERLAP`` seconds into the next one, except that none stays past the
    end of the loop: the opening frame must be the one on screen as it restarts.
    """
    opening = re.search(r"<svg[^>]*>", frames[0])
    backing = re.search(BACKING, frames[0])
    if opening is None or backing is None:
        raise ValueError("frame is not an SVG document with a window background")
    total = sum(durations)
    starts = [sum(durations[:i]) for i in range(len(durations))]
    shown = [min(d + OVERLAP, total - s) for d, s in zip(durations, starts, strict=True)]
    css = [f".frame{{visibility:hidden;animation:{total:g}s step-end infinite}}"]
    for seconds in sorted(set(shown)):  # one keyframe set per distinct visible span
        name = _keyframes(seconds)
        # Rounded down, so the last frame is never still up when the loop restarts.
        visible = math.floor(1e6 * seconds / total) / 1e4
        css.append(
            f".{name}{{animation-name:{name}}}@keyframes {name}{{0%{{visibility:visible}}"
            f"{visible:.4f}%{{visibility:hidden}}100%{{visibility:hidden}}}}"
        )
    bodies, styles, definitions = share(frames)
    css.append(styles)
    groups = []
    for index, (inner, begin, seconds) in enumerate(zip(bodies, starts, shown, strict=True)):
        css.append(f"#frame-{index:02d}{{animation-delay:-{total - begin:g}s}}")
        groups.append(f'<g id="frame-{index:02d}" class="frame {_keyframes(seconds)}">{inner}</g>')
    # The opening frame stays up under all the others, so the moment the loop restarts (or any
    # moment a browser is late) can only ever show a frame.
    css.append("#frame-00{animation:none;visibility:visible}")
    css.append(
        "@media (prefers-reduced-motion: reduce){.frame{animation:none}"
        f"#frame-{still_index:02d}{{visibility:visible}}}}"
    )
    return (
        opening.group(0)
        + f"<title>{TITLE}</title><style>{''.join(css)}</style>"
        + backing.group(0)
        + definitions
        + "".join(groups)
        + "</svg>\n"
    )


def _sized(svg: str) -> str:
    """Pin the SVG's displayed size to 1080p; the drawing scales to it without distortion."""
    width, height = SIZE
    sized = f'<svg width="{width}" height="{height}" preserveAspectRatio="xMidYMid meet" '
    return svg.replace("<svg ", sized, 1)


def _keyframes(duration: float) -> str:
    return f"show{round(duration * 1000)}"


def record(output_dir: Path) -> tuple[Path, Path]:
    times = frame_times()
    durations = [b - a for a, b in zip(times, [*times[1:], LOOP_SECONDS], strict=True)]
    durations[0] += START_HOLD  # the opening frame holds before anything happens
    still = times.index(SNAPSHOT_TIME)
    frames = render_frames(times)
    animated = _sized(combine(frames, durations, still))
    screenshot = _sized(frames[still])
    for name, text, budget in (
        ("demo.svg", animated, MAX_DEMO_BYTES),
        ("screenshot.svg", screenshot, MAX_SCREENSHOT_BYTES),
    ):
        if len(text.encode("utf-8")) > budget:
            raise SystemExit(f"{name} would be over {budget} bytes; nothing was written")
    output_dir.mkdir(parents=True, exist_ok=True)
    demo_path, still_path = output_dir / "demo.svg", output_dir / "screenshot.svg"
    demo_path.write_text(animated, encoding="utf-8", newline="\n")
    still_path.write_text(screenshot, encoding="utf-8", newline="\n")
    return demo_path, still_path


def check(demo: Path, still: Path) -> list[str]:
    """Problems with the generated files (empty when they are fine)."""
    problems: list[str] = []
    for path, budget in ((demo, MAX_DEMO_BYTES), (still, MAX_SCREENSHOT_BYTES)):
        problems += _check_file(path, budget)
    if problems:
        return problems
    text = demo.read_text(encoding="utf-8")
    if not re.search(r"</style>" + BACKING, text):
        problems.append(f"{demo.name} has no background behind its frames")
    frames, last = _frames(demo), 0
    if len(frames) != len(frame_times()):
        problems.append(f"{demo.name} has {len(frames)} frames, not {len(frame_times())}")
    for item in STORY:
        # A pair is looked for from the last phrase on, or it would be found earlier.
        phrase, absent = item if isinstance(item, tuple) else (item, None)
        start = last if absent is not None else 0
        found = (i for i in range(start, len(frames)) if absent is None or absent not in frames[i])
        first = next((i for i in found if phrase in frames[i]), None)
        if first is None:
            problems.append(f"{demo.name} never shows {phrase!r}")
        elif first < last:
            problems.append(f"{demo.name} shows {phrase!r} too early")
        else:
            last = first
    # In every frame, so that no pause looks like the real thing.
    lacking = sum("scripted demo" not in shown for shown in frames)
    if lacking:
        problems.append(f"{demo.name} lacks 'scripted demo' in {lacking} frames")
    seen = html.unescape(still.read_text(encoding="utf-8")).replace(" ", " ")
    problems += [f"{still.name} does not show {word!r}" for word in STILL if word not in seen]
    return problems


def _check_file(path: Path, budget: int) -> list[str]:
    problems: list[str] = []
    data = path.read_bytes()
    if len(data) > budget:
        problems.append(f"{path.name} is {len(data)} bytes (budget {budget})")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        return [*problems, f"{path.name} does not parse: {error}"]
    ids = [el.get("id") for el in root.iter() if el.get("id")]
    if len(ids) != len(set(ids)):
        problems.append(f"{path.name} has duplicate ids")
    text = data.decode("utf-8")
    if f'width="{SIZE[0]}" height="{SIZE[1]}"' not in text[:400]:
        problems.append(f"{path.name} is not sized {SIZE[0]}x{SIZE[1]}")
    # The mail's own words and addresses may be shown, but nothing may be fetched.
    tags = {el.tag.rpartition("}")[2] for el in root.iter()}
    links = [v for el in root.iter() for k, v in el.attrib.items() if k.endswith("href")]
    links += re.findall(r"url\(\s*['\"]?([^)'\"]*)", text)
    if "@import" in text or tags - TAGS or any(not link.startswith("#") for link in links):
        problems.append(f"{path.name} references external or active content")
    dangling = {link[1:] for link in links if link.startswith("#")} - set(ids)
    if dangling:
        problems.append(f"{path.name} refers to {len(dangling)} missing ids")
    shown = html.unescape(text)
    if re.search(r"inboxview-\w{8}|AppData|/tmp/|/var/folders/|[A-Za-z]:\\", shown):
        problems.append(f"{path.name} shows a path from the recording machine")
    return problems


def _frames(path: Path) -> list[str]:
    """Each animation frame's text, in order, row by row, with the rows it refers to; and after it,
    ``[selected ...]`` with the text drawn on the readout's highlight, if any."""
    root = ET.fromstring(path.read_bytes())
    named = {el.get("id"): el for el in root.iter() if el.get("id")}
    highlight = SELECTED.split()[-1]

    def texts(element: ET.Element) -> Iterator[tuple[float, float, float, str]]:
        if element.tag.endswith("}use"):
            yield from texts(named[(element.get("href") or "")[1:]])
        elif element.tag.endswith("}text"):
            words = "".join(element.itertext()).replace(" ", " ")
            x, cells = float(element.get("x") or 0), float(element.get("textLength") or 0)
            yield float(element.get("y") or 0), x, x + cells, words
        else:
            for child in element:
                yield from texts(child)

    def shown(frame: ET.Element) -> str:
        rows: dict[float, list[tuple[float, float, str]]] = {}
        marked: dict[float, list[tuple[float, float, str]]] = {}
        boxes = [
            [float(el.get(k) or 0) for k in ("x", "y", "width", "height")]
            for el in frame.iter()
            if el.tag.endswith("}rect") and el.get("fill") == highlight
        ]
        for y, x, end, words in texts(frame):
            rows.setdefault(y, []).append((x, end, words))
            if any(bx <= x < bx + bw and by < y <= by + bh for bx, by, bw, bh in boxes):
                marked.setdefault(y, []).append((x, end, words))
        text = " ".join(_row(row) for _, row in sorted(rows.items()))
        lit = " ".join(_row(row) for _, row in sorted(marked.items()))
        return f"{text} [selected {lit}]" if marked else text

    return [shown(el) for name, el in named.items() if (name or "").startswith("frame-")]


def _row(texts: list[tuple[float, float, str]]) -> str:
    """Pieces of one row as the screen shows them: Rich writes no text for a run of spaces."""
    line, end = "", None
    for x, stop, words in sorted(texts):
        line += " " * (round((x - end) / CELL) if end is not None else 0) + words
        end = stop
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument(
        "--check", action="store_true", help="validate the committed files and a fresh recording"
    )
    args = parser.parse_args(argv)
    if args.check:
        # A fresh recording proves the recorder still works. The two are not compared byte for
        # byte: Rich versions differ.
        committed = [args.output_dir / name for name in ("demo.svg", "screenshot.svg")]
        missing = [f"{p.name} is missing from {p.parent}" for p in committed if not p.is_file()]
        problems = missing or [f"committed {problem}" for problem in check(*committed)]
        with tempfile.TemporaryDirectory() as directory:
            problems += [f"recorded {problem}" for problem in check(*record(Path(directory)))]
        for problem in problems:
            print(f"FAIL {problem}")
        print("ok" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0
    for path in record(args.output_dir):
        print(f"wrote {path} ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
