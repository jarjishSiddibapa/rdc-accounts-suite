"""The pictures printed on the invoice (company logo, seal, signature, certification logos).

They are never committed to Git: the seal and the signature must not sit in a public repository. An administrator
imports them once, from the invoice template file of the desktop app (the ``.rtf.doc`` that holds them), on the
Sales Invoices page. They are kept under ``backend/data`` (also never committed) and read from there on every run.
"""

from __future__ import annotations

import binascii
import io
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from app.config import DATA_DIR

ASSET_DIR = DATA_DIR / "sales_invoice_assets"
TEMPLATE_NAME = "template.rtf.doc"       # the desktop app's invoice template, kept for the Microsoft Word way

# name -> (what it is, needed on every invoice?)
NAMES: dict[str, tuple[str, bool]] = {
    "logo": ("RDC logo (top left)", True),
    "seal": ("Company seal", True),
    "badge": ("Great Place To Work badge", True),
    "signature": ("Authorised signatory's signature", True),
    "qci": ("QCI logo (plants with OCI certification)", False),
    "bv": ("Bureau Veritas logo (plants with BG certification)", False),
    "tuv": ("TUV Nord logo (plants with BG2 certification)", False),
    "iso": ("ISO 9001 logo (plants with BG3 certification)", False),
    "neptune": ("Neptune logo (Kerala plants)", False),
}
# pixel size of each picture inside the template -> its name (the signature is the only JPEG)
_BY_SIZE = {(199, 114): "logo", (96, 95): "seal", (104, 172): "badge", (183, 98): "qci", (217, 142): "bv",
            (252, 133): "tuv", (102, 97): "iso", (97, 31): "neptune"}
_SIGNATURE_ASPECT = 48.5 / 24.3  # the box it is printed in
_SIGNATURE_MAX_WIDTH = 450


class AssetsMissing(Exception):
    """The pictures have not been imported yet (or a required one is absent)."""


@dataclass
class Assets:
    files: dict[str, bytes]

    def get(self, name: str) -> bytes | None:
        return self.files.get(name)


def status() -> dict:
    """{name: {label, required, present}} for the page."""
    return {name: {"label": label, "required": required, "present": (ASSET_DIR / f"{name}.png").is_file()}
            for name, (label, required) in NAMES.items()}


def missing_required() -> list[str]:
    return [name for name, (_, required) in NAMES.items() if required and not (ASSET_DIR / f"{name}.png").is_file()]


def load() -> Assets:
    missing = missing_required()
    if missing:
        raise AssetsMissing(
            "The invoice pictures are not set up yet (" + ", ".join(NAMES[m][0] for m in missing)
            + "). An administrator imports them once on the Sales Invoices page.")
    return Assets({p.stem: p.read_bytes() for p in ASSET_DIR.glob("*.png") if p.stem in NAMES})


def _pictures(raw: str) -> list[bytes]:
    """The picture data of every ``\\pict`` group of an RTF file, in document order."""
    backslash = chr(92)
    found: list[bytes] = []
    for match in re.finditer(re.escape("{" + backslash + "pict"), raw):
        depth, i = 0, match.start()
        while i < len(raw):
            ch = raw[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = raw[match.start():i]
        runs = re.findall(r"[0-9a-fA-F\s]{200,}", body)
        if not runs:
            continue
        digits = re.sub(r"\s", "", max(runs, key=len))
        try:
            found.append(binascii.unhexlify(digits[: len(digits) // 2 * 2]))
        except binascii.Error:
            continue
    return found


def _signature_png(data: bytes) -> bytes:
    """The signature photo, cut to the ink (plus a margin) in the shape of the box it is printed in."""
    image = Image.open(io.BytesIO(data)).convert("L")
    dark = image.point(lambda v: 255 if v < 140 else 0)
    box = dark.getbbox()
    if box is None:
        raise ValueError("The signature picture has no ink in it.")
    left, top, right, bottom = box
    margin = max(right - left, bottom - top) * 0.04
    left, top, right, bottom = left - margin, top - margin, right + margin, bottom + margin
    width, height = right - left, bottom - top
    if width / height < _SIGNATURE_ASPECT:
        grow = (height * _SIGNATURE_ASPECT - width) / 2
        left, right = left - grow, right + grow
    else:
        grow = (width / _SIGNATURE_ASPECT - height) / 2
        top, bottom = top - grow, bottom + grow
    left, top = max(0, int(left)), max(0, int(top))
    right, bottom = min(image.width, int(right)), min(image.height, int(bottom))
    cut = image.crop((left, top, right, bottom)).convert("RGB")
    if cut.width > _SIGNATURE_MAX_WIDTH:        # printed 48 pt wide: 450 px is far more than a printer can show
        cut = cut.resize((_SIGNATURE_MAX_WIDTH, round(cut.height * _SIGNATURE_MAX_WIDTH / cut.width)), Image.LANCZOS)
    out = io.BytesIO()
    cut.save(out, "PNG", optimize=True)
    return out.getvalue()


def import_from_template(template_bytes: bytes) -> list[str]:
    """Read the pictures out of the desktop app's invoice template and keep them. -> names stored."""
    raw = template_bytes.decode("latin-1")
    if "{" + chr(92) + "rtf" not in raw[:20]:
        raise ValueError("This file is not the invoice template (an RTF file saved as .doc).")
    stored: dict[str, bytes] = {}
    for data in _pictures(raw):
        try:
            image = Image.open(io.BytesIO(data))
            image.load()
        except Exception:
            continue
        if image.format == "JPEG":
            stored.setdefault("signature", _signature_png(data))
            continue
        name = _BY_SIZE.get(image.size)
        if name and name not in stored:
            out = io.BytesIO()
            image.convert("RGBA").save(out, "PNG", optimize=True)
            stored[name] = out.getvalue()
    absent = [n for n, (_, required) in NAMES.items() if required and n not in stored]
    if absent:
        raise ValueError("The template does not hold: " + ", ".join(NAMES[n][0] for n in absent)
                         + ". Is it the current invoice template?")
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    for name, png in stored.items():
        (ASSET_DIR / f"{name}.png").write_bytes(png)
    (ASSET_DIR / TEMPLATE_NAME).write_bytes(template_bytes)      # the 'Microsoft Word' way fills this very file
    return sorted(stored)


if __name__ == "__main__":
    # Set a server up without the web page:  python -m app.services.sales_invoices.assets "<invoice template>.rtf.doc"
    import sys

    if len(sys.argv) != 2:
        sys.exit('Usage: python -m app.services.sales_invoices.assets "<invoice template file>.rtf.doc"')
    stored = import_from_template(Path(sys.argv[1]).read_bytes())
    print(f"{len(stored)} pictures read; the template is kept for the Microsoft Word way. Missing: {missing_required() or 'nothing'}")
