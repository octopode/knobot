#!/usr/bin/env python3
"""Build a Keynote deck from a YAML spec: template slides from one of the user's own decks,
pipeline figures (vector PDF), and every piece of explanatory text as an editable Keynote
element. Rerunning on the same spec and figures rebuilds the same deck, so a deck follows its
figures when the pipeline updates them.

    python kn_build.py SPEC.yaml [--output OUT.key] [--manifest OUT.json] [--no-render]

Run with the keynote-kit python (KN_BIN), with the keynote-render service installed.

Pipeline (each step writes a NEW deck in the work folder; nothing is edited in place):
  1. cut the template slides out of the template deck                      (file level)
  2. duplicate each template as often as the spec uses it                  (Keynote)
  3. per figure slide: delete the template picture, add the figure PDF fitted into the
     template's figure box (staged under a content-addressed name); when the figure has
     detached labels, add the UNLABELED variant plus one text box per label at the label's
     spot; add free text boxes (`boxes`) and lines (`lines`)               (Keynote)
  4. add one paragraph-style variation per (colour, size, weight) to the stylesheet
                                                                           (kn_text_styles.py)
  5. write the slide text into the template's own boxes and notes, label/box text into
     theirs (italic runs kept); template boxes a slide does not use move off the slide
                                                                           (kn_slide_text.py)
  6. put slides in spec order, render, contact sheet
  7. copy the deck to `output`, write `manifest` (sha256 of every figure, per slide)

Spec (relative paths resolve against `base_dir`, default: the current directory; a relative
`template_deck` is also looked up under ~/thermofiles/teaching):

  output: deck/talk.key
  manifest: deck/build_manifest.json
  figures: results/slides        # <labeled|unlabeled>/<name>.pdf (+ .notes.txt, .labels.tsv);
                                 # a flat <figures>/<name>.pdf also works (no detached labels)
  fields:                        # numbers quoted on slides via str.format, never typed by hand
    facts: {path: results/slides/facts.tsv, kind: keyvalue}        # columns key, value
    scale: {path: results/slides/scale.tsv, kind: rows, key: view}  # {scale[view].column}
  labels: {font: Helvetica, italic_style: Italic}   # label font; theme's named italic style
  template_deck: Lecture/2026_lecture.key
  templates:
    wide:
      title: "<the template slide's title text>"     # finds the template slide
      occurrence: 1                                   # if several slides match
      text: {title: "<substring of a box>", footer: "...", notes: "<substring of notes>"}
      image_index: 5                 # template picture's position in the slide's z-order
      figure_box: [60, 190, 1800, 780]                # x, y, w, h (slide points)
      geom: {footer: {x: 40, y: 945, w: 1200}}        # move/resize a role's box
  slides:
    - template: wide
      figure: limits                 # figure name; labels detached by default
      labels: embedded               # opt out of detaching (rare)
      title: "One big title"
      footer: "{fields.scale[per_factor].conditions:,} conditions"
      notes: "Speaker notes. {notes}"            # {notes} = the figure's .notes.txt
      boxes:                         # free text boxes (explanatory text), slide points
        - {text: "n = {fields.facts.n}", x: 1500, y: 900, width: 300, size: 28, color: "#ffffff"}
      lines:                         # Keynote lines (e.g. leader lines); coordinates in slide
        - {x1: 900, y1: 400, x2: 1000, y2: 480}            # points, or with `in: figure` as
        - {in: figure, x1: 0.2, y1: 0.3, x2: 0.25, y2: 0.4}  # fractions of the placed figure

Format fields: {fields.<name>...} for spec `fields`, plus {notes}. For a project spec written
for an older project-specific builder, `scale:`/`facts:` top-level keys still work as
{scale[...]} / {facts.x}.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

import yaml

ROLES_OFF_SLIDE_X = -3000.0   # where unused template boxes go (off the slide, still editable)
LABEL_BOX_SLACK = 1.3         # label text box width / label width in the figure (no wrapping)
LABEL_BOX_INSET = 8           # points; text box inner margin, each side
SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEACHING = os.path.expanduser("~/thermofiles/teaching")


def load_toolchain():
    """The skill's kernel helpers (kn_*) as a namespace."""
    os.environ.setdefault("KN_SKILL_DIR", SKILL)
    ns = {"__name__": "kn_kernel", "KN_SKILL_DIR": SKILL}
    path = os.path.join(SKILL, "kernel.py")
    with open(path) as fh:
        exec(compile(fh.read(), path, "exec"), ns)
    return SimpleNamespace(**{k: v for k, v in ns.items() if k.startswith("kn_")})


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pdf_aspect(path):
    """Width / height of the first page's MediaBox."""
    with open(path, "rb") as fh:
        box = re.search(rb"/MediaBox\s*\[\s*([\d.\s-]+)\]", fh.read())
    if not box:
        raise SystemExit("no MediaBox in %s" % path)
    x0, y0, x1, y1 = map(float, box.group(1).split())
    return (x1 - x0) / (y1 - y0)


def fit(box, aspect):
    """Largest rectangle of the given aspect inside box (x, y, w, h), centred; integers."""
    x, y, w, h = box
    fw, fh = (w, w / aspect) if w / aspect <= h else (h * aspect, h)
    return [round(x + (w - fw) / 2), round(y + (h - fh) / 2), round(fw), round(fh)]


def read_tsv(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def number(v):
    """'5' -> 5, '0.25' -> 0.25, other strings unchanged (keeps 5 from printing as 5.0)."""
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return float(v)
        except (TypeError, ValueError):
            return v


def load_fields(cfg, rel):
    """Spec `fields` -> namespace for str.format, plus legacy top-level scale/facts."""
    out = {}
    for name, f in (cfg.get("fields") or {}).items():
        rows = read_tsv(rel(f["path"]))
        if f.get("kind", "keyvalue") == "keyvalue":
            out[name] = SimpleNamespace(**{r["key"]: number(r["value"]) for r in rows})
        else:
            out[name] = {r[f["key"]]: SimpleNamespace(**{k: number(v) for k, v in r.items()})
                         for r in rows}
    legacy = {}
    if "scale" in cfg:
        legacy["scale"] = {r["view"]: SimpleNamespace(**{k: number(v) for k, v in r.items()})
                           for r in read_tsv(rel(cfg["scale"]))}
    if "facts" in cfg:
        legacy["facts"] = SimpleNamespace(**{r["key"]: number(r["value"])
                                             for r in read_tsv(rel(cfg["facts"]))})
    return {"fields": SimpleNamespace(**out), **legacy}


class Figures:
    def __init__(self, root):
        self.root = root

    def has_variants(self, name):
        return os.path.exists(os.path.join(self.root, "labeled", name + ".pdf")) or \
            os.path.exists(os.path.join(self.root, "unlabeled", name + ".pdf"))

    def detached(self, slide):
        """Labels are detached (editable text boxes) unless the slide says `labels: embedded`
        or the figure has no unlabeled variant."""
        return slide.get("labels", "detached") == "detached" and \
            os.path.exists(os.path.join(self.root, "unlabeled", slide["figure"] + ".pdf"))

    def path(self, slide, suffix):
        name = slide["figure"]
        if not self.has_variants(name):
            return os.path.join(self.root, name + suffix)
        variant = "unlabeled" if self.detached(slide) else "labeled"
        return os.path.join(self.root, variant, name + suffix)


def stage(src, work):
    """Copy a figure under a content-addressed name, so Keynote gets a new file whenever the
    figure changes; returns the staged path and the full sha256."""
    digest = sha256(src)
    stem, ext = os.path.splitext(os.path.basename(src))
    staged = os.path.join(work, "figs", "%s-%s%s" % (stem, digest[:12], ext.lower()))
    if not os.path.exists(staged):
        shutil.copy(src, staged)
    return staged, digest


def figure_labels(path, figure_box):
    """Rows of <figure>.labels.tsv placed on the slide (slide points)."""
    x, y, w, h = figure_box
    out = []
    for lab in read_tsv(path):
        out.append({"key": lab["key"], "text": lab["text"].replace("\\n", "\n"),
                    "color": lab["color"], "bold": lab["bold"] in ("True", "true", "1"),
                    "align": lab.get("align", "center"),
                    "italic": [tuple(map(int, s.split(":"))) for s in lab["italic"].split(",") if s],
                    "size": round(float(lab["font_size"]) * w, 1),
                    "center": (round(x + float(lab["x_center"]) * w, 1),
                               round(y + float(lab["y_center"]) * h, 1)),
                    "width": float(lab["width"]) * w})
    return out


def label_box(lab, slide_w):
    """x and width of a label's box: centred on the label, wider than the text so it does not
    wrap, narrowed to stay on the slide."""
    cx = lab["center"][0]
    box_w = min(lab["width"] * LABEL_BOX_SLACK + 2 * LABEL_BOX_INSET, 2 * cx, 2 * (slide_w - cx))
    return round(cx - box_w / 2), round(box_w)


def style_key(lab):
    return "%s@%s%s" % (lab["color"], lab["size"], "b" if lab["bold"] else "")


def placeholder(key):
    return "[[%s]]" % key


def run_script(kn, name, *args):
    import subprocess
    script = os.path.join(SKILL, "scripts", name)
    p = subprocess.run([os.path.join(kn.kn_bin(), "python"), script, *args],
                       capture_output=True, text=True)
    if p.returncode:
        raise SystemExit("%s failed:\n%s%s" % (name, p.stderr, p.stdout))
    return p.stdout


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("spec")
    ap.add_argument("--output", help="override the spec's output path")
    ap.add_argument("--manifest", help="override the spec's manifest path")
    ap.add_argument("--no-render", action="store_true")
    a = ap.parse_args(argv)

    cfg = yaml.safe_load(open(a.spec))
    base = os.path.abspath(os.path.expanduser(cfg.get("base_dir") or os.getcwd()))
    rel = lambda p: p if os.path.isabs(os.path.expanduser(p)) else os.path.join(base, p)  # noqa: E731
    kn = load_toolchain()
    name = os.path.splitext(os.path.basename(a.spec))[0]
    work = os.path.join(kn.kn_work_dir(), cfg.get("work_name") or os.path.basename(base) + "-" + name)
    os.makedirs(os.path.join(work, "figs"), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    step = lambda s: os.path.join(work, "deck_%s_%s.key" % (stamp, s))  # noqa: E731

    fields = load_fields(cfg, rel)
    figs = Figures(rel(cfg["figures"])) if cfg.get("figures") else None
    slides, T = cfg["slides"], cfg["templates"]
    lab_cfg = cfg.get("labels") or {}

    # 1. template slides, in the template deck's own order
    tpath = os.path.expanduser(cfg["template_deck"])
    if not os.path.isabs(tpath):
        tpath = rel(tpath) if os.path.exists(rel(tpath)) else os.path.join(TEACHING, tpath)
    index = kn.kn_index(tpath)
    number_of = {}
    for tname, t in T.items():
        needles = [m for role, m in t["text"].items() if role != "notes"]
        hits = [s["n"] for s in index["slides"] if t["title"] in (s["body"] or [])
                and all(any(m in b for b in s["body"]) for m in needles)]
        if not hits or (len(hits) != 1 and "occurrence" not in t):
            raise SystemExit("template %r: title %r found on slides %s; set `occurrence`"
                             % (tname, t["title"], hits))
        number_of[tname] = hits[t.get("occurrence", 1) - 1]
    for s in slides:
        if s["template"] not in T:
            raise SystemExit("slide %r uses unknown template %r" % (s.get("title"), s["template"]))
    used = [t for t in T if any(s["template"] == t for s in slides)]
    keep = sorted(number_of[t] for t in used)
    cut = step("1templates")
    kn.kn_slide_ops(tpath, cut, delete=[s["n"] for s in index["slides"] if s["n"] not in keep])
    base_no = {t: keep.index(number_of[t]) + 1 for t in used}

    # 2. one slide per spec entry: copies are appended after the originals, in op order
    counts = {t: sum(s["template"] == t for s in slides) for t in used}
    ops = [{"op": "dupslide", "slide": base_no[t], "count": counts[t] - 1}
           for t in used if counts[t] > 1]
    dup = step("2slides")
    kn.kn_deck_ops(cut, dup, ops) if ops else shutil.copy(cut, dup)
    pool = {t: [base_no[t]] for t in used}
    nxt = len(used) + 1
    for op in ops:
        t = next(t for t in used if base_no[t] == op["slide"])
        pool[t] += list(range(nxt, nxt + op["count"]))
        nxt += op["count"]
    deck_no = [pool[s["template"]].pop(0) for s in slides]

    # 3. figures, label boxes, free boxes, lines
    ops, manifest, texts = [], [], []        # texts: (deck slide, label-like dict)
    slide_w = kn.kn_index(dup)["slide_size"][0]
    for i, (s, n) in enumerate(zip(slides, deck_no)):
        entry = {"slide": s.get("title"), "figure": None}
        box = None
        if "figure" in s:
            if figs is None:
                raise SystemExit("slide %r has a figure but the spec has no `figures`" % s.get("title"))
            src = figs.path(s, ".pdf")
            if not os.path.exists(src):
                raise SystemExit("figure not found: %s" % src)
            staged, digest = stage(src, work)
            t = T[s["template"]]
            box = fit(t["figure_box"], pdf_aspect(src))
            ops += [{"op": "delitem", "slide": n, "index": t["image_index"]},
                    {"op": "image", "slide": n, "x": box[0], "y": box[1], "width": box[2],
                     "height": box[3], "path": staged}]
            entry.update(figure=src, sha256=digest, box=box)
            if figs.has_variants(s["figure"]) and figs.detached(s):
                tsv = figs.path(s, ".labels.tsv")
                entry["labels"] = figure_labels(tsv, box) if os.path.exists(tsv) else []
                for lab in entry["labels"]:
                    lab["key"] = "s%d_%s" % (i, lab["key"])
                    x, w = label_box(lab, slide_w)
                    ops.append({"op": "text", "slide": n, "text": placeholder(lab["key"]),
                                "width": w, "x": x, "y": round(lab["center"][1])})
                    texts.append((n, lab))
        for j, b in enumerate(s.get("boxes") or []):
            lab = {"key": "s%d_box%d" % (i, j), "text": b["text"].format(**fields),
                   "color": b.get("color", lab_cfg.get("color", "#ffffff")),
                   "size": float(b.get("size", lab_cfg.get("size", 28))),
                   "bold": bool(b.get("bold", False)), "italic": [tuple(x) for x in b.get("italic", [])],
                   "center": (b["x"] + b["width"] / 2, b["y"])}
            ops.append({"op": "text", "slide": n, "text": placeholder(lab["key"]),
                        "width": round(b["width"]), "x": round(b["x"]), "y": round(b["y"])})
            texts.append((n, lab))
            entry.setdefault("boxes", []).append(lab["text"])
        for ln in s.get("lines") or []:
            c = [ln["x1"], ln["y1"], ln["x2"], ln["y2"]]
            if ln.get("in") == "figure":
                if box is None:
                    raise SystemExit("slide %r: `in: figure` line without a figure" % s.get("title"))
                c = [box[0] + c[0] * box[2], box[1] + c[1] * box[3],
                     box[0] + c[2] * box[2], box[1] + c[3] * box[3]]
            ops.append({"op": "line", "slide": n, "x1": round(c[0]), "y1": round(c[1]),
                        "x2": round(c[2]), "y2": round(c[3])})
        manifest.append(entry)
    placed = step("3figures")
    kn.kn_deck_ops(dup, placed, ops) if ops else shutil.copy(dup, placed)

    # 4. paragraph-style variations for label/box text
    styled = placed
    style_id = {}
    if texts:
        variants = {style_key(lab): lab for _, lab in texts}
        spec = [{"key": k, "like": placeholder(lab["key"]),
                 "char": {"fontName": lab_cfg.get("font", "Helvetica"), "fontSize": lab["size"],
                          "bold": lab["bold"], "italic": False, "color": lab["color"]}}
                for k, lab in sorted(variants.items())]
        spec.append({"key": "italic", "named": lab_cfg.get("italic_style", "Italic")})
        styled = step("4styles")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=work) as fh:
            json.dump(spec, fh)
        style_id = json.loads(run_script(kn, "kn_text_styles.py", placed, styled, fh.name))
        os.remove(fh.name)

    # 5. text into template boxes; label/box text into theirs. Auto-height boxes store y as
    #    their vertical CENTRE, so y = the label's centre.
    files = {s["n"]: s["file"] for s in kn.kn_index(styled)["slides"]}
    edits = []
    for s, n in zip(slides, deck_no):
        t = T[s["template"]]
        notes = ""
        if "figure" in s:
            np_ = figs.path(s, ".notes.txt")
            notes = open(np_).read().strip() if os.path.exists(np_) else ""
        text = {role: str(s[role]).format(notes=notes, **fields)
                for role in t["text"] if role in s}
        for role, match in t["text"].items():
            if role != "notes" and role not in text:
                edits.append({"file": files[n], "geom": "match", "match": match, "x": ROLES_OFF_SLIDE_X})
        for role, g in (t.get("geom") or {}).items():
            if role in text:
                edits.append({"file": files[n], "geom": "match", "match": t["text"][role], **g})
        edits += [{"file": files[n], "settext": t["text"][role], "text": v} for role, v in text.items()]
    for n, lab in texts:
        para = style_id[style_key(lab)]
        edits += [{"file": files[n], "declare": [para, style_id["italic"]]},
                  {"file": files[n], "geom": "match", "match": placeholder(lab["key"]), "y": lab["center"][1]},
                  {"file": files[n], "settext": placeholder(lab["key"]), "text": lab["text"],
                   "para_style": para, "char_runs": [[x, y, style_id["italic"]] for x, y in lab["italic"]]}]
    texted = step("5text")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=work) as fh:
        json.dump(edits, fh)
    run_script(kn, "kn_slide_text.py", styled, texted, fh.name)
    os.remove(fh.name)

    # 6. spec order, render, contact sheet
    final = step("6final")
    kn.kn_slide_ops(texted, final, order=deck_no)
    out = rel(a.output or cfg["output"])
    os.makedirs(os.path.dirname(out), exist_ok=True)
    images, sheet = [], None
    if not a.no_render:
        images = kn.kn_render(final)
        sheet = os.path.splitext(out)[0] + "_contact_sheet.png"
        kn.kn_contact_sheet(images, sheet, cols=3)

    # 7. output + manifest
    shutil.copy(final, out)
    man = rel(a.manifest or cfg.get("manifest") or os.path.splitext(out)[0] + "_manifest.json")
    with open(man, "w") as fh:
        json.dump({"spec": a.spec, "template_deck": cfg["template_deck"],
                   "deck_sha256": sha256(out), "slides": manifest}, fh, indent=1)
    print(json.dumps({"output": out, "n_slides": len(slides), "manifest": man,
                      "contact_sheet": sheet, "renders": images, "work_deck": final}))
    return out


if __name__ == "__main__":
    main()
