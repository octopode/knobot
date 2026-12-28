"""Detachable figure labels for editable Keynote slides (matplotlib side).

Standing rule for slides: anything that annotates a figure -- callouts, record-holder names,
explanatory text -- must be an editable Keynote element, never baked into the figure. A
pipeline makes each slide figure in two variants from ONE plotting script:

    labeled    everything drawn (for papers, previews, review)
    unlabeled  the registered labels left out (made transparent), for the slide

plus a label table (<name>.labels.tsv) giving every label's plain text, italic spans, weight,
alignment, colour, font size and centre, as fractions of the saved figure. The deck builder
(kn_build.py) places the unlabeled PDF and adds each label as a Keynote text box at the same
spot, same colour and size. Both variants are cropped to the same box, so positions hold.

Usage in a plotting script (copy this file into the pipeline, or import it from the skill):

    import kn_figlabels as kl
    t = ax.text(x, y, r"$\\it{P.\\;torridus}$  pH 0", color="#35978f")
    kl.detachable(t, "ph_record")            # key = the label's row in labels.tsv
    kl.save(fig, {"pdf": out_pdf, "png": out_png, "labels": out_tsv, "notes": out_txt},
            notes=["sentence for the speaker notes"], labels=wildcards.labels)

Leader lines: do NOT draw them in the figure (they would stay behind in the unlabeled
variant, pointing at nothing editable). Leave them out, or let the deck draw them as Keynote
lines (kn_add_line / the `lines:` entries of a kn_build spec). Mathtext italics of the form
$\\it{...}$ become italic character runs on the slide; other mathtext is passed through.
"""
import csv
import re

import matplotlib as mpl

DETACHABLE = []      # (key, Text) registered in this process
PAD_IN = 0.08        # padding around the tight bounding box, inches
ITALIC = re.compile(r"\$\\it\{(.*?)\}\$")
NO_DATE = {"pdf": {"CreationDate": None}, "png": {}}
COLUMNS = ["key", "text", "italic", "bold", "align", "color", "font_size",
           "x_center", "y_center", "width", "height"]


def detachable(text, key):
    """Register a label (Text or Annotation) that the unlabeled variant leaves out."""
    if any(k == key for k, _ in DETACHABLE):
        raise ValueError("duplicate label key %r" % key)
    DETACHABLE.append((key, text))
    return text


def plain_text(markup):
    """'$\\it{P.\\;torridus}$  -0.06' -> ('P. torridus  -0.06', [(0, 11)])."""
    plain, spans, last = "", [], 0
    for m in ITALIC.finditer(markup):
        plain += markup[last:m.start()]
        inner = m.group(1).replace(r"\;", " ").replace(r"\ ", " ")
        spans.append((len(plain), len(plain) + len(inner)))
        plain, last = plain + inner, m.end()
    return plain + markup[last:], spans


def save(fig, out, notes=(), labels="labeled"):
    """Write out['pdf'] (+ out['png'] if given), out['labels'] (TSV) and out['notes'].
    labels='unlabeled' hides every registered label in the saved images."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    box = fig.get_tightbbox(renderer).padded(PAD_IN)
    to_inches = fig.dpi_scale_trans.inverted()
    rows = []
    for key, text in DETACHABLE:
        ext = text.get_window_extent(renderer).transformed(to_inches)
        plain, spans = plain_text(text.get_text())
        weight = text.get_fontweight()
        rows.append({
            "key": key, "text": plain,
            "italic": ",".join("%d:%d" % s for s in spans),
            "bold": weight in ("bold", "heavy", "extra bold", "black")
                    or (isinstance(weight, int) and weight >= 600),
            "align": {"left": "left", "right": "right"}.get(text.get_horizontalalignment(), "center"),
            "color": mpl.colors.to_hex(text.get_color()),
            "font_size": "%.6f" % (text.get_fontsize() / 72 / box.width),
            "x_center": "%.6f" % ((ext.x0 + ext.width / 2 - box.x0) / box.width),
            "y_center": "%.6f" % ((box.y1 - ext.y0 - ext.height / 2) / box.height),
            "width": "%.6f" % (ext.width / box.width), "height": "%.6f" % (ext.height / box.height)})
        if labels == "unlabeled":
            text.set_color("none")
            text.set_path_effects([])
            if hasattr(text, "arrow_patch") and text.arrow_patch is not None:
                text.arrow_patch.set_visible(False)
    if "labels" in out:
        with open(out["labels"], "w", newline="") as fh:
            w = csv.DictWriter(fh, COLUMNS, delimiter="\t", lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
    for ext in ("pdf", "png"):
        if ext in out:
            fig.savefig(out[ext], metadata=NO_DATE[ext], bbox_inches=box)
    if "notes" in out:
        with open(out["notes"], "w") as fh:
            fh.writelines("%s\n" % n for n in notes)
    DETACHABLE.clear()
    return rows
