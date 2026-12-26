# NPA LyX → LaTeX → LaMD conversion

Canonical sources are `lectureNotes.lyx` and `lectureSlides.lyx`. Notes and
slides are converted independently so the FoilTeX A4 deck is not reconstructed
by summarising the notes.

## Pipeline

1. Parse LyX 1.4 (`lyx14.py`) into a document tree.
2. Render the EPS figures to `slides/diagrams/npa/` (`figures.py`; needs
   Ghostscript and Pillow). Only missing PNGs are drawn unless you pass `--figures`.
   Panels that shared a float are joined into one `a-with-b.png`.
3. Emit inspectable LaTeX to `build/conversion/notes.tex` and `slides.tex`.
4. Convert the notes LaTeX to LaMD (`emit_lamd.py`), and the slides straight
   from the parsed LyX tree (`emit_slides.py`), under `snippets/_npa/generated/`.
5. Rewrite `_lamd/{lecture}.md` to include the generated notes and slides.
6. Write `build/conversion/fidelity.md`. Besides the overall counts, every foil is
   compared with its slides: tables, figures, captions, equations, and wording.
   Blank slides, empty bullets, and leftover LaTeX also fail the run.

A foil becomes as many slides as it needs. `emit_slides.py` estimates the height
of each paragraph, equation, figure, and table, and breaks where it reads best.
Foils that build up a derivation keep one slide per step. Figure, table, and
equation numbers are those printed in 2006.

Seventeen foils sit inside LyX notes, so they are missing from the 2006 PDF:
"Take Limits", the $M/M/1$ occupancy steps, and the derivation of Little's
formula. They are the worked answers, and are kept in the slides.

The 2006 FoilTeX deck is US Letter portrait (612x792), 20pt; Beamer PDFs from
LaMD are a separate landscape reconstruction.

```bash
python3 scripts/convert/run.py
python3 scripts/convert/test_convert.py
```

To rebuild the **portrait FoilTeX** PDF (not Beamer), after `run.py` or on its
own:

```bash
python3 scripts/convert/compile_foils.py
```

That fetches CTAN FoilTeX into gitignored `build/texmf/` (the class is not in
TeX Live) and writes `build/conversion/slides.pdf`. MediaBox should be
612x792, matching `lectureSlides.pdf`.

PDF reconstruction via LaMD (notes article + Beamer slides) is a separate check.
After `maketalk --format notes --to pdf` and `maketalk --format slides --to pdf`:

```bash
python3 scripts/compare_pdfs.py
```

That compares `_notes/*.notes.pdf` and `slides/*.slides.pdf` (copied to
`build/pdf/`) against `lectureNotesLecturer.pdf` and `lectureSlides.pdf`.
Page counts are diagnostics; the pass is heading recall and token overlap, with
no slide blank or running off the page.

Handwritten material in `snippets/_npa/includes/` is not used by the generated
lecture files. Keep it until the conversion is trusted; do not promote generated
snippets into `lawrennd/snippets` yet.

MATLAB examples in the archive are rewritten as Python only where they already
were; this converter preserves mathematics and figures, not the ns-2 labs.
