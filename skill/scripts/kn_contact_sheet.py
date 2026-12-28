#!/usr/bin/env python3
"""Tile slide images into one labelled PNG (whole-deck overview).

Usage: kn_contact_sheet.py OUT.png COLS THUMB_W START IMG1 [IMG2 ...]
Run with the keynote-kit python (has Pillow)."""
import sys

from PIL import Image, ImageDraw


def main():
    out, cols, thumb_w, start, *images = sys.argv[1:]
    cols, thumb_w, start = int(cols), int(thumb_w), int(start)
    thumbs = []
    for p in images:
        im = Image.open(p).convert("RGB")
        im.thumbnail((thumb_w, thumb_w * 4))
        thumbs.append(im)
    if not thumbs:
        raise SystemExit("no images")
    tw, th = max(t.width for t in thumbs), max(t.height for t in thumbs)
    pad, lab = 8, 22
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + lab + pad) + pad), "white")
    dr = ImageDraw.Draw(sheet)
    for i, t in enumerate(thumbs):
        r, c = divmod(i, cols)
        x, y = pad + c * (tw + pad), pad + r * (th + lab + pad)
        dr.text((x, y), "slide %d" % (start + i), fill="black")
        sheet.paste(t, (x, y + lab))
        dr.rectangle([x - 1, y + lab - 1, x + t.width, y + lab + t.height], outline="gray")
    sheet.save(out)
    print(out)


if __name__ == "__main__":
    main()
