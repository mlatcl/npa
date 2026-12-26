"""Rasterize the 2006 EPS figures for LaMD.

Several of the xfig EPS files declare a bounding box smaller than the drawing,
and others sit on a full page. Render past the declared box, then trim to ink.
Needs Ghostscript and Pillow.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "diagrams"
DEST = ROOT / "slides" / "diagrams" / "npa"
DPI = 200
MARGIN_PT = 36
PAD_PX = 12


def bounding_box(eps: Path) -> tuple[float, float, float, float]:
    text = eps.read_bytes().decode("latin-1")
    m = re.search(r"^%%BoundingBox:\s*(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)", text, re.M)
    if not m:
        return 0, 0, 612, 792
    return tuple(float(v) for v in m.groups())  # type: ignore[return-value]


def render_panel(eps: Path):
    """One EPS as a trimmed Pillow image."""
    from PIL import Image, ImageChops

    x0, y0, x1, y1 = bounding_box(eps)
    width, height = x1 - x0 + 2 * MARGIN_PT, y1 - y0 + 2 * MARGIN_PT
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "page.png"
        subprocess.run(
            [
                "gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dQUIET", "-sDEVICE=png16m",
                "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4", f"-r{DPI}",
                f"-dDEVICEWIDTHPOINTS={width:.0f}", f"-dDEVICEHEIGHTPOINTS={height:.0f}",
                "-dFIXEDMEDIA", f"-sOutputFile={png}",
                "-c", f"<</Install {{{MARGIN_PT - x0} {MARGIN_PT - y0} translate}}>> setpagedevice",
                "-f", str(eps),
            ],
            check=True,
        )
        page = Image.open(png).convert("RGB")
        page.load()
    ink = ImageChops.difference(page, Image.new("RGB", page.size, "white"))
    box = ink.convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
    if box is None:
        raise ValueError(f"{eps.name} rendered blank")
    return page.crop(box)


def rasterize(panels: list[Path], dest: Path) -> None:
    """Write one PNG, setting side-by-side panels at a common height."""
    from PIL import Image

    images = [render_panel(p) for p in panels]
    height = min(i.height for i in images)
    images = [i if i.height == height else i.resize((round(i.width * height / i.height), height)) for i in images]
    gap = PAD_PX * 4
    width = sum(i.width for i in images) + gap * (len(images) - 1)
    sheet = Image.new("RGB", (width + 2 * PAD_PX, height + 2 * PAD_PX), "white")
    x = PAD_PX
    for image in images:
        sheet.paste(image, (x, PAD_PX))
        x += image.width + gap
    if sheet.width > 1600:
        sheet = sheet.resize((1600, round(sheet.height * 1600 / sheet.width)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.quantize(256).save(dest, optimize=True)


def rasterize_all(stems: set[str], *, force: bool = False) -> list[str]:
    """Render each stem that has EPS sources; return the stems left without a PNG."""
    missing = []
    have_gs = shutil.which("gs") is not None
    for stem in sorted(stems):
        dest = DEST / f"{stem}.png"
        if dest.exists() and not force:
            continue
        panels = [SOURCE / f"{name}.eps" for name in stem.split("-with-")]
        if not have_gs or not all(p.exists() for p in panels):
            if not dest.exists():
                missing.append(stem)
            continue
        rasterize(panels, dest)
    return missing
