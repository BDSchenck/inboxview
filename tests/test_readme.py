"""The documents: what they link to, and what they must keep saying."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from inboxview.evaluate import evaluate_dev
from inboxview.mail import MAX_FILES, MAX_TOTAL_BYTES

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ("README.md", "docs/USAGE.md", "docs/EVALUATION.md", "SECURITY.md")


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def flat(name: str) -> str:
    return " ".join(read(name).split())


def section(name: str, heading: str) -> str:
    after = read(name).partition(f"\n## {heading}\n")[2]
    assert after, heading
    return " ".join(re.split(r"^## ", after, flags=re.M)[0].split())


def anchors(text: str) -> set[str]:
    """The fragment GitHub gives each heading."""
    outside = re.sub(r"```.*?```", "", text, flags=re.S)
    headings = re.findall(r"^#+ (.+)$", outside, re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


def targets(text: str) -> list[str]:
    """Every link and image, in Markdown, as a reference and as HTML."""
    outside = re.sub(r"```.*?```", "", text, flags=re.S)
    found = re.findall(r"\]\(\s*<?([^)\s>]+)", outside)
    found += re.findall(r"^\[[^\]]+\]:\s*<?(\S+?)>?\s*$", outside, re.M)
    return found + re.findall(r"""(?:src|href)=["']([^"']+)["']""", outside)


def broken(name: str) -> list[str]:
    file = ROOT / name
    bad = []
    for target in targets(read(name)):
        if re.match(r"[a-z]+:", target):
            continue
        path, _, fragment = target.partition("#")
        there = (file.parent / path).resolve() if path else file
        inside = there.is_relative_to(ROOT) and there.is_file()
        if not inside or (fragment and fragment not in anchors(there.read_text(encoding="utf-8"))):
            bad.append(target)
    return bad


@pytest.mark.parametrize("name", DOCUMENTS)
def test_every_relative_link_and_image_works_from_its_own_file(name: str) -> None:
    assert broken(name) == []


def test_the_documents_lead_to_each_other() -> None:
    readme = targets(read("README.md"))
    for target in (
        "docs/demo.svg",
        "docs/screenshot.svg",
        "docs/USAGE.md",
        "docs/EVALUATION.md",
        "SECURITY.md",
    ):
        assert target in readme, target
    assert "../README.md" in targets(read("docs/USAGE.md"))


def test_the_readme_is_in_this_order() -> None:
    text = read("README.md")
    places = [
        "# inboxview\n",
        "actions/workflows/ci.yml/badge.svg",
        "Python 3.10+",
        "mypy strict",
        "License: MIT",
        "\n**",
        "Runs on Windows and Linux. Alpha; macOS is untested.",
        '<img src="docs/demo.svg" width="100%" alt="',
        "<sub>",
        "\n## Install\n",
        "\n## Use it on your own mail\n",
        "\n## Commands\n",
        "\n## What it shows\n",
        "\n## inboxmanager\n",
        "\n## How it works\n",
        "\n## Privacy\n",
        "\n## How accurate is it?\n",
        "\n## Limits\n",
    ]
    found = [text.find(each) for each in places]
    assert -1 not in found and found == sorted(found), found


def test_the_caption_says_what_is_simulated() -> None:
    caption = re.search(r"<sub>(.*?)</sub>", flat("README.md"))
    assert caption is not None
    for part in ("simulated and scripted", "mail is synthetic", "inboxview output is real"):
        assert part in caption[1], part
    alt = re.search(r'<img src="docs/demo.svg"[^>]*alt="([^"]+)"', read("README.md"))
    assert alt is not None and len(alt[1].split()) >= 15
    assert not re.search(r"\bconversations? [a-z]{1,2}\b", alt[1])  # people, as in the demo
    parts = ("her message opens", "Elena's message", "Greta's message about bank details")
    for part in (*parts, "suspicious"):
        assert part in alt[1], part


def test_the_results_for_the_rules_are_what_eval_prints() -> None:
    report = evaluate_dev()
    results, readme = flat("docs/EVALUATION.md"), section("README.md", "How accurate is it?")
    rules = re.search(r"^class accuracy\s+[\d.]+ \((\d+/\d+)\)", report, re.M)
    always = re.search(r"^always “reply”\s+[\d.]+ \((\d+/\d+)\)", report, re.M)
    suspicious = re.search(r"suspicious  (\d+) labelled  missed (\d+)", report)
    rows = re.findall(
        r"^  (reply|decide|fyi|noise) +(\d+) +(\d+) +(\d+) +(\d+) +(\d+)$", report, re.M
    )
    assert rules and always and suspicious
    assert [row[0] for row in rows] == ["reply", "decide", "fyi", "noise"]
    counts = {name: [int(n) for n in cells] for name, *cells in rows}
    assert all(cells[4] == 0 for cells in counts.values())
    for name, cells in counts.items():
        assert re.search(rf"\| `{name}` \| [^|]+ \| [^|]+ \| {sum(cells)} \|", results), name
    waiting = [a + b for a, b in zip(counts["reply"], counts["decide"], strict=True)]
    clear = [a + b for a, b in zip(counts["fyi"], counts["noise"], strict=True)]
    found, missed = sum(waiting[:2]), sum(waiting[2:])
    extra, cleared = sum(clear[:2]), sum(clear[2:])
    for part in (
        f"showed **{found} of the {found + missed}** that needed a person, and missed {missed}",
        f"cleared **{cleared} of the {extra + cleared}** that didn't, and showed {extra} for nothing",
        f"flagged **0 of {suspicious[1]}** suspicious messages",
        "made-up test conversations",
        "says little about your mail",
    ):
        assert part in readme, part
    for part in (
        f"| {found + missed} that need you | {found} right | {missed} missed |",
        f"| {extra + cleared} that don't | {extra} shown for nothing | {cleared} right |",
        f"| Calling everything `reply` | {always[1]} |",
        f"| Rules | {rules[1]} |",
        "25 synthetic development conversations",
        "Claude was run twice, and both are shown",
        "written by one model and checked by another",
        "looked at since the rules were written, so it is not held out",
        "A held-out set exists. It has not been run",
        "All 3 suspicious cases were missed by both",
    ):
        assert part in results, part
    assert suspicious[1] == suspicious[2] == "3"


def test_the_limits_are_stated_plainly() -> None:
    limits = section("README.md", "Limits")
    for part in (
        "Alpha.",
        'Three model-run reviews each ended in "hold".',
        "The fixes after the last review were not re-reviewed.",
        "A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`",
        "`draft` will address it like any other sender.",
        "`ask` is a word search and can miss",
        "an earlier private tool by the same author",
        "Most of it was written by Claude",
        "A quote proves that words are in a message, not what they mean.",
    ):
        assert part in limits, part
    assert "macOS is untested" in flat("README.md")
    assert "refused whole, and counted" in section("docs/USAGE.md", "Limits")
    assert "Riley" not in "".join(read(name) for name in DOCUMENTS)


def test_the_mailbox_limits_in_the_readme_are_the_real_ones() -> None:
    assert f"{MAX_FILES:,} messages and {MAX_TOTAL_BYTES // 1024**2} MB" in flat("README.md")


def test_the_privacy_paragraph_says_which_commands_send_mail_to_claude() -> None:
    privacy = section("README.md", "Privacy")
    for part in (
        "`triage --backend claude`",
        "`ask`",
        "`draft` without `--body`",
        "`manager`",
        "under your own account",
        "never sends mail",
    ):
        assert part in privacy, part


def test_the_manager_section_tells_its_exceptions() -> None:
    manager = section("README.md", "inboxmanager")
    for part in (
        "asks you before any other inboxview command",
        "`inboxview list` and `inboxview explain LETTER`",
        "read-only shell commands",
        "experimental",
        "not yet been tested by hand in an interactive session",
    ):
        assert part in manager, part


def test_usage_lists_the_exit_codes() -> None:
    codes = section("docs/USAGE.md", "Exit codes")
    assert re.findall(r"\| `(\d)` \|", codes) == ["0", "1", "2", "3"]


def test_security_claims_only_what_the_code_does() -> None:
    security = flat("SECURITY.md")
    for part in (
        "untrusted mail",
        "There is no sandbox.",
        'choose "Report a vulnerability"',
        "Only the latest version is supported",
        "with no tools",
    ):
        assert part in security, part


def test_no_document_claims_an_audit() -> None:
    word = "aud" + "ited"
    paths = {*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("src/inboxview/*.md")}
    assert len(paths) >= len(DOCUMENTS)
    for path in paths:
        assert word not in path.read_text(encoding="utf-8").lower(), path.name


def test_the_sdist_takes_named_paths_only() -> None:
    text = read("pyproject.toml")
    sdist = text.partition("[tool.hatch.build.targets.sdist]")[2].partition("\n[")[0]
    listed = re.search(r"^include = \[(.*?)\]", sdist, re.S | re.M)
    assert listed is not None
    assert set(re.findall(r'"([^"]+)"', listed[1])) == {
        "/src",
        "/tests",
        "/docs/*.md",
        "/docs/*.svg",
        "/scripts/record_demo.py",
        "/SECURITY.md",
        "/.github/workflows/ci.yml",
    }


def test_the_package_names_its_links_and_classifiers() -> None:
    text = read("pyproject.toml")
    for part in (
        'Homepage = "https://github.com/BDSchenck/inboxview"',
        'Issues = "https://github.com/BDSchenck/inboxview/issues"',
        "keywords = [",
        '"Development Status :: 3 - Alpha"',
        '"Environment :: Console"',
        '"Operating System :: Microsoft :: Windows"',
        '"Operating System :: POSIX :: Linux"',
        '"Topic :: Communications :: Email"',
        '"Typing :: Typed"',
        *(f'"Programming Language :: Python :: 3.{minor}"' for minor in (10, 11, 12, 13)),
    ):
        assert part in text, part
    assert "MacOS" not in text


def test_ci_runs_where_the_package_is_said_to_run() -> None:
    ci = read(".github/workflows/ci.yml")
    assert "os: [ubuntu-latest, windows-latest]" in ci
    assert 'python: ["3.10", "3.13"]' in ci
    assert "macos" not in ci
    assert "actions/checkout@v7" in ci and "actions/setup-python@v7" in ci
    assert "- run: python scripts/record_demo.py --check" in ci
