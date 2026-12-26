#!/usr/bin/env python3
"""LyX → LaTeX → LaMD conversion for the NPA archive.

Notes and slides are converted independently from lectureNotes.lyx and
lectureSlides.lyx. Fidelity checks fail the run if the notes lose more than 10%
of the LyX word count, or if any foil loses a table, figure, caption, equation
or its wording.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from emit_lamd import (  # noqa: E402
    split_tex_units,
    units_to_notes,
    write_snippet,
)
import emit_slides  # noqa: E402
import figures  # noqa: E402
from emit_tex import document_to_tex  # noqa: E402
from fidelity import compare, compare_foils, lamd_stats, lyx_stats, tex_stats, write_report  # noqa: E402
from lyx14 import Figure, TextRun, parse_file  # noqa: E402
from mapping import (  # noqa: E402
    EXERCISES,
    LECTURES,
    PYTHON_INCLUDES,
    READINGS,
    lecture_for_chapter,
    lecture_for_foil,
)

BUILD = ROOT / "build" / "conversion"
GEN_NOTES = ROOT / "snippets" / "_npa" / "generated" / "notes"
GEN_SLIDES = ROOT / "snippets" / "_npa" / "generated" / "slides"
LAMD = ROOT / "_lamd"


def split_by_macro(tex: str, macro: str) -> list[tuple[str, str]]:
    """Return (title, body) chunks starting at each \\macro{title}."""
    pattern = rf"^\\{macro}\*?\{{(.*)\}}\s*$"
    import re

    lines = tex.splitlines()
    chunks: list[tuple[str, list[str]]] = []
    current_title = ""
    current: list[str] = []
    for line in lines:
        m = re.match(pattern, line.strip())
        if m:
            if current_title or current:
                chunks.append((current_title, current))
            current_title = m.group(1)
            current = [line]
            continue
        current.append(line)
    if current_title or current:
        chunks.append((current_title, current))
    return [(t, "\n".join(b) + "\n") for t, b in chunks]


def split_mg1(body: str) -> tuple[str, str]:
    """ARQ is a section of the M/G/1 chapter; it is its own lecture."""
    import re

    # The heading is indented when LyX nests it under an unclosed list.
    m = re.search(r"^[ \t]*\\section\{Automatic Repeat Request.*$", body, re.M)
    if not m:
        return body, ""
    # Markdown would read the leftover indentation as code.
    arq = "\n".join(line.lstrip() for line in body[m.start() :].splitlines())
    return body[: m.start()], arq + "\n"


def guard_name(prefix: str, lecture_id: str) -> str:
    parts = "".join(p.title() for p in lecture_id.replace("-", " ").split())
    return f"npaGen{prefix}{parts}"


def write_lecture_files(notes_by: dict[str, str], slides_by: dict[str, str]) -> None:
    for lecture_id, meta in LECTURES.items():
        if meta["kind"] != "lecture":
            continue
        notes_path = GEN_NOTES / f"{lecture_id}.md"
        slides_path = GEN_SLIDES / f"{lecture_id}.md"
        if lecture_id in notes_by:
            write_snippet(notes_path, guard_name("Notes", lecture_id), notes_by[lecture_id])
        if lecture_id in slides_by:
            write_snippet(slides_path, guard_name("Slides", lecture_id), slides_by[lecture_id])
        dest = LAMD / f"{lecture_id}.md"
        dest.write_text(lecture_markdown(lecture_id, meta), encoding="utf-8")


def lecture_markdown(lecture_id: str, meta: dict) -> str:
    fm = [
        "---",
        f"week: {meta['week']}",
        f"session: {meta['session']}",
        f"title: {meta['title']!r}".replace("'", '"')
        if False
        else f'title: "{meta["title"]}"',
        "abstract: >",
    ]
    abstract = meta["abstract"].rstrip()
    for line in abstract.split("\n"):
        fm.append(f"  {line}")
    fm.append(f"date: {meta['date']}")
    if meta.get("featured_image"):
        fm.append(f"featured_image: {meta['featured_image']}")
    fm.append("---")
    body = [
        "",
        # LaMD opens every deck with an untitled slide for its own definitions.
        # Put the abstract there so that it is not blank.
        f"\\slides{{**In this lecture**\n\n{abstract}\n}}",
        "",
        f"\\include{{snippets/_npa/generated/notes/{lecture_id}.md}}",
    ]
    for path in PYTHON_INCLUDES.get(lecture_id, []):
        body.append(f"\\include{{{path}}}")
    body.append(f"\\include{{snippets/_npa/generated/slides/{lecture_id}.md}}")
    body.append("")
    for key, note in READINGS.get(lecture_id, []):
        body.append(f"\\addreading{{{key}}}{{{note}}}")
    if READINGS.get(lecture_id):
        body.append("")
    for key, note in EXERCISES.get(lecture_id, []):
        body.append(f"\\addexercise{{{key}}}{{{note}}}")
    if EXERCISES.get(lecture_id):
        body.append("")
    body.extend(
        [
            "\\reading",
            "",
        ]
    )
    if EXERCISES.get(lecture_id):
        body.extend(["\\exercises", ""])
    body.extend(["\\references", ""])
    return "\n".join(fm + body)


def _number_tables(blocks, refs) -> dict[str, int]:
    """Markdown tables carry no \\label, so write "Table 3: " into the caption."""
    labels: dict[str, int] = {}
    for block in blocks:
        number = refs.tables.get(id(block))
        if number:
            block.caption.insert(0, TextRun(text=f"Table {number}: "))
            if block.label:
                labels[block.label] = number
        labels |= _number_tables(
            getattr(block, "nested", None) or getattr(block, "blocks", None) or [], refs
        )
    return labels


def convert_notes(lyx_path: Path) -> tuple[str, dict[str, str], dict]:
    doc = parse_file(lyx_path)
    refs = emit_slides.References.from_blocks(doc.blocks)
    table_numbers = _number_tables(doc.blocks, refs)
    tex = document_to_tex(doc)
    for label, number in table_numbers.items():
        tex = tex.replace(f"\\ref{{{label}}}", str(number))
    # Each lecture ends with LaMD's \\references.
    tex = re.sub(r"\\bibtex(\[[^\]]*\])?\{[^}]*\}", "", tex)
    (BUILD / "notes.tex").write_text(tex, encoding="utf-8")
    notes_by: dict[str, list[str]] = {}
    for title, chunk in split_by_macro(tex, "chapter"):
        lecture_id = lecture_for_chapter(title) if title else "course-info-practical"
        if lecture_id is None:
            lecture_id = "course-info-practical"
        if lecture_id == "mg1":
            main, arq = split_mg1(chunk)
            notes_by.setdefault("mg1", []).append(units_to_notes(split_tex_units(main)))
            if arq.strip():
                notes_by.setdefault("mg1-arq", []).append(
                    units_to_notes(split_tex_units(arq))
                )
            continue
        notes_by.setdefault(lecture_id, []).append(units_to_notes(split_tex_units(chunk)))
    joined = {k: "\n\n".join(v) for k, v in notes_by.items()}
    return tex, joined, lyx_stats(doc)


def convert_slides(
    lyx_path: Path,
) -> tuple[str, dict[str, str], dict, list[emit_slides.ConvertedGroup]]:
    """LaTeX for the FoilTeX rebuild, and LaMD slides straight from the block tree."""
    (BUILD / "slides.tex").write_text(
        tex := document_to_tex(parse_file(lyx_path)), encoding="utf-8"
    )
    # document_to_tex regroups answers in place, so parse afresh.
    doc = parse_file(lyx_path)
    groups = emit_slides.convert(doc.blocks)
    slides_by: dict[str, list[str]] = {}
    for group in groups:
        lecture_id = lecture_for_foil(group.foils[-1].index) or "course-info-practical"
        slides_by.setdefault(lecture_id, []).extend(group.slides)
    joined = {k: "\n\n".join(v) for k, v in slides_by.items()}
    return tex, joined, lyx_stats(doc), groups


def render_figures(*lyx_paths: Path, force: bool) -> None:
    """Figures come first: slide layout depends on their shape."""
    stems: set[str] = set()

    def visit(blocks) -> None:
        for block in blocks:
            if isinstance(block, Figure) and block.panels:
                stems.add(emit_slides.panel_stem(block))
            visit(getattr(block, "nested", None) or getattr(block, "blocks", None) or [])

    for path in lyx_paths:
        visit(parse_file(path).blocks)
    for stem in figures.rasterize_all(stems, force=force):
        print(f"no PNG for figure {stem} (needs Ghostscript and diagrams/{stem}.eps)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--notes",
        type=Path,
        default=ROOT / "lectureNotes.lyx",
        help="LyX notes source",
    )
    parser.add_argument(
        "--slides",
        type=Path,
        default=ROOT / "lectureSlides.lyx",
        help="LyX FoilTeX source",
    )
    parser.add_argument(
        "--skip-slides",
        action="store_true",
        help="Convert notes only",
    )
    parser.add_argument(
        "--figures",
        action="store_true",
        help="Re-render every EPS figure, not only the missing ones",
    )
    args = parser.parse_args(argv)
    BUILD.mkdir(parents=True, exist_ok=True)

    notes_tex, notes_by, notes_lyx = convert_notes(args.notes)
    slides_tex, slides_by, slides_lyx, groups = (
        "", {}, {"words": 0, "figures": 0, "warnings": []}, []
    )
    if not args.skip_slides:
        render_figures(args.notes, args.slides, force=args.figures)
        slides_tex, slides_by, slides_lyx, groups = convert_slides(args.slides)

    write_lecture_files(notes_by, slides_by)

    all_notes = "\n\n".join(notes_by.values())
    all_slides = "\n\n".join(slides_by.values())
    (BUILD / "notes.md").write_text(all_notes, encoding="utf-8")
    (BUILD / "slides.md").write_text(all_slides, encoding="utf-8")

    report = compare(
        notes_lyx,
        tex_stats(notes_tex),
        lamd_stats(all_notes),
        {"newslides": 0, "words": 0, "figures": 0, "display_equations": 0},
    )
    if slides_tex:
        slide_md = lamd_stats(all_slides)
        sreport = compare(
            slides_lyx,
            tex_stats(slides_tex),
            slide_md,
            slide_md,
            word_floor=0.85,
        )
        for check in sreport.checks:
            if check.name == "lyx-to-notes-words":
                check.name = "lyx-to-slides-words"
            else:
                check.name = "slides-" + check.name
            report.checks.append(check)
        report.checks.extend(compare_foils(groups).checks)
    write_report(report, BUILD / "fidelity.md")
    print(report.markdown())
    print(f"wrote {BUILD}")
    print(f"notes lectures: {sorted(notes_by)}")
    print(f"slides lectures: {sorted(slides_by)}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
