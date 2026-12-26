"""Compare LyX, conversion LaTeX, and LaMD so the second stage cannot silently drop material."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from lyx14 import (
    Document,
    Figure,
    Formula,
    Graphics,
    Table,
    TextRun,
    iter_runs,
    plain_text,
)


WORD_RE = re.compile(r"[A-Za-z0-9]+")


def words(text: str) -> list[str]:
    return WORD_RE.findall(text.lower())


def word_count(text: str) -> int:
    return len(words(text))


def lyx_stats(doc: Document) -> dict:
    text_parts: list[str] = []
    figures = 0
    equations = 0
    seen_files: set[str] = set()
    for run in iter_runs(doc.blocks):
        if isinstance(run, Graphics) and run.filename not in seen_files:
            figures += 1
            seen_files.add(run.filename)
        elif isinstance(run, Formula):
            if run.tex.startswith(("\\[", "\\begin")):
                equations += 1
        if isinstance(run, TextRun):
            text_parts.append(run.text)
    body = " ".join(text_parts)
    return {
        "words": word_count(body),
        "figures": figures,
        "display_equations": equations,
        "warnings": list(doc.warnings),
    }


def tex_stats(tex: str) -> dict:
    figures = len(re.findall(r"\\includegraphics", tex))
    display = len(re.findall(r"\\\[|\\begin\{equation\}|\\begin\{eqnarray", tex))
    foilheads = len(re.findall(r"^\s*\\foilhead(?:\[[^\]]*\])?\{", tex, re.M))
    chapters = len(re.findall(r"\\chapter", tex))
    # Strip macros for a rough word count of remaining text.
    stripped = re.sub(r"\\[A-Za-z]+\*?(\[[^\]]*\])?\{[^{}]*\}", " ", tex)
    stripped = re.sub(r"\\[\[\]]", " ", stripped)
    return {
        "words": word_count(stripped),
        "figures": figures,
        "display_equations": display,
        "foilheads": foilheads,
        "chapters": chapters,
    }


def lamd_stats(markdown: str) -> dict:
    notes = re.findall(r"\\notes\{", markdown)
    slides = re.findall(r"\\newslide\{", markdown)
    figures = len(re.findall(r"\\includepng", markdown))
    display = len(re.findall(r"\$\$|\\\[|\\begin\{equation\}|\\begin\{eqnarray", markdown))
    stripped = re.sub(r"\\[A-Za-z]+", " ", markdown)
    return {
        "words": word_count(stripped),
        "figures": figures,
        "display_equations": display,
        "notes_blocks": len(notes),
        "newslides": len(slides),
    }


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append(Check(name, ok, detail))

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def markdown(self) -> str:
        lines = ["# Conversion fidelity", ""]
        for c in self.checks:
            mark = "ok" if c.ok else "FAIL"
            lines.append(f"- **{mark}** `{c.name}` — {c.detail}")
        return "\n".join(lines) + "\n"


def compare(
    lyx: dict,
    tex: dict,
    lamd_notes: dict,
    lamd_slides: dict,
    word_floor: float = 0.90,
) -> Report:
    report = Report()
    if lyx["words"]:
        ratio = tex["words"] / lyx["words"]
        report.add(
            "lyx-to-tex-words",
            ratio >= word_floor,
            f"LyX {lyx['words']} words → TeX {tex['words']} ({ratio:.0%})",
        )
        nratio = lamd_notes["words"] / lyx["words"]
        report.add(
            "lyx-to-notes-words",
            nratio >= word_floor,
            f"LyX {lyx['words']} words → notes {lamd_notes['words']} ({nratio:.0%})",
        )
    if lyx["figures"]:
        report.add(
            "figures-tex",
            tex["figures"] >= lyx["figures"] * 0.9,
            f"LyX figures {lyx['figures']} → TeX {tex['figures']}",
        )
        report.add(
            "figures-notes",
            lamd_notes["figures"] >= lyx["figures"] * 0.70,
            f"LyX figures {lyx['figures']} → converted {lamd_notes['figures']}",
        )
    if tex.get("foilheads", 0) >= 10:
        report.add(
            "foil-split",
            lamd_slides["newslides"] >= tex["foilheads"],
            f"{tex['foilheads']} A4 foils → {lamd_slides['newslides']} Reveal slides",
        )
    if lyx.get("warnings"):
        report.add(
            "unhandled-insets",
            False,
            f"{len(lyx['warnings'])} parser warnings: " + "; ".join(lyx["warnings"][:8]),
        )
    else:
        report.add("unhandled-insets", True, "no unhandled insets")
    return report


# Totals hide a lost table behind a repeated word, so slides are also compared
# foil by foil with the LyX tree they came from.
FOIL_WORD_FLOOR = 0.97
LEFTOVERS = {
    "undefined reference": re.compile(r"\?\?|\\ref\{|⟦"),
    "LyX answer marker": re.compile(r"\\answer|^[ \t]*\\?\}\{\d+\}[ \t]*$|\\begin\{answer", re.M),
    "empty bullet": re.compile(r"^[ \t]*(\*|\d+\.|\([a-z]\))[ \t]*$", re.M),
    "raw list or table": re.compile(r"\\item\b|\\begin\{(itemize|enumerate|tabular|eqnarray)"),
    "bullet inside text": re.compile(r"\S \* [A-Z$]"),
}


def _maths_key(tex: str) -> str:
    tex = re.sub(r"\\label\{[^}]*\}|\\nonumber|\\qquad\(\d+\)", "", tex)
    tex = tex.replace(r"\lbrace", r"\{").replace(r"\rbrace", r"\}")
    return re.sub(r"\\,|[&\s]", "", tex)


def _source_rows(tex: str) -> list[str]:
    """The lines of a LyX display, without the blank ones used as spacers."""
    body = re.sub(r"\\(begin|end)\{(equation|eqnarray)\*?\}|^\s*\\\[|\\\]\s*$", "", tex)
    if "eqnarray" not in tex:
        return [body]
    return [row for row in re.split(r"\\\\", body) if row.strip()]


def foil_losses(group) -> list[str]:
    """What a foil (or overlay sequence) had in LyX that its slides lack."""
    slides = "\n\n".join(group.slides)
    maths = _maths_key(slides)
    have = set(words(re.sub(r"\\[A-Za-z]+", " ", slides)))
    lost: list[str] = []
    wanted: list[str] = []

    def runs(items) -> None:
        for run in items:
            if isinstance(run, Formula) and not run.tex.strip().startswith("$"):
                for row in _source_rows(run.tex):
                    if _maths_key(row) not in maths:
                        lost.append(f"equation {row.strip()[:40]!r}")
            elif isinstance(run, TextRun):
                wanted.extend(words(run.text))

    def visit(blocks) -> None:
        for block in blocks:
            if isinstance(block, Figure):
                for panel in block.panels:
                    if Path(panel.filename).stem not in slides:
                        lost.append(f"figure {Path(panel.filename).stem}")
            if isinstance(block, (Figure, Table)) and block.caption:
                caption = words(plain_text([r for r in block.caption if isinstance(r, TextRun)]))
                if not set(caption) <= have:
                    lost.append(f"caption {' '.join(caption[:6])!r}")
            if isinstance(block, Table):
                if not block.rows:
                    lost.append("table with no rows in the parse")
                for row in block.rows:
                    for cell in row:
                        runs(cell)
                        if not set(words(plain_text([r for r in cell if isinstance(r, TextRun)]))) <= have:
                            lost.append(f"table cell {plain_text(cell)[:30]!r}")
            runs(getattr(block, "runs", []))
            visit(getattr(block, "nested", None) or getattr(block, "blocks", None) or [])

    for foil in group.foils:
        visit(foil.blocks)
    missing = [w for w in wanted if w not in have]
    if wanted and len(missing) / len(wanted) > 1 - FOIL_WORD_FLOOR:
        lost.append(f"words {sorted(set(missing))[:8]}")
    return lost


def slide_faults(group) -> list[str]:
    faults = []
    for slide in group.slides:
        visible = slide.split("\\speakernotes{")[0]
        body = re.sub(r"\\newslide\{[^\n]*\}|\\slides\{|[{}\s]", "", visible)
        if not body:
            faults.append("blank slide")
        faults.extend(name for name, pattern in LEFTOVERS.items() if pattern.search(slide))
    return faults


def compare_foils(groups) -> Report:
    report = Report()
    for name, check in (("slides-foil-content", foil_losses), ("slides-foil-faults", slide_faults)):
        found = []
        for group in groups:
            for problem in check(group):
                found.append(f"foil {group.foils[-1].index} ({group.foils[-1].title}): {problem}")
        n = sum(len(g.foils) for g in groups)
        report.add(name, not found, "; ".join(found) if found else f"{n} foils checked")
    return report


def write_report(report: Report, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(report.markdown(), encoding="utf-8")
