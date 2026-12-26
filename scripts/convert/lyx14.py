"""Parse LyX 1.4 (format 245) into a block tree.

The tree is the source of truth for the later LaTeX and LaMD emitters.
Unknown insets are kept as raw text so conversion cannot silently drop them.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterator


HEADING_LAYOUTS = {
    "Title",
    "Author",
    "Date",
    "Chapter",
    "Chapter*",
    "Section",
    "Section*",
    "Subsection",
    "Subsection*",
    "Subsubsection",
    "Subsubsection*",
    "Paragraph",
    "Paragraph*",
    "Foilhead",
    "ShortFoilhead",
    "Left Header",
    "Right Header",
    "Right Footer",
    "My Logo",
}

LIST_LAYOUTS = {"Enumerate", "Itemize", "Description"}


@dataclass
class TextRun:
    text: str
    emph: bool = False
    bold: bool = False


@dataclass
class Formula:
    tex: str


@dataclass
class Command:
    raw: str


@dataclass
class Graphics:
    filename: str
    width: str | None = None


@dataclass
class Unhandled:
    kind: str
    text: str


Run = TextRun | Formula | Command | Graphics | Unhandled


@dataclass
class Paragraph:
    layout: str
    runs: list[Run] = field(default_factory=list)
    nested: list["Block"] = field(default_factory=list)


@dataclass
class Heading:
    layout: str
    runs: list[Run] = field(default_factory=list)
    # Lifted out of a LyX Note, so absent from the 2006 student PDF.
    from_note: bool = False


@dataclass
class Figure:
    filename: str
    width: str | None
    caption: list[Run]
    label: str | None = None
    # Further images in the same float (side-by-side panels).
    more: list[Graphics] = field(default_factory=list)

    @property
    def panels(self) -> list[Graphics]:
        first = [Graphics(filename=self.filename, width=self.width)] if self.filename else []
        return first + self.more


@dataclass
class Table:
    rows: list[list[list[Run]]]
    caption: list[Run] = field(default_factory=list)
    label: str | None = None
    header: bool = True


@dataclass
class Answer:
    blocks: list["Block"]
    vspace: str = "0"


@dataclass
class Note:
    blocks: list["Block"]


@dataclass
class Footnote:
    blocks: list["Block"]
    # Number of runs that precede the mark in the enclosing paragraph.
    at_run: int | None = None


Block = Paragraph | Heading | Figure | Table | Answer | Note | Footnote | Formula


@dataclass
class Document:
    path: str
    textclass: str
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)


class Cursor:
    def __init__(self, lines: list[str]):
        self.lines = lines
        self.i = 0

    def peek(self) -> str | None:
        if self.i >= len(self.lines):
            return None
        return self.lines[self.i]

    def next(self) -> str | None:
        line = self.peek()
        if line is not None:
            self.i += 1
        return line

    def skip_blank(self) -> None:
        while self.peek() == "":
            self.next()


def _join_lyx_text(parts: list[str]) -> str:
    """Reassemble LyX's 80-column wraps without inserting mid-word spaces."""
    out = ""
    for part in parts:
        if not out:
            out = part
            continue
        if part.startswith((" ", "\t")):
            out += part
        elif out.endswith("-") and part[:1].islower():
            out = out[:-1] + part
        elif out.endswith((" ", "\t")):
            out += part
        elif part[:1].isalnum() and out[-1:].isalnum():
            out += part
        else:
            out += " " + part
    return out


# LyX 1.4 writes an accented letter as "Sim\\i \\'{e}", then breaks the line.
_LYX_ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303"}


_ACCENT_RE = re.compile(r"\\i\s+\\(['`^\"~])\{([A-Za-z])\}\s?")


def _decode_accents(line: str) -> str:
    return _ACCENT_RE.sub(
        lambda m: unicodedata.normalize("NFC", m.group(2) + _LYX_ACCENTS[m.group(1)]), line
    )


def _apply_inset_space(text: str) -> str:
    return text.replace("InsetSpace ~", "~").replace("InsetSpace~", "~")


def parse_file(path: str | Path) -> Document:
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    lines = text.splitlines()
    cur = Cursor(lines)
    textclass = "unknown"
    while cur.peek() is not None:
        line = cur.next()
        if line.startswith("\\textclass "):
            textclass = line.split(" ", 1)[1].strip()
        if line == "\\begin_body":
            break
    warnings: list[str] = []
    blocks = parse_blocks(cur, warnings, stop=lambda s: s == "\\end_body")
    blocks = promote_structural_headings(blocks)
    return Document(path=str(path), textclass=textclass, blocks=blocks, warnings=warnings)


STRUCTURAL_HEADINGS = {
    "Chapter",
    "Chapter*",
    "Section",
    "Section*",
    "Subsection",
    "Subsection*",
    "Subsubsection",
    "Subsubsection*",
    "Paragraph",
    "Paragraph*",
    "Foilhead",
    "ShortFoilhead",
}

FOIL_HEADINGS = {"Foilhead", "ShortFoilhead"}


def _is_foil_heading(block: Block) -> bool:
    return isinstance(block, Heading) and block.layout in FOIL_HEADINGS


def _split_at_foilheads(blocks: list[Block]) -> tuple[list[Block], list[Block]]:
    """Keep the preamble; lift overlay foilheads together with their bodies."""
    for i, block in enumerate(blocks):
        if _is_foil_heading(block):
            return blocks[:i], blocks[i:]
    return blocks, []


def promote_structural_headings(blocks: list[Block]) -> list[Block]:
    """Pull chapter/section/foil heads out of notes and unclosed \\begin_deeper nests.

    Overlay sequences live inside LyX Note insets as repeated ShortFoilhead
    layouts. Lift each foilhead *and* the blocks that follow it, otherwise the
    titles become empty pages and every overlay step piles onto the first foil.
    """
    out: list[Block] = []
    for block in blocks:
        if isinstance(block, Paragraph):
            nested = promote_structural_headings(block.nested)
            preamble, lifted = _split_at_foilheads(nested)
            kept: list[Block] = []
            promoted: list[Block] = []
            for child in preamble:
                if isinstance(child, Heading) and child.layout in STRUCTURAL_HEADINGS:
                    title = plain_text(child.runs).strip().lower()
                    # LyX "Answer" subheads sit inside enumerate items; lifting
                    # them splits one numbered list into several and loses the
                    # \\answer{ opener that follows the question text.
                    if title == "answer":
                        kept.append(child)
                    else:
                        promoted.append(child)
                else:
                    kept.append(child)
            block.nested = kept
            out.append(block)
            out.extend(promoted)
            out.extend(lifted)
        elif isinstance(block, (Answer, Note, Footnote)):
            inner = promote_structural_headings(block.blocks)
            kept, lifted = _split_at_foilheads(inner)
            if isinstance(block, Note):
                for child in lifted:
                    if _is_foil_heading(child):
                        child.from_note = True
            block.blocks = kept
            out.append(block)
            out.extend(lifted)
        else:
            out.append(block)
    return out


def parse_blocks(cur: Cursor, warnings: list[str], stop) -> list[Block]:
    blocks: list[Block] = []
    ancestor_ends = {"\\end_inset", "\\end_body", "\\end_deeper"}
    while cur.peek() is not None:
        line = cur.peek()
        if line is None or stop(line):
            if line is not None and stop(line) and line.startswith("\\end_"):
                cur.next()
            break
        if line in ancestor_ends and not stop(line):
            # Unclosed deeper/layout inside an inset: leave the end token
            # for the ancestor so later chapters are not swallowed.
            break
        if line.startswith("\\begin_layout "):
            layout = line[len("\\begin_layout ") :]
            cur.next()
            runs, nested = parse_layout_body(cur, warnings)
            if layout in HEADING_LAYOUTS:
                blocks.append(Heading(layout=layout, runs=runs))
                if nested:
                    blocks.extend(nested)
            else:
                blocks.append(Paragraph(layout=layout, runs=runs, nested=nested))
        elif line == "\\begin_deeper":
            cur.next()
            nested = parse_blocks(cur, warnings, stop=lambda s: s == "\\end_deeper")
            if blocks and isinstance(blocks[-1], Paragraph):
                blocks[-1].nested.extend(nested)
            else:
                blocks.extend(nested)
        elif line.startswith("\\begin_inset "):
            inset = parse_inset(cur, warnings)
            blocks.extend(_blocks_from_inset(inset, warnings))
        else:
            cur.next()
    return blocks


def parse_layout_body(cur: Cursor, warnings: list[str]) -> tuple[list[Run], list[Block]]:
    text_parts: list[str] = []
    runs: list[Run] = []
    nested: list[Block] = []
    emph = False
    bold = False

    def flush_text() -> None:
        nonlocal text_parts
        if not text_parts:
            return
        text = _apply_inset_space(_join_lyx_text(text_parts))
        text_parts = []
        if text:
            runs.append(TextRun(text=text, emph=emph, bold=bold))

    while cur.peek() is not None:
        line = cur.peek()
        if line == "\\end_layout":
            cur.next()
            break
        if line in {"\\end_deeper", "\\end_inset", "\\end_body", "\\end_document"}:
            break
        if line is not None and line.startswith("\\begin_layout "):
            break
        if line == "\\begin_deeper":
            flush_text()
            cur.next()
            nested.extend(parse_blocks(cur, warnings, stop=lambda s: s == "\\end_deeper"))
            continue
        if line is not None and line.startswith("\\begin_inset "):
            flush_text()
            inset = parse_inset(cur, warnings)
            extra = _runs_from_inset(inset, warnings)
            if extra:
                runs.extend(extra)
            else:
                if isinstance(inset, Footnote):
                    inset.at_run = len(runs)
                nested.extend(_blocks_from_inset(inset, warnings))
            continue
        cur.next()
        if line is None:
            break
        line = _decode_accents(line)
        stripped = line.strip()
        if stripped == "\\emph on":
            flush_text()
            emph = True
            continue
        if stripped == "\\emph default":
            flush_text()
            emph = False
            continue
        if stripped == "\\series bold":
            flush_text()
            bold = True
            continue
        if stripped == "\\series default":
            flush_text()
            bold = False
            continue
        if stripped.startswith("\\family ") or stripped.startswith("\\shape "):
            continue
        if stripped.startswith("\\size ") or stripped.startswith("\\align "):
            continue
        if stripped.startswith("\\bar ") or stripped.startswith("\\noun "):
            continue
        if stripped.startswith("\\color "):
            continue
        if stripped == "\\noindent":
            continue
        if stripped.startswith("\\start_of_appendix"):
            continue
        if stripped.startswith("\\"):
            if stripped.startswith("\\backslash"):
                text_parts.append("\\")
            elif stripped.startswith("\\InsetSpace"):
                text_parts.append("~")
            elif stripped in {"\\hfill", "\\hfill{}"}:
                text_parts.append(" ")
            elif stripped.startswith("\\newline"):
                text_parts.append("\n")
            else:
                warnings.append(f"layout command kept as text: {stripped}")
                text_parts.append(stripped)
            continue
        text_parts.append(line)
    flush_text()
    return runs, nested


def parse_inset(cur: Cursor, warnings: list[str]):
    header = cur.next() or ""
    kind = header[len("\\begin_inset ") :]
    if kind.startswith("Formula"):
        rest = kind[len("Formula") :].lstrip()
        body_lines: list[str] = []
        if rest:
            body_lines.append(rest)
        while cur.peek() is not None and cur.peek() != "\\end_inset":
            body_lines.append(cur.next() or "")
        if cur.peek() == "\\end_inset":
            cur.next()
        tex = "\n".join(body_lines).strip()
        return Formula(tex=tex)
    if kind.startswith("LatexCommand "):
        raw = kind[len("LatexCommand ") :].strip()
        while cur.peek() is not None and cur.peek() != "\\end_inset":
            extra = cur.next() or ""
            if extra.strip():
                raw += extra.strip()
        if cur.peek() == "\\end_inset":
            cur.next()
        return Command(raw=raw)
    if kind.startswith("Graphics"):
        filename = ""
        width = None
        while cur.peek() is not None and cur.peek() != "\\end_inset":
            line = cur.next() or ""
            s = line.strip()
            if s.startswith("filename "):
                filename = s.split(" ", 1)[1].strip()
            elif s.startswith("width "):
                width = s.split(" ", 1)[1].strip()
        if cur.peek() == "\\end_inset":
            cur.next()
        return Graphics(filename=filename, width=width)
    if kind.startswith("ERT"):
        return _parse_ert(cur, warnings)
    if kind.startswith("Float "):
        return _parse_float(cur, kind, warnings)
    if kind.startswith("Tabular"):
        return _parse_tabular(cur, warnings)
    if kind.startswith("Note "):
        inner = _parse_inset_blocks(cur, warnings)
        return Note(blocks=inner)
    if kind.startswith("Foot"):
        inner = _parse_inset_blocks(cur, warnings)
        return Footnote(blocks=inner)
    if kind.startswith("Box "):
        return _parse_inset_blocks(cur, warnings)
    if kind.startswith("Text"):
        return _parse_inset_blocks(cur, warnings)
    if kind.startswith("Caption"):
        return _parse_inset_blocks(cur, warnings)
    # Skip the rest of an unknown inset but keep its text.
    raw_lines: list[str] = []
    depth = 1
    while cur.peek() is not None and depth:
        line = cur.next() or ""
        if line.startswith("\\begin_inset "):
            depth += 1
        if line == "\\end_inset":
            depth -= 1
            if depth == 0:
                break
        raw_lines.append(line)
    warnings.append(f"unhandled inset: {kind.split()[0]}")
    return Unhandled(kind=kind, text="\n".join(raw_lines))


def _parse_inset_blocks(cur: Cursor, warnings: list[str]) -> list[Block]:
    # Consume status / collapsed lines then nested layouts.
    while cur.peek() is not None and not cur.peek().startswith("\\begin_") and cur.peek() != "\\end_inset":
        cur.next()
    blocks = parse_blocks(cur, warnings, stop=lambda s: s == "\\end_inset")
    return blocks


def _parse_ert(cur: Cursor, warnings: list[str]) -> Command:
    while cur.peek() is not None and not cur.peek().startswith("\\begin_layout") and cur.peek() != "\\end_inset":
        cur.next()
    chunks: list[str] = []
    while cur.peek() is not None and cur.peek() != "\\end_inset":
        line = cur.next() or ""
        if line.startswith("\\begin_layout "):
            continue
        if line == "\\end_layout":
            continue
        if line.strip() == "\\backslash":
            nxt = cur.peek()
            if nxt is None:
                chunks.append("\\")
            else:
                cur.next()
                chunks.append("\\" + (nxt or "").lstrip())
            continue
        chunks.append(line)
    if cur.peek() == "\\end_inset":
        cur.next()
    return Command(raw="".join(chunks).strip())


def _is_answer_marker(run: Run) -> bool:
    """ERT \\answer{ / }{n} pairs that only hid a caption from the student handout."""
    return isinstance(run, Command) and bool(
        re.fullmatch(r"\\answer\{|\\?\}\{\d+\}", run.raw.strip())
    )


def _parse_float(cur: Cursor, kind: str, warnings: list[str]) -> Figure | Table:
    """A float holds images or a tabular, plus a caption and usually a label.

    LyX nests the tabular inside an aligned paragraph and puts side-by-side
    panels in one paragraph, so walk the whole inset rather than its top level.
    """
    images: list[Graphics] = []
    tables: list[Table] = []
    caption: list[Run] = []
    label: str | None = None

    def visit(blocks: list[Block]) -> None:
        nonlocal label
        for block in blocks:
            if isinstance(block, Table):
                tables.append(block)
            elif isinstance(block, Figure):
                images.extend(block.panels)
                caption.extend(block.caption)
                label = label or block.label
            elif isinstance(block, Paragraph):
                for run in block.runs:
                    if isinstance(run, Graphics):
                        images.append(run)
                    elif isinstance(run, Command) and run.raw.startswith("\\label"):
                        label = run.raw[len("\\label") :].strip().strip("{}")
                    elif not _is_answer_marker(run):
                        caption.append(run)
                visit(block.nested)
            elif isinstance(block, (Answer, Note, Footnote)):
                visit(block.blocks)

    visit(_parse_inset_blocks(cur, warnings))
    if not plain_text(caption).strip():
        caption = []
    if tables and not images:
        if len(tables) > 1:
            warnings.append(f"float with {len(tables)} tables: only the first is kept")
        return replace(tables[0], caption=caption, label=label)
    if not images and "table" in kind.lower():
        warnings.append("table float without a tabular")
    first = images[0] if images else Graphics(filename="")
    return Figure(
        filename=first.filename,
        width=first.width,
        caption=caption,
        label=label,
        more=images[1:],
    )


def _parse_tabular(cur: Cursor, warnings: list[str]) -> Table:
    rows: list[list[list[Run]]] = []
    ruled: list[bool] = []  # row starts below a rule
    header = False
    while cur.peek() is not None and cur.peek() != "\\end_inset":
        line = cur.peek() or ""
        if line.startswith("\\begin_inset Text"):
            inner = parse_inset(cur, warnings)
            cell_runs: list[Run] = []
            for block in inner if isinstance(inner, list) else [inner]:
                if isinstance(block, (Paragraph, Heading)):
                    cell_runs.extend(block.runs)
            if not rows:
                rows.append([])
                ruled.append(True)
            rows[-1].append(cell_runs)
            continue
        cur.next()
        if line.startswith("<row"):
            rows.append([])
            ruled.append('topline="true"' in line)
            header = header or "line=\"true\"" in line
    if cur.peek() == "\\end_inset":
        cur.next()
    keep = [i for i, row in enumerate(rows) if row]
    return Table(
        rows=_join_wrapped_rows([rows[i] for i in keep], [ruled[i] for i in keep]),
        header=header,
    )


def _join_wrapped_rows(rows: list[list[list[Run]]], ruled: list[bool]) -> list[list[list[Run]]]:
    """Join a cell wrapped by hand over two rows ("Joint" / "Probability").

    Only when the table rules off its rows; most tables have no rules at all.
    """
    if sum(ruled) < 3 or all(ruled):
        return rows
    out: list[list[list[Run]]] = []
    for row, starts in zip(rows, ruled):
        if starts or not out or len(row) != len(out[-1]):
            out.append(row)
            continue
        for cell, extra in zip(out[-1], row):
            if cell and extra:
                cell.append(TextRun(text=" "))
            cell.extend(extra)
    return out


def _runs_from_inset(inset, warnings: list[str]) -> list[Run]:
    if isinstance(inset, (Formula, Command, Graphics, Unhandled, TextRun)):
        return [inset]
    return []


def _blocks_from_inset(inset, warnings: list[str]) -> list[Block]:
    if isinstance(inset, list):
        return list(inset)
    if isinstance(inset, (Figure, Table, Note, Footnote, Answer, Formula)):
        return [inset]
    if isinstance(inset, Paragraph):
        return [inset]
    if isinstance(inset, Heading):
        return [inset]
    if isinstance(inset, Unhandled):
        return [Paragraph(layout="Standard", runs=[inset])]
    if isinstance(inset, (Command, Graphics, TextRun)):
        return [Paragraph(layout="Standard", runs=[inset])]
    return []


def iter_runs(blocks: list[Block]) -> Iterator[Run]:
    for block in blocks:
        if isinstance(block, (Paragraph, Heading)):
            yield from block.runs
            if isinstance(block, Paragraph):
                yield from iter_runs(block.nested)
        elif isinstance(block, Figure):
            yield from block.panels
            yield from block.caption
        elif isinstance(block, Table):
            yield from block.caption
            for row in block.rows:
                for cell in row:
                    yield from cell
        elif isinstance(block, (Answer, Note, Footnote)):
            yield from iter_runs(block.blocks)
        elif isinstance(block, Formula):
            yield block


def plain_text(runs: list[Run]) -> str:
    parts: list[str] = []
    for run in runs:
        if isinstance(run, TextRun):
            parts.append(run.text)
        elif isinstance(run, Formula):
            parts.append(run.tex)
        elif isinstance(run, Command):
            parts.append(run.raw)
        elif isinstance(run, Graphics):
            parts.append(run.filename)
        elif isinstance(run, Unhandled):
            parts.append(run.text)
    return " ".join(p for p in parts if p)


def _text_paragraph(text: str) -> Paragraph:
    return Paragraph(layout="Standard", runs=[TextRun(text=text)])


def _lower_answer_opener(block: Block) -> None:
    """Move an \\answer{ that ends an item's text down to the level of its close.

    Otherwise the answer finds no close among its siblings, swallows the rest of
    the document, and loses the item's own nested paragraphs.
    """
    if not isinstance(block, Paragraph) or not block.nested:
        return
    at = next(
        (i for i, r in enumerate(block.runs) if isinstance(r, Command) and r.raw.startswith(r"\answer{")),
        None,
    )
    if at is None or any(_parse_answer_close(Paragraph("Standard", [r])) for r in block.runs[at:]):
        return
    if any(_parse_answer_close(b) for b in block.nested):
        block.nested.insert(0, Paragraph("Standard", block.runs[at:]))
        del block.runs[at:]


def group_answers(blocks: list[Block]) -> list[Block]:
    """Turn split ERT \\answer{ ... }{n} pairs into Answer blocks.

    The open and close often share a LyX paragraph with the answer body, so
    leftover text on those paragraphs is kept as inner content. Recurse into
    Note insets: slide stickies wrap several of the worked solutions.
    """
    out: list[Block] = []
    i = 0
    while i < len(blocks):
        block = blocks[i]
        _lower_answer_opener(block)
        parsed = _parse_answer_paragraph(block)
        if parsed is not None:
            kind, prefix, body, vspace, leftover = parsed
            if prefix.strip():
                out.append(_text_paragraph(prefix))
            if kind == "full":
                inner = [_text_paragraph(body)] if body.strip() else []
                if leftover.strip():
                    inner.append(_text_paragraph(leftover))
                out.append(Answer(blocks=group_answers(inner), vspace=vspace))
                i += 1
                continue
            inner = [_text_paragraph(body)] if body.strip() else []
            i += 1
            vspace = "0"
            while i < len(blocks):
                close = _parse_answer_close(blocks[i])
                if close is not None:
                    prefix, vspace = close
                    if prefix.strip():
                        inner.append(_text_paragraph(prefix))
                    i += 1
                    break
                if _is_foil_heading(blocks[i]):
                    break
                inner.append(blocks[i])
                i += 1
            out.append(Answer(blocks=group_answers(inner), vspace=vspace))
            continue
        if isinstance(block, Paragraph) and block.nested:
            block.nested = group_answers(block.nested)
        if isinstance(block, (Note, Answer, Footnote)):
            block.blocks = group_answers(block.blocks)
        out.append(block)
        i += 1
    return out


def _parse_answer_paragraph(block: Block) -> tuple[str, str, str, str, str] | None:
    """Return ('full'|'open', prefix, body, vspace, leftover) if this block opens \\answer.

    The opener is often a suffix of the question paragraph, not a line of its own.
    """
    if not isinstance(block, Paragraph):
        return None
    text = plain_text(block.runs).strip()
    idx = text.find("\\answer{")
    if idx < 0:
        return None
    prefix = text[:idx].strip()
    text = text[idx:]
    i = len("\\answer{")
    depth = 1
    for j, ch in enumerate(text[i:], i):
        if ch in "{}" and text[j - 1] == "\\" and text[j + 1 : j + 2] != "{":
            continue  # \\left\{ is a printed brace; "\}{4}" is LyX closing the answer
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                body = text[i:j]
                rest = text[j + 1 :].lstrip()
                m = re.match(r"^\{(\d+)\}\s*(.*)$", rest, re.S)
                if m:
                    return "full", prefix, body, m.group(1), m.group(2)
                return "open", prefix, body + ((" " + rest) if rest else ""), "0", ""
    return "open", prefix, text[i:], "0", ""


def _parse_answer_close(block: Block) -> tuple[str, str] | None:
    """Return (prefix, vspace) if this block closes a \\answer{ ... }{n} pair."""
    if not isinstance(block, Paragraph):
        return None
    text = plain_text(block.runs).strip()
    if text in {"}", r"\}"}:
        return "", "0"
    m = re.search(r"\\?\}[ \t]*\{(\d+)\}[ \t]*$", text)
    if not m:
        if text.startswith("}{") or text.startswith(r"\}{"):
            rest = text.split("{", 1)[1]
            return "", rest.rstrip("}").strip() or "0"
        return None
    return text[: m.start()].strip().rstrip("\\"), m.group(1)
