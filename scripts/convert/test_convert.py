"""Smoke tests for the LyX conversion pipeline."""

from __future__ import annotations

import re
from pathlib import Path

from lyx14 import Heading, parse_file
from mapping import lecture_for_chapter, lecture_for_foil

ROOT = Path(__file__).resolve().parents[2]


def test_parse_notes_chapters():
    doc = parse_file(ROOT / "lectureNotes.lyx")
    chapters = [
        b for b in doc.blocks if isinstance(b, Heading) and b.layout.startswith("Chapter")
    ]
    assert len(chapters) >= 13, len(chapters)


def test_parse_slides_foils():
    doc = parse_file(ROOT / "lectureSlides.lyx")
    foils = [
        b
        for b in doc.blocks
        if isinstance(b, Heading) and b.layout in {"ShortFoilhead", "Foilhead"}
    ]
    assert len(foils) == 243, len(foils)


def test_expand_answers():
    from emit_lamd import polish_notes

    raw = r"""
\notes{1. Nightclub. \answer{
  Waiting time $\bar{T}=1/2$. \}{0}}
"""
    out = polish_notes(raw)
    assert r"\answer{" in out, out
    assert r"\subsection{Answer}" not in out
    assert "Waiting time" in out
    bracketed = r"""
\notes{Question text.
  [0]
    Because $\rho=0.9$.
\}{0}
"""
    out2 = polish_notes(bracketed)
    assert r"\}{0}" not in out2, out2
    assert "Because" in out2


def test_mapping():
    assert lecture_for_chapter("Little's Formula") == "littles-formula"
    assert lecture_for_chapter(r"$M$/$G$/$1$ Queue") == "mg1"
    assert lecture_for_chapter("Automatic Repeat Request (ARQ) System.") == "mg1-arq"
    assert lecture_for_foil(1) == "course-info-practical"
    assert lecture_for_foil(94) == "littles-formula"
    assert lecture_for_foil(243) == "aloha"


_GROUPS = []


def _slides():
    """The converted deck, once per run."""
    import emit_slides

    if not _GROUPS:
        _GROUPS.extend(emit_slides.convert(parse_file(ROOT / "lectureSlides.lyx").blocks))
    return _GROUPS


def _foil(index: int) -> str:
    return "\n\n".join(
        next(g for g in _slides() if any(f.index == index for f in g.foils)).slides
    )


def test_every_foil_reaches_the_slides():
    from fidelity import compare_foils

    indices = [f.index for g in _slides() for f in g.foils]
    assert indices == list(range(1, 243)), indices  # foil 243 is \\references
    report = compare_foils(_slides())
    assert report.ok, report.markdown()


def test_foil_check_notices_losses():
    from copy import deepcopy
    from fidelity import foil_losses, slide_faults

    def damaged(index: int, old: str, new: str):
        group = deepcopy(next(g for g in _slides() if g.foils[0].index == index))
        assert any(old in s for s in group.slides), old
        group.slides = [s.replace(old, new) for s in group.slides]
        return group

    assert foil_losses(damaged(16, "423", ""))  # table cell
    assert foil_losses(damaged(33, "A Gaussian PDF representing", ""))  # caption
    assert foil_losses(damaged(139, r"k\geq m", ""))  # equation
    assert foil_losses(damaged(93, "rho_half_100_arrivals", ""))  # figure
    blank = damaged(16, "423", "")
    blank.slides.append("\\newslide{Examples (continued)}")
    assert "blank slide" in slide_faults(blank)


def test_tables_and_panels_survive():
    assert "| A | 423 | 1 | 215 |" in _foil(16)
    assert "Table 1: Average times" in _foil(16)
    # Rows the author wrapped by hand are joined.
    assert "| Joint Probability |" in _foil(17)
    for name in ("rho_half_100_arrivals", "rho_half_1000_arrivals", "rho_point95_100_arrivals"):
        assert name in _foil(93), name
    assert "littlesFormula" in _foil(99)


def test_erlang_loss_birth_rate():
    slide = _foil(139)
    assert r"\lambda & k=0,1,\dots,m-1" in slide
    assert "And death rate" in slide


def test_numbers_match_the_2006_deck():
    assert "Figure\u00a035 shows a simple five node network" in _foil(206)
    assert "Figure 38: Throughput for slotted ALOHA" in _foil(241)
    assert r"\qquad(4)" in _foil(77) and "the series in (4)" in _foil(78)
    assert r"\qquad(10)" in _foil(236)


def test_slide_markdown_structure():
    nested = _foil(11)
    assert "\n    *   **Virtual\u00a0Circuit\u00a0Routing** A fixed path" in nested
    assert "(a) Draw a state diagram" in _foil(146)
    assert "‘first in, first out’^1^ (FIFO)" in _foil(14)
    assert "Siméon Denis Poisson" in _foil(29)
    # One slide per step, each ending on the step just reached.
    steps = next(g for g in _slides() if g.foils[0].index == 81)
    assert len(steps.slides) == len(steps.foils) == 7
    assert r"\frac{\lambda}{\mu-\lambda}" in steps.slides[-1]
    text = "\n".join(s for g in _slides() for s in g.slides)
    # LaMD's PDF route turns 100% into a tenth of the width.
    widths = {int(w) for w in re.findall(r"\{(\d+)%\}\}", text)}
    assert widths and max(widths) < 100 and min(widths) >= 10, widths


def test_answer_opened_in_an_item_closes_there():
    from emit_tex import document_to_tex

    tex = document_to_tex(parse_file(ROOT / "lectureNotes.lyx"))
    littles = tex[tex.index("provide a graphical proof") : tex.index(r"\chapter{Other Markov Queues}")]
    assert "First we sketch two curves" in littles
    assert "littlesFormula" in littles
    assert littles.count(r"\begin{answer}") == littles.count(r"\end{answer}") == 2
    # Later chapters are no longer nested inside that answer.
    assert "\n\\section{Automatic Repeat Request" in tex


def test_notes_figures_and_arq():
    from emit_lamd import figure_lamd, polish_notes
    from run import split_mg1

    assert "{99%}" in figure_lamd("x.png", "1", "A caption", "cap:x")
    figure = r"\figure{\includepng{x}{80%}}{A caption}{cap:x}"
    assert polish_notes(f"\\notes{{Before}}\n\n{figure}").count("\\notes{" + figure + "}") == 1
    main, arq = split_mg1("Intro\n    \\section{Automatic Repeat Request (ARQ) System.}\n    Text\n")
    assert main == "Intro\n"
    assert arq.startswith("\\section{Automatic") and "\nText" in arq


def test_foils_preamble_is_portrait_letter():
    from emit_tex import document_to_tex

    doc = parse_file(ROOT / "lectureSlides.lyx")
    tex = document_to_tex(doc)
    assert r"\documentclass[20pt,letterpaper]{foils}" in tex
    assert r"\providecommand{\foilhead}[1]{\section{#1}}" not in tex
    assert r"\foilhead[-0.5in]{" in tex
    assert r"\leftheader{Neil Lawrence}" in tex
    assert r"\maketitle" in tex
    assert r"\item[Lab\]" not in tex
    assert "Lab~Classes" in tex
    body = tex.split(r"\begin{document}", 1)[-1]
    assert body.count(r"\foilhead[-0.5in]{") == 243
    assert r"\begin{tabular}{lll}" in tex
    assert not re.search(r"\\begin\{tabular\}\s*\n", tex)
    assert r"\foilhead[-0.5in]{Reading List \& Evaluation}" in tex
    assert r"Lectures 1 \& 2" in tex
    assert r"\tiny" in tex
    assert r"\tiny\normalsize" not in tex
    tiny_at = tex.find(r"\tiny")
    tab_at = tex.find(r"\begin{tabular}{lll}")
    norm_at = tex.find(r"\normalsize")
    assert 0 <= tiny_at < tab_at < norm_at
    assert r"\bibtex" not in tex
    assert r"\bibliographystyle{abbrvnat}" in tex
    assert r"\bibliography{lawrence,other,zbooks}" in tex
    assert r"height=0.45\textheight" in tex
    assert "residualServiceOverview.png" in tex
    assert r"\renewcommand{\bibsection}" in tex


def test_pdf_sanitize_strips_figure_chrome_and_math():
    from emit_lamd import notes_wrap, prepare_tex_body, strip_figure_chrome

    leftover = r"""
ARPANET was predecessor of the internet.
  [ht]
    \caption{The ARPANET in 1975.}
"""
    cleaned = strip_figure_chrome(leftover)
    assert r"\caption" not in cleaned
    assert "[ht]" not in cleaned
    assert "ARPANET was predecessor" in cleaned

    math = r"also see expectations written in the form $E\left\{ f\left(x\right)\right\} $."
    wrapped = notes_wrap(math)
    assert r"\left\lbrace" in wrapped
    assert r"\$E\left" not in wrapped

    cases = r"\mu_{k}=\left\{ {cc} k\mu & k=0 \\ m\mu & k>m\right."
    out = prepare_tex_body(cases)
    assert r"\begin{array}{cc}" in out
    assert r"\end{array}" in out
    # Do not rewrite \right) belonging to \left(k-1\right).
    balanced = r"\lambda P\left(k-1\right)=\mu P\left(k\right)"
    assert r"\end{array}" not in prepare_tex_body(balanced)

    from emit_lamd import fix_cases_arrays

    table = r"\begin{tabular}{lll}" + "\n  a & b & c \\\\\n\\end{tabular}"
    assert r"\begin{tabular}{lll}" in fix_cases_arrays(table)


def test_overlay_foilheads_keep_their_bodies():
    from emit_tex import document_to_tex
    from lyx14 import Heading, parse_file

    doc = parse_file(ROOT / "lectureSlides.lyx")
    blocks = doc.blocks
    titles = []
    for i, block in enumerate(blocks):
        if isinstance(block, Heading) and block.layout in {"ShortFoilhead", "Foilhead"}:
            titles.append((i, "".join(getattr(r, "text", "") for r in block.runs)))
    seq = [i for i, title in titles if title == "Average Number in System II"]
    assert len(seq) == 8, len(seq)
    for pos, block_i in enumerate(seq):
        nxt = titles[titles.index((block_i, "Average Number in System II")) + 1][0] if pos + 1 < len(seq) else None
        # Use the next heading of any kind as the end of this foil.
        end = len(blocks)
        for j, other in enumerate(blocks[block_i + 1 :], block_i + 1):
            if isinstance(other, Heading) and other.layout in {"ShortFoilhead", "Foilhead"}:
                end = j
                break
        body = blocks[block_i + 1 : end]
        assert body, f"overlay frame {pos} has no body"

    tex = document_to_tex(doc)
    chunks = tex.split(r"\foilhead[-0.5in]{Average Number in System II}")
    assert len(chunks) == 9, len(chunks)  # split yields preamble + 8 frames
    for i, chunk in enumerate(chunks[1:], 1):
        next_head = chunk.find(r"\foilhead[-0.5in]{")
        body = chunk if next_head < 0 else chunk[:next_head]
        assert r"\begin{eqnarray" in body or r"\left\langle k" in body, f"frame {i} empty: {body[:80]!r}"


def test_speaker_notes_and_answers():
    from emit_lamd import split_tex_units, units_to_notes
    from emit_tex import document_to_tex
    from lyx14 import group_answers, parse_file

    notes_md = units_to_notes(split_tex_units(document_to_tex(parse_file(ROOT / "lectureNotes.lyx"))))
    assert "Student exercise: summarise differences" in notes_md
    assert r"*Note.* Student exercise" not in notes_md
    exercise_at = notes_md.find("Student exercise")
    assert r"\speakernotes{" in notes_md[max(0, exercise_at - 40) : exercise_at]
    assert r"\answer{" in notes_md
    assert "You should match A with 2 and B with 1" in notes_md

    slides = parse_file(ROOT / "lectureSlides.lyx")
    tex = document_to_tex(slides)
    assert r"\newenvironment{lyxnote}{\setbox0\vbox\bgroup}{\egroup}" in tex
    assert r"\begin{lyxnote}" in tex
    chunk = _foil(50)
    assert r"\speakernotes{" in chunk
    assert "Firstly we define the number of arrivals" in chunk
    slides_body = re.sub(r"\\speakernotes\{.*?\n\}", "", chunk, flags=re.S)
    assert "Firstly we define the number of arrivals" not in slides_body

    nightclub = _foil(97)
    assert "waiting time is given by Little’s formula" in nightclub
    assert r"}{6}" not in nightclub

    vs = [b.vspace for b in _all_answers(group_answers(slides.blocks))]
    assert "6" in vs, vs


def _all_answers(blocks):
    from lyx14 import Answer, Footnote, Note, Paragraph

    out = []
    for b in blocks:
        if isinstance(b, Answer):
            out.append(b)
            out.extend(_all_answers(b.blocks))
        elif isinstance(b, Note):
            out.extend(_all_answers(b.blocks))
        elif isinstance(b, Paragraph) and b.nested:
            out.extend(_all_answers(b.nested))
        elif isinstance(b, Footnote):
            out.extend(_all_answers(b.blocks))
    return out


def test_escape_bare_ampersands():
    from emit_tex import escape_bare_ampersands

    body = "Reading List & Evaluation\n\\begin{tabular}{ll}\n  a & b \\\\\n\\end{tabular}\nnode 1 & 5"
    out = escape_bare_ampersands(body)
    assert r"Reading List \& Evaluation" in out
    assert r"  a & b \\" in out
    assert r"node 1 \& 5" in out


def test_poisson_answers_keep_aligned_math():
    from emit_lamd import (
        _answer_to_notes,
        itemize_to_md,
        polish_notes,
        wrap_alignments,
    )
    from lyx14 import Answer, Heading, Paragraph, group_answers, parse_file, plain_text

    aligned = (
        r"giving \begin{eqnarray*}" "\n"
        r"P\left(k=90|\lambda=11,t=15\right) & = & \frac{\left(11\times15\right)^{90}}{90!}"
        r"\exp\left(-\left(11\times15\right)\right)\\" "\n"
        r" & = & 5.5\times10^{-11}.\end{eqnarray*}"
    )
    slot = _answer_to_notes(aligned, "0")
    out = polish_notes(slot)
    assert r"\begin{aligned}" in out
    assert r"\begin{aligned}" + "\n\\end{aligned}" not in out
    assert r"5.5\times10^{-11}" in out
    assert out.count(r"\begin{aligned}") == slot.count(r"\begin{aligned}")

    eqn = "lhs & = & rhs \\\\\n & = & 1"
    wrapped = wrap_alignments(eqn)
    assert r"\begin{aligned}" in wrapped
    assert "| lhs |" not in wrapped

    table = "$d$ & 1 & 2 & 3 & 4 \\\\\n$P(d)$ & 0.20 & 0.27 & 0.25 & 0.28"
    md = wrap_alignments(table)
    assert "| $d$ |" in md

    item = (
        r"\item Q" "\n"
        r"\begin{eqnarray*}" "\n"
        r"a & = & b \\" "\n"
        r"\end{eqnarray*}" "\n"
    )
    md_item = itemize_to_md(r"\begin{enumerate}" + item + r"\end{enumerate}", "enumerate")
    assert r"\begin{eqnarray*}" in md_item
    assert r"a & = & b" in md_item

    doc = parse_file(ROOT / "lectureNotes.lyx")
    blocks = group_answers(doc.blocks)
    i = next(
        n
        for n, b in enumerate(blocks)
        if isinstance(b, Heading)
        and b.layout.startswith("Chapter")
        and "Poisson Processes" in "".join(getattr(r, "text", "") for r in b.runs)
    )
    j = next(
        n
        for n in range(i + 1, len(blocks))
        if isinstance(blocks[n], Heading) and blocks[n].layout.startswith("Chapter")
    )
    chunk = blocks[i:j]
    enumerates = [
        n
        for n, b in enumerate(chunk)
        if isinstance(b, Paragraph)
        and b.layout == "Enumerate"
        and any(
            key in plain_text(b.runs)
            for key in ("three queues", "Poisson Decomposition", "Interarrival times")
        )
    ]
    assert len(enumerates) == 3, enumerates
    between = chunk[enumerates[0] : enumerates[-1] + 1]
    assert not any(isinstance(b, Heading) for b in between), [
        type(b).__name__ for b in between
    ]
    inter = chunk[enumerates[-1]]
    assert any(isinstance(n, Answer) for n in inter.nested), [
        type(n).__name__ for n in inter.nested
    ]


def test_isolate_display_math_for_pandoc():
    from emit_lamd import isolate_display_math, prepare_tex_body

    jammed = r"as$$P\left(x\right)=1,$$so rather"
    out = isolate_display_math(jammed)
    assert "$$so" not in out
    assert out.count("$$") == 2
    assert "so rather" in out
    inline_then_display = r"variable $X$$$P\left(x\right)=1$$or"
    out2 = isolate_display_math(inline_then_display)
    assert "$X$" in out2
    assert out2.count("$$") == 2
    assert "P\\left(x\\right)=1" in out2
    body = r"We rewrite this as\[P\left(x\right)=1,\]so rather"
    prepped = prepare_tex_body(body)
    assert "$$so" not in prepped
    assert "so rather" in prepped
    assert "\n$$\n" in prepped


def test_empty_includegraphics_not_emitted():
    from emit_lamd import figure_lamd, strip_figure_chrome, units_to_notes, split_tex_units
    from emit_tex import include_graphics, emit_blocks
    from lyx14 import Figure, TextRun

    assert include_graphics("", None) == ""
    assert include_graphics("   ", None) == ""
    tex = emit_blocks(
        [Figure(filename="", width=None, caption=[TextRun(text="State diagram")], label=None)]
    )
    assert r"\includegraphics" not in tex
    assert "State diagram" in tex
    assert figure_lamd("", None, "caption", "") == "caption"
    leftover = r"\includegraphics[width=\linewidth,height=0.45\textheight,keepaspectratio]{}"
    assert leftover not in strip_figure_chrome(leftover)
    notes = units_to_notes(
        split_tex_units(
            r"\begin{answer}[0]" "\n"
            r"\includegraphics[width=\linewidth,height=0.45\textheight,keepaspectratio]{}"
            "\n"
            r"\end{answer}"
        )
    )
    assert r"\includegraphics" not in notes


def test_inject_ensuremath_skips_display_math():
    from emit_lamd import inject_ensuremath, prepare_tex_body

    display = r"$$\exp\left(-\lambda t\right)$$"
    assert inject_ensuremath(display) == display
    body = r"giving \begin{eqnarray*}" "\n" r"x & = & \exp\left(-\lambda t\right)" "\n" r"\end{eqnarray*}"
    out = prepare_tex_body(body)
    assert r"\ensuremath{\exp\left(}" not in out
    assert r"\exp\left(-\lambda t\right)" in out or r"\exp\left(-\ensuremath{\lambda} t\right)" in out


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"{name[5:].replace('_', ' ')} ok")
