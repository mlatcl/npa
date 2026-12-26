"""Emit LaMD slides straight from the LyX block tree of the 2006 FoilTeX deck.

Each portrait foil is a sequence of atoms (a bullet, a paragraph, a display, a
figure, a table). Atoms keep their list nesting, and a foil becomes as many
slides as its atoms need, broken where a lecturer would pause. Worked
derivations that LyX stored as cumulative copies of one foil keep one slide per
step.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field, replace
from pathlib import Path

from emit_lamd import pythonise_matlab, stem_of
from emit_tex import width_to_frac
from lyx14 import (
    LIST_LAYOUTS,
    Answer,
    Block,
    Command,
    Figure,
    Footnote,
    Formula,
    Graphics,
    Heading,
    Note,
    Paragraph,
    Run,
    Table,
    TextRun,
    _is_foil_heading,
    plain_text,
)

ROOT = Path(__file__).resolve().parents[2]
PNG_DIR = ROOT / "slides" / "diagrams" / "npa"

# Geometry of a slide, in lines of body text. A Beamer frame holds about 17; the
# Sheffield Reveal theme, whose crest takes the top corner, about 14.
LINE_CHARS = 60
SLIDE_LINES = 14.0
FIGURE_LINES = 8.5
TEXT_WIDTH_LINES = 22.6

AUTHORS = {"Bertsekas:data92": "Bertsekas and Gallager"}


# --------------------------------------------------------------------------
# Cross references


@dataclass
class References:
    """Numbers for figures, tables and equations, as printed in 2006.

    Decks are split by lecture and foils by slide, so LaTeX cannot resolve a
    \\ref across them. Notes were not printed and so take no number.
    """

    numbers: dict[str, str] = field(default_factory=dict)
    figures: dict[int, int] = field(default_factory=dict)
    tables: dict[int, int] = field(default_factory=dict)

    @classmethod
    def from_blocks(cls, blocks: list[Block]) -> "References":
        refs = cls()
        n_fig = n_tab = n_eq = 0
        title = ""
        hidden = False

        def equation(tex: str) -> None:
            nonlocal n_eq
            for env, body in re.findall(r"\\begin\{(equation|eqnarray)\}(.*?)\\end\{\1\}", tex, re.S):
                rows = re.split(r"\\\\", body) if env == "eqnarray" else [body]
                for row in rows:
                    if r"\nonumber" in row or not row.strip():
                        continue
                    n_eq += 1
                    for label in re.findall(r"\\label\{([^}]+)\}", row):
                        refs.numbers[label] = str(n_eq)

        def runs(items: list[Run]) -> None:
            for run in items:
                if isinstance(run, Formula):
                    equation(run.tex)
                elif isinstance(run, TextRun):
                    equation(run.text)
                elif isinstance(run, Command) and run.raw.startswith(r"\label"):
                    refs.numbers.setdefault(_arg(run.raw), f"‘{title}’")

        def visit(items: list[Block]) -> None:
            nonlocal n_fig, n_tab, title, hidden
            for block in items:
                if isinstance(block, Heading):
                    if _is_foil_heading(block):
                        hidden = block.from_note
                        title = inline_md(
                            [r for r in block.runs if not isinstance(r, Command)]
                        )
                    runs(block.runs)
                elif hidden or isinstance(block, Note):
                    continue
                elif isinstance(block, Paragraph):
                    runs(block.runs)
                    visit(block.nested)
                elif isinstance(block, Figure):
                    n_fig += 1
                    refs.figures[id(block)] = n_fig
                    if block.label:
                        refs.numbers.setdefault(block.label, str(n_fig))
                elif isinstance(block, Table):
                    if block.caption:
                        n_tab += 1
                        refs.tables[id(block)] = n_tab
                        if block.label:
                            refs.numbers[block.label] = str(n_tab)
                elif isinstance(block, (Answer, Footnote)):
                    visit(block.blocks)

        visit(blocks)
        return refs

    def resolve(self, text: str) -> str:
        def repl(m: re.Match[str]) -> str:
            kind, label = m.group(1) or "", m.group(3)
            number = self.numbers.get(label)
            if m.group(2):  # "(\ref{eq})"
                return f"({number})" if number else "the earlier equation"
            if number is None:
                return f"the {kind.strip().lower() or 'earlier result'}"
            if kind.strip() == "Section":
                return number
            return f"{kind}{number}"

        return re.sub(
            r"((?:Figure|Table|Section)[\s\u00a0]+)?(\()?⟦([^⟧]+)⟧(?(2)\))", repl, text
        )


def _arg(raw: str) -> str:
    m = re.search(r"\{([^}]*)\}", raw)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------
# Inline text and maths


MATH_SPLIT = re.compile(
    r"(\\\[.*?\\\]|\\begin\{(?P<env>equation\*?|eqnarray\*?)\}.*?\\end\{(?P=env)\}|\$[^$]+\$)",
    re.S,
)


def text_md(text: str) -> str:
    text = re.sub(r"\\~[ ]?", "\u00a0", text)
    text = text.replace("~", " ").replace("\n", " ")
    text = text.replace("``", "“").replace("''", "”").replace("`", "‘").replace("'", "’")
    text = text.replace("---", "—").replace("--", "–")
    return re.sub(r"([*_<#])", r"\\\1", text)


def inline_math(tex: str) -> str:
    return f"${clean_math(tex.strip().strip('$'))}$"


def clean_math(tex: str) -> str:
    tex = re.sub(r"\\label\{[^}]*\}", "", tex)
    tex = tex.replace(r"\nonumber", "")
    # MathJax prints a thin space inside \textrm literally.
    tex = re.sub(
        r"\\textrm\{([^{}]*)\}",
        lambda m: r"\textrm{" + re.sub(r"(\\,)+", " ", m.group(1)) + "}",
        tex,
    )
    # GPP needs balanced braces inside a macro argument.
    tex = tex.replace(r"\{", r"\lbrace ").replace(r"\}", r"\rbrace ")
    return re.sub(r"[ \t\n]+", " ", tex).strip()


@dataclass
class Display:
    """A display: one formula, or the rows of an alignment."""

    rows: list[str]
    aligned: bool = False
    tag: str = ""

    def md(self) -> str:
        # Not \\tag: MathJax sizes a tagged display from its container, which
        # Reveal has hidden, and shrinks it to nothing.
        tag = f"\\qquad({self.tag})" if self.tag else ""
        if not self.aligned:
            return f"$$\n{self.rows[0]}{tag}\n$$"
        body = " \\\\\n".join(self.rows)
        return f"$$\n\\begin{{aligned}}\n{body}\n\\end{{aligned}}{tag}\n$$"

    def lines(self) -> float:
        gap = 0.35 if self.aligned else 0
        return 1.2 + sum(_row_height(r) + gap for r in self.rows)


def _row_height(tex: str) -> float:
    if r"\begin{array}" in tex:
        return 1.2 * (tex.count(r"\\") + 1)
    if r"\frac" in tex and re.search(r"\\(sum|prod|int|lim)", tex):
        return 3.2
    if re.search(r"\\(sum|prod)\b", tex):
        return 2.7
    if re.search(r"\\(frac|int)\b", tex):
        return 2.1
    return 1.4


def _split_rows(body: str) -> list[str]:
    """Split on \\\\ that is not inside an array."""
    rows, depth, start = [], 0, 0
    for m in re.finditer(r"\\begin\{array\}|\\end\{array\}|\\\\", body):
        if m.group().startswith(r"\begin"):
            depth += 1
        elif m.group().startswith(r"\end"):
            depth -= 1
        elif depth == 0:
            rows.append(body[start : m.start()])
            start = m.end()
    return rows + [body[start:]]


def parse_display(tex: str, refs: References | None) -> Display:
    labels = re.findall(r"\\label\{([^}]+)\}", tex)
    tag = next((refs.numbers[l] for l in labels if refs and l in refs.numbers), "")
    m = re.match(r"\s*\\begin\{(equation|eqnarray)\*?\}(.*)\\end\{\1\*?\}\s*$", tex, re.S)
    if m and m.group(1) == "eqnarray":
        rows = []
        for row in _split_rows(m.group(2)):
            row = clean_math(row)
            if not row:
                continue  # blank rows held the derivation at a fixed height
            cells = [c.strip() for c in row.split("&")]
            if len(cells) == 3:
                row = f"{cells[0]} &{cells[1]} {cells[2]}".strip()
            rows.append(row)
        if len(rows) == 1:
            return Display([rows[0].replace("&", "")], tag=tag)
        return Display(rows, aligned=True, tag=tag)
    body = m.group(2) if m else re.sub(r"^\s*\\\[|\\\]\s*$", "", tex)
    return Display([clean_math(body)], tag=tag)


def _mark(text: str, mark: str) -> str:
    core = text.strip()
    if not core:
        return text
    lead = text[: len(text) - len(text.lstrip())]
    return f"{lead}{mark}{core}{mark}{text[len(text.rstrip()):]}"


def command_md(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith(r"\ref"):
        return f"⟦{_arg(raw)}⟧"
    if raw.startswith(r"\citeauthor"):
        return AUTHORS.get(_arg(raw), f"@{_arg(raw)}")
    if raw.startswith(r"\cite"):
        note = re.search(r"\[([^\]]+)\]", raw)
        extra = f", {note.group(1)}" if note else ""
        return f"[@{_arg(raw)}{extra}]"
    if raw.startswith(r"\url"):
        return f"<{_arg(raw)}>"
    return ""  # sizes, labels, and the \answer{ ... }{n} wrappers


def segments(
    runs: list[Run], refs: References | None, notes: dict[int, str] | None = None
) -> list[str | Display]:
    """Text and displays, in reading order."""
    out: list[str | Display] = [""]

    def add(text: str) -> None:
        if isinstance(out[-1], Display):
            out.append("")
        out[-1] += text  # type: ignore[operator]

    def add_tex(text: str, mark: str = "") -> None:
        pos = 0
        for m in MATH_SPLIT.finditer(text):
            add(_mark(text_md(text[pos : m.start()]), mark) if mark else text_md(text[pos : m.start()]))
            if m.group().startswith("$"):
                add(inline_math(m.group()))
            else:
                out.append(parse_display(m.group(), refs))
            pos = m.end()
        rest = re.sub(r"\\(ref)\{([^}]+)\}", r"⟦\2⟧", text[pos:])
        add(_mark(text_md(rest), mark) if mark else text_md(rest))

    for i, run in enumerate(runs):
        if notes and i in notes:
            add(f"⟪{notes[i]}⟫")
        if isinstance(run, TextRun):
            add_tex(run.text, "**" if run.bold else "*" if run.emph else "")
        elif isinstance(run, Formula):
            if run.tex.strip().startswith("$"):
                add(inline_math(run.tex))
            else:
                out.append(parse_display(run.tex, refs))
        elif isinstance(run, Command):
            add(command_md(run.raw))
    if notes:
        for i, note in notes.items():
            if i >= len(runs):
                add(f"⟪{note}⟫")
    done: list[str | Display] = []
    for seg in out:
        if isinstance(seg, str):
            seg = refs.resolve(seg) if refs else seg
            seg = re.sub(r"[ ]+", " ", seg)
            seg = re.sub(r" +([.,;])", r"\1", seg).strip()
            if not seg.strip(" .\u00a0"):
                continue
            seg = pythonise_matlab(seg)
        done.append(seg)
    return done


def inline_md(runs: list[Run], refs: References | None = None) -> str:
    parts = segments(runs, refs)
    return " ".join(p if isinstance(p, str) else "$" + p.rows[0] + "$" for p in parts)


def visible_length(md: str) -> int:
    md = re.sub(r"\\(left|right|mathbf|textrm|begin|end)\b", "", md)
    md = re.sub(r"\\[A-Za-z]+", "x", md)
    return len(re.sub(r"[{}$^_*\\]", "", md))


# --------------------------------------------------------------------------
# Atoms


@dataclass
class Item:
    marker: str
    depth: int


@dataclass
class Atom:
    kind: str  # text | math | figure | table
    md: str
    lines: float
    path: tuple[int, ...] = ()  # ids of the list items this sits in
    marker: str = ""  # set on the atom that opens path[-1]
    display: Display | None = None
    label: str = ""
    footnotes: list[str] = field(default_factory=list)


@dataclass
class SlideFoil:
    index: int
    title: str
    atoms: list[Atom]
    notes: list[tuple[int, str]]  # (atoms before the note, markdown)
    from_note: bool = False
    blocks: list[Block] = field(default_factory=list)


def png_size(stem: str) -> tuple[int, int] | None:
    path = PNG_DIR / f"{stem}.png"
    if not path.is_file():
        return None
    head = path.read_bytes()[:24]
    return struct.unpack(">II", head[16:24])


def panel_stem(figure: Figure) -> str:
    """Side-by-side panels are joined into one image; LaMD columns are HTML only."""
    return "+".join(stem_of(p.filename) for p in figure.panels).replace("+", "-with-")


class AtomBuilder:
    def __init__(self, refs: References, foil_index: int):
        self.refs = refs
        self.foil = foil_index
        self.atoms: list[Atom] = []
        self.notes: list[tuple[int, str]] = []
        self._ids = 0
        self._marks = 0

    def blocks(self, blocks: list[Block], path: tuple[int, ...] = ()) -> None:
        count = 0
        layout = None
        for block in blocks:
            if isinstance(block, Paragraph) and block.layout in LIST_LAYOUTS:
                count = count + 1 if block.layout == layout else 1
                layout = block.layout
                self.item(block, path, count)
                continue
            if isinstance(block, Paragraph):
                if plain_text(block.runs).strip(" ~") or block.nested:
                    layout = None
                self.paragraph(block, path)
            elif isinstance(block, Figure):
                layout = None
                self.figure(block, path)
            elif isinstance(block, Table):
                layout = None
                self.table(block, path)
            elif isinstance(block, Answer):
                self.blocks(block.blocks, path)
            elif isinstance(block, Note):
                self.note(block, path)
            elif isinstance(block, Formula):
                self.add_segments([parse_display(block.tex, self.refs)], path)
            elif isinstance(block, Footnote):
                self.atoms.append(self._text(self._plain(block.blocks), path))

    def item(self, block: Paragraph, path: tuple[int, ...], count: int) -> None:
        self._ids += 1
        inner = path + (self._ids,)
        marker = "*"
        if block.layout == "Enumerate":
            numbered = any(self._is_number(i) for i in path)
            marker = f"({chr(96 + count)})" if numbered else f"{count}."
            self._numbered.add(self._ids)
        segs = self._segments(block)
        if block.layout == "Description" and segs and isinstance(segs[0], str):
            label, _, rest = segs[0].partition(" ")
            segs[0] = f"**{label}** {rest}".strip()
        if not segs and not block.nested:
            return
        if not segs or isinstance(segs[0], Display):
            segs = ["", *segs]
        start = len(self.atoms)
        self.add_segments(segs, inner)
        self.atoms[start].marker = marker
        self.blocks([b for b in block.nested if not self._is_mark(b)], inner)
        # An item that only wraps a display or figure needs no bullet of its own.
        if not self.atoms[start].md:
            following = self.atoms[start + 1 :]
            del self.atoms[start]
            if following and following[0].kind == "text" and not following[0].marker:
                following[0].marker = marker
            else:
                for atom in following:
                    atom.path = tuple(i for i in atom.path if i != inner[-1])

    @property
    def _numbered(self) -> set[int]:
        return self.__dict__.setdefault("_numbered_ids", set())

    def _is_number(self, item: int) -> bool:
        return item in self._numbered

    @staticmethod
    def _is_mark(block: Block) -> bool:
        return isinstance(block, Footnote) and block.at_run is not None

    def _segments(self, block: Paragraph) -> list[str | Display]:
        marks = {
            b.at_run: self._plain(b.blocks) for b in block.nested if self._is_mark(b)
        }
        return segments(block.runs, self.refs, marks)  # type: ignore[arg-type]

    def _plain(self, blocks: list[Block]) -> str:
        return " ".join(
            inline_md(b.runs, self.refs) for b in blocks if isinstance(b, Paragraph)
        )

    def paragraph(self, block: Paragraph, path: tuple[int, ...]) -> None:
        nested = [b for b in block.nested if not self._is_mark(b)]
        if nested and re.fullmatch(r"\s*(/\s*)+", plain_text(block.runs)):
            # Kendall's A/B/m/K, drawn as four minipages.
            fields = [self._plain([b]) for b in nested]
            self.atoms.append(self._text(" / ".join(fields), path))
            return
        self.add_segments(self._segments(block), path)
        self.blocks(nested, path)

    def _text(self, md: str, path: tuple[int, ...]) -> Atom:
        # Reveal would move a Markdown footnote to a slide of its own.
        footnotes = re.findall(r"⟪(.*?)⟫", md)
        for note in footnotes:
            self._marks += 1
            md = md.replace(f"⟪{note}⟫", f"^{self._marks}^", 1)
        footnotes = [
            f"^{self._marks - len(footnotes) + k}^ {note}" for k, note in enumerate(footnotes, 1)
        ]
        width = LINE_CHARS - 4 * max(0, len(path) - 1)
        lines = max(1, -(-visible_length(md) // width)) + 0.45
        lines += sum(0.5 + -(-visible_length(n) // LINE_CHARS) for n in footnotes)
        return Atom("text", md, lines, path, footnotes=footnotes)

    def add_segments(self, segs: list[str | Display], path: tuple[int, ...]) -> None:
        for seg in segs:
            if isinstance(seg, Display):
                self.atoms.append(Atom("math", "", seg.lines(), path, display=seg))
            else:
                self.atoms.append(self._text(seg, path))

    def figure(self, figure: Figure, path: tuple[int, ...]) -> None:
        caption = inline_md(figure.caption, self.refs)
        if not figure.panels:
            if caption:
                self.atoms.append(self._text(caption, path))
            return
        number = self.refs.figures.get(id(figure))
        if number and caption:
            caption = f"Figure {number}: {caption}"
        stem = panel_stem(figure)
        width, height = png_size(stem) or (4, 3)
        aspect = width / height
        fraction = 0.95
        given = [width_to_frac(p.width) for p in figure.panels if p.width]
        if given:
            fraction = min(0.95, sum(float(g) for g in given if g) or 0.95)
        fraction = min(fraction, FIGURE_LINES * aspect / TEXT_WIDTH_LINES)
        lines = fraction * TEXT_WIDTH_LINES / aspect
        lines += 1.2 + -(-visible_length(caption) // LINE_CHARS)
        label = f"{(figure.label or stem).split(':')[-1]}-{self.foil}"
        # Two digits: LaMD's PDF route reads "100%" as 0.100\textwidth.
        md = (
            f"\\figure{{\\includepng{{\\diagramsDir/npa/{stem}}}{{{round(fraction * 100):02d}%}}}}"
            f"{{{caption}}}{{{label}}}"
        )
        self.atoms.append(Atom("figure", md, lines, (), label=stem))

    def table(self, table: Table, path: tuple[int, ...]) -> None:
        md, lines = table_md(table, self.refs)
        if not md:
            return
        number = self.refs.tables.get(id(table))
        if table.caption:
            caption = inline_md(table.caption, self.refs)
            if number:
                caption = f"Table {number}: {caption}"
            md += f"\n\n{caption}"
            lines += 0.4 + -(-visible_length(caption) // LINE_CHARS)
        self.atoms.append(Atom("table", md, lines, ()))

    def note(self, note: Note, path: tuple[int, ...]) -> None:
        """Speaker notes; a figure in a note was the lecturer's reveal, so show it."""
        before = len(self.atoms)
        inner = AtomBuilder(self.refs, self.foil)
        inner.blocks(note.blocks)
        shown = [a for a in inner.atoms if a.kind == "figure"]
        crib = [a for a in inner.atoms if a.kind != "figure"]
        if crib:
            self.notes.append((before, render_atoms(crib)))
        self.atoms.extend(shown)


def table_md(table: Table, refs: References | None = None) -> tuple[str, float]:
    rows = [[inline_md(cell, refs).replace("|", r"\vert ") for cell in row] for row in table.rows]
    if not rows:
        return "", 0
    cols = max(len(r) for r in rows)
    rows = [r + [""] * (cols - len(r)) for r in rows]
    if not table.header:
        rows.insert(0, [""] * cols)
    size = lambda cell: round(visible_length(cell) * (1.4 if "$" in cell and " " not in cell.split("$")[0] else 1))
    widths = [max(size(r[c]) for r in rows) + 2 for c in range(cols)]
    # Pandoc turns the dashes into column widths once a row passes 72 characters.
    rule = ["-" * max(3, w) for w in widths]
    line = lambda cells: "| " + " | ".join(cells) + " |"
    lines = 0.8 + sum(1.9 if any(r"\frac" in c for c in r) else 1.25 for r in rows)
    if sum(widths) > LINE_CHARS:
        scale = LINE_CHARS / sum(widths)
        lines += sum(
            max(0, max(-(-size(c) // max(1, int(w * scale))) for c, w in zip(r, widths)) - 1)
            for r in rows
        )
    return "\n".join([line(rows[0]), line(rule), *map(line, rows[1:])]), lines


# --------------------------------------------------------------------------
# Rendering and page breaks


def render_atoms(atoms: list[Atom]) -> str:
    """Markdown for one slide. List items opened on an earlier slide are dedented."""
    opened: set[int] = set()
    out = ""
    previous: Atom | None = None
    for atom in atoms:
        body = atom.display.md() if atom.display else atom.md
        if atom.marker:
            opened.add(atom.path[-1])
        depth = sum(1 for i in atom.path if i in opened)
        if atom.marker:
            body = atom.marker.ljust(3) + " " + body
            depth -= 1
        pad = "    " * depth
        body = "\n".join(pad + ln if ln.strip() else ln for ln in body.splitlines())
        if atom.marker and depth >= 0:
            inner = pad + "    "
            first, *rest = body.splitlines()
            body = "\n".join([first, *(inner + ln.strip() for ln in rest)])
        # A numbered list after a bulleted one needs a gap to start a new list.
        tight = (
            previous is not None
            and atom.marker
            and previous.kind == "text"
            and previous.path
            and not (len(previous.path) == len(atom.path) and (previous.marker == "*") != (atom.marker == "*"))
        )
        out += body if previous is None else ("\n" if tight else "\n\n") + body
        previous = atom
    for atom in atoms:
        for note in atom.footnotes:
            out += f"\n\n{note}"
    return out


def _break_cost(before: Atom, after: Atom) -> float:
    """How awkward it is to turn the page between two atoms."""
    cost = 0.0
    if after.kind == "math" and before.kind == "text":
        cost += 8
    elif not after.marker and after.path and after.path == before.path:
        cost += 3
    elif after.kind == "text" and before.kind == "math" and not after.marker:
        cost += 3
    if len(after.path) > 1:
        cost += 1.5
    if after.marker and len(after.path) > len(before.path) and before.path:
        cost += 3
    if before.kind == "text" and before.md.rstrip("* ").endswith((":", "following table.")):
        cost += 4
    if before.kind == "text" and before.md.startswith("**") and len(before.md) < 40:
        cost += 8  # a run-in heading such as "Question"
    if after.kind == "table":
        cost += 2
    return cost


def paginate(
    atoms: list[Atom], budget: float = SLIDE_LINES, steps: set[int] | None = None
) -> list[list[Atom]]:
    """Fewest slides that fit, then the kindest breaks, then even slides.

    For an overlay sequence, `steps` holds the atom counts at which a step ends.
    """
    split = _split_long_displays(atoms, budget)
    if len(split) != len(atoms):
        atoms, steps = split, None
    n = len(atoms)
    if n == 0:
        return []
    best: list[tuple[float, int]] = [(0.0, 0)] + [(float("inf"), 0)] * n
    for end in range(1, n + 1):
        height = 0.0
        for start in range(end - 1, -1, -1):
            height += atoms[start].lines
            over = height - budget
            if over > 0 and end - start > 1:
                break
            cost = best[start][0] + 12 + 6 * (height / budget) ** 2
            if start:
                if steps:
                    cost += 0 if start in steps else 50
                else:
                    cost += _break_cost(atoms[start - 1], atoms[start])
            if cost < best[end][0]:
                best[end] = (cost, start)
    pages: list[list[Atom]] = []
    end = n
    while end:
        start = best[end][1]
        pages.insert(0, atoms[start:end])
        end = start
    return pages


def _split_long_displays(atoms: list[Atom], budget: float) -> list[Atom]:
    out: list[Atom] = []
    for i, atom in enumerate(atoms):
        display = atom.display
        # A derivation shares its first slide with the line that introduces it.
        room = budget - (atoms[i - 1].lines if i and atoms[i - 1].kind == "text" else 0)
        if not display or not display.aligned or atom.lines <= room:
            out.append(atom)
            continue
        for rows in _row_pages(display.rows, room - 1.2):
            part = replace(display, rows=rows)
            out.append(replace(atom, display=part, lines=part.lines(), marker=""))
    return out


def _row_pages(rows: list[str], budget: float) -> list[list[str]]:
    """Break a long derivation, repeating the left side and last line reached."""
    left = rows[0].split("&")[0]
    pages: list[list[str]] = [[]]
    height = 0.0
    for i, row in enumerate(rows):
        if pages[-1] and height + _row_height(row) + 0.35 > budget:
            again = left + "&" + rows[i - 1].split("&", 1)[-1]
            pages.append([again])
            height = _row_height(again) + 0.35
        pages[-1].append(row)
        height += _row_height(row) + 0.35
    return pages


# --------------------------------------------------------------------------
# Foils


def collect(blocks: list[Block], refs: References) -> list[SlideFoil]:
    foils: list[SlideFoil] = []
    for block in blocks:
        if _is_foil_heading(block):
            title = inline_md([r for r in block.runs if not isinstance(r, Command)], refs)
            foils.append(SlideFoil(len(foils) + 1, title, [], [], block.from_note))
        elif foils:
            foils[-1].blocks.append(block)
    for foil in foils:
        builder = AtomBuilder(refs, foil.index)
        builder.blocks(foil.blocks)
        foil.atoms, foil.notes = builder.atoms, builder.notes
    # The bibliography foil is LaMD's \references.
    return [f for f in foils if not any(r"\bibtex" in _raw(b) for b in f.blocks)]


def _raw(block: Block) -> str:
    return plain_text(block.runs) if isinstance(block, Paragraph) else ""


def _key(foil: SlideFoil) -> list[str]:
    keys: list[str] = []
    for atom in foil.atoms:
        keys.extend(atom.display.rows if atom.display else [atom.md])
    return keys


def overlay_groups(foils: list[SlideFoil]) -> list[list[SlideFoil]]:
    """Consecutive foils where each repeats the last and adds a step."""
    groups: list[list[SlideFoil]] = []
    for foil in foils:
        if groups:
            last = groups[-1][-1]
            old, new = _key(last), _key(foil)
            if last.title == foil.title and old and new[: len(old)] == old:
                groups[-1].append(foil)
                continue
        groups.append([foil])
    return groups


def _reached(page: list[Atom], shown: set[str]) -> list[Atom]:
    out: list[Atom] = []
    for atom in page:
        if atom.display and atom.display.aligned:
            rows = [r for i, r in enumerate(atom.display.rows) if r in shown or i == 0]
            fresh = [r for r in rows[1:]] or [r for r in rows if r in shown]
            if fresh:
                out.append(replace(atom, display=replace(atom.display, rows=rows)))
        elif (atom.display.rows[0] if atom.display else atom.md) in shown:
            out.append(atom)
    return out


def group_to_slides(group: list[SlideFoil]) -> list[tuple[int, str]]:
    """(foil index, slide markdown) pairs for one foil or one overlay sequence."""
    final = group[-1]
    if len(group) > 1:
        pages = paginate(final.atoms, steps={len(f.atoms) for f in group})
    else:
        pages = paginate(final.atoms)
    slides: list[tuple[int, str]] = []
    if len(group) == 1:
        done = 0
        for j, page in enumerate(pages):
            last = j == len(pages) - 1
            upto = done + len(page)
            cribs = [md for at, md in final.notes if done < at <= upto or (at <= done == 0) or (last and at > upto)]
            slides.append((final.index, slide_md(final.title, page, j > 0, cribs)))
            done = upto
        if not pages:
            slides.append((final.index, slide_md(final.title, [], False, [md for _, md in final.notes])))
        return slides
    for foil in group:
        shown = set(_key(foil))
        steps = [_reached(p, shown) for p in pages]
        current = max(i for i, s in enumerate(steps) if s)
        slides.append(
            (foil.index, slide_md(foil.title, steps[current], current > 0, [md for _, md in foil.notes]))
        )
    return slides


def slide_md(title: str, atoms: list[Atom], continued: bool, notes: list[str]) -> str:
    parts = [f"\\newslide{{{title}{' (continued)' if continued else ''}}}"]
    if atoms:
        parts.append(f"\\slides{{{render_atoms(atoms)}\n}}")
    for note in notes:
        parts.append(f"\\speakernotes{{{note}\n}}")
    return "\n\n".join(parts)


@dataclass
class ConvertedGroup:
    foils: list[SlideFoil]
    slides: list[str]


def convert(blocks: list[Block]) -> list[ConvertedGroup]:
    refs = References.from_blocks(blocks)
    out: list[ConvertedGroup] = []
    for group in overlay_groups(collect(blocks, refs)):
        out.append(ConvertedGroup(group, [md for _, md in group_to_slides(group)]))
    return out
