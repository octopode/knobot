import json
import os
import re
import subprocess
import sys
import time
import uuid
import zipfile

# Keynote helpers for the Open-Science `keynote` skill. Load in the python kernel with
#   exec(open(os.path.expanduser("~/.open-science/skills/personal/keynote/kernel.py")).read())
# Configuration defaults. Each is overridable by the environment variable of the same
# name; kn_protected_dirs() takes a colon-separated list. Layout:
#   ~/thermofiles/keynote-kit/env        python with keynote-parser (KN_BIN)
#   ~/thermofiles/keynote-kit/service    render service source (install.sh)
#   ~/thermofiles/teaching               deck root: _keynote_work (agent scratch),
#                                        _keynote_render (service queue), pastslides
#   ~/thermofiles                        the service reads/writes decks anywhere under here
KN_DEFAULT_DECK_ROOT = "~/thermofiles/teaching"
KN_DEFAULT_ALLOWED_ROOT = "~/thermofiles"
KN_DEFAULT_BIN = "~/thermofiles/keynote-kit/env/bin"
KN_DEFAULT_SKILL_DIR = "~/.open-science/skills/personal/keynote"
KN_DEFAULT_PROTECTED = "~/thermofiles/teaching/pastslides:~/thermofiles/0-claudesci"


def kn_deck_root():
    return os.path.expanduser(os.environ.get("KN_DECK_ROOT") or KN_DEFAULT_DECK_ROOT)


def kn_bin():
    """Directory of the python that has keynote-parser installed."""
    return os.path.expanduser(os.environ.get("KN_BIN") or KN_DEFAULT_BIN)


def kn_allowed_root():
    """The only tree the render service reads decks/images from and writes decks to."""
    return os.path.expanduser(os.environ.get("KN_ALLOWED_ROOT") or KN_DEFAULT_ALLOWED_ROOT)


def kn_work_dir():
    return os.path.expanduser(os.environ.get("KN_WORK_DIR")
                              or os.path.join(kn_deck_root(), "_keynote_work"))


def kn_render_root():
    return os.path.expanduser(os.environ.get("KN_RENDER_ROOT")
                              or os.path.join(kn_deck_root(), "_keynote_render"))


def kn_protected_dirs():
    """Folders of originals that must never be written to."""
    raw = os.environ.get("KN_PROTECTED_DIRS") or KN_DEFAULT_PROTECTED
    return tuple(os.path.expanduser(p) for p in raw.split(":") if p)


def kn_skill_dir():
    """Where scripts/ lives: KN_SKILL_DIR (global or environment) if set, else this file's
    directory when it is known, else the installed skill. (Under a bare exec() of the source
    the code's filename is '<string>', so the installed location is the fallback.)"""
    override = globals().get("KN_SKILL_DIR") or os.environ.get("KN_SKILL_DIR")
    if override:
        return os.path.realpath(os.path.expanduser(override))
    here = os.path.dirname(sys._getframe().f_code.co_filename)
    if here and os.path.isdir(os.path.join(here, "scripts")):
        return here
    return os.path.expanduser(KN_DEFAULT_SKILL_DIR)


def _kn_protected(path):
    rp = os.path.realpath(path)
    return any(rp.startswith(os.path.realpath(x) + os.sep) for x in kn_protected_dirs())


def _kn_in_allowed(path):
    rp, rr = os.path.realpath(path), os.path.realpath(kn_allowed_root())
    return rp == rr or rp.startswith(rr + os.sep)


def _kn_py(script, *args):
    """Run one of the skill's scripts with the keynote-kit python; returns stdout."""
    p = subprocess.run([os.path.join(kn_bin(), "python"),
                        os.path.join(kn_skill_dir(), "scripts", script)] + [str(a) for a in args],
                       capture_output=True, text=True,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    if p.returncode != 0:
        raise RuntimeError("%s failed: %s" % (script, (p.stderr or p.stdout)[-2000:]))
    return p.stdout


def _kn_new_output(src, dst):
    """Shared checks for every helper that writes a NEW deck."""
    if os.path.realpath(src) == os.path.realpath(dst):
        raise ValueError("dst must differ from src; originals are never edited in place")
    if os.path.exists(dst):
        raise FileExistsError("refusing to overwrite existing %s" % dst)
    if _kn_protected(dst):
        raise ValueError("refusing to write into a protected folder: %s" % dst)
    os.makedirs(os.path.dirname(os.path.realpath(dst)), exist_ok=True)


def kn_preflight(deck):
    """Refuse decks that could trigger keynote-parser's unsafe yaml.load (issue #90).
    Returns the deck's member count. Every helper that runs keynote-parser calls this."""
    if not os.path.exists(deck):
        raise FileNotFoundError(deck)
    if os.path.isdir(deck):
        raise ValueError("package-style (directory) .key decks are not supported yet: %s" % deck)
    with zipfile.ZipFile(deck) as zf:
        names = zf.namelist()
    bad = [n for n in names if n.lower().endswith((".yaml", ".yml"))]
    if bad:
        raise ValueError("UNSAFE deck: contains YAML members %s; do not run keynote-parser on it" % bad[:5])
    return len(names)


def kn_index(deck, geometry=False):
    """Ordered slide list: n, internal file, skipped, body text, speaker notes
    (+ shapes with x/y/w/h in slide points when geometry=True). Safe on any deck:
    decodes the binary .iwa members only, never YAML, never extracts media."""
    kn_preflight(deck)
    return json.loads(_kn_py("kn_index.py", deck, *(["--geometry"] if geometry else [])))


def kn_find(deck, pattern, notes=False, regex=False):
    """Slides whose body (or notes, if notes=True) text contains pattern.
    Returns [(slide_n, matching_text), ...]."""
    rx = re.compile(pattern if regex else re.escape(pattern))
    hits = []
    for s in kn_index(deck)["slides"]:
        for t in s["body"] + (s["notes"] if notes else []):
            if rx.search(t):
                hits.append((s["n"], t))
    return hits


def kn_new_copy_path(src, suffix="edit"):
    """A fresh output path in kn_work_dir(): <stem>_<suffix>_<YYYYmmdd-HHMMSS>.key"""
    os.makedirs(kn_work_dir(), exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    return os.path.join(kn_work_dir(), "%s_%s_%s.key" % (stem, suffix, time.strftime("%Y%m%d-%H%M%S")))


def kn_replace(src, dst, pairs, regex=False):
    """Text find/replace across a deck, writing a NEW file dst (src is never modified).
    pairs: [(find, replace), ...]. Literal by default: find is re.escape'd and backslashes
    in replace are escaped, because keynote-parser feeds both to re.sub. regex=True passes
    them through untouched. Returns keynote-parser's report lines."""
    src_r, dst_r = os.path.realpath(src), os.path.realpath(dst)
    if src_r == dst_r:
        raise ValueError("dst must differ from src; originals are never edited in place")
    if os.path.exists(dst):
        raise FileExistsError("refusing to overwrite existing %s" % dst)
    if any(dst_r.startswith(os.path.realpath(p) + os.sep) for p in kn_protected_dirs()):
        raise ValueError("refusing to write into a protected folder: %s" % dst)
    kn_preflight(src)
    reps = []
    for f, r in pairs:
        if not regex:
            f, r = re.escape(f), r.replace("\\", "\\\\")
        reps.append({"find": f, "replace": r})
    os.makedirs(os.path.dirname(dst_r), exist_ok=True)
    spec = os.path.join(os.path.dirname(dst_r), ".kn_replacements_%s.json" % uuid.uuid4().hex[:8])
    with open(spec, "w") as fh:
        json.dump({"replacements": reps}, fh)
    try:
        p = subprocess.run([os.path.join(kn_bin(), "keynote-parser"), "replace",
                            "--replacements", spec, "-o", dst, src],
                           capture_output=True, text=True)
    finally:
        os.remove(spec)
    if p.returncode != 0:
        raise RuntimeError("keynote-parser replace failed: %s" % (p.stderr or p.stdout)[-2000:])
    report = [ln for ln in p.stdout.splitlines() if ln.startswith("Replaced")]
    if not report:
        sys.stderr.write("WARNING: no text matched; %s is an unchanged copy\n" % dst)
    return report


def kn_render(deck, fmt="png", timeout=900, wait=True, poll=2.0, stages=False):
    """Ask Keynote (via the user's keynote-render LaunchAgent) to export deck.
    deck must be under kn_allowed_root() (~/thermofiles) and NOT inside _keynote_render. The handler
    clones it first, so the deck itself is never opened. Returns the list of output
    paths (slide-001.png, ... or <job>.pdf).

    stages=False (default) gives ONE image per slide: its FINAL build stage (verified
    byte-identical to the last stage image), which is what layout review wants. Pass stages=True to export
    every build stage; the image count then exceeds the slide count and
    kn_stage_map(deck) tells you which images belong to which slide.
    Raises with the handler's error text."""
    req_dir = os.path.join(kn_render_root(), "requests")
    if not os.path.isdir(req_dir):
        raise RuntimeError("render queue missing (%s); is keynote-render installed?" % req_dir)
    if not _kn_in_allowed(deck):
        raise ValueError("the render service only reads decks under %s: %s"
                         % (kn_allowed_root(), deck))
    job = "r%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    tmp = os.path.join(kn_render_root(), ".%s.tmp" % job)
    with open(tmp, "w") as fh:
        json.dump({"job": job, "input": os.path.realpath(deck), "format": fmt,
                   "timeout": int(timeout), "stages": bool(stages)}, fh)
    os.replace(tmp, os.path.join(req_dir, job + ".json"))
    # launchd's WatchPaths occasionally misses a newly written file; touching the
    # directory re-triggers it. Observed once: a request sat unclaimed for 60 s.
    try:
        os.utime(req_dir, None)
    except OSError:
        pass
    if not wait:
        return job
    status = os.path.join(kn_render_root(), "status", job + ".json")
    deadline = time.time() + timeout + 120
    queued_deadline = time.time() + 60
    while time.time() < deadline:
        if os.path.exists(status):
            st = json.load(open(status))
            if st["state"] == "done":
                return st["outputs"]
            if st["state"] == "error":
                raise RuntimeError("render %s failed: %s" % (job, st.get("error")))
        elif time.time() > queued_deadline and os.path.exists(os.path.join(req_dir, job + ".json")):
            raise RuntimeError("render request not picked up after 60 s; is the "
                               "local.keynote-render LaunchAgent loaded? (job %s)" % job)
        else:
            rej = [f for f in os.listdir(os.path.join(kn_render_root(), "rejected")) if f.startswith(job)]
            if rej:
                raise RuntimeError("render request rejected; see %s/render.log" % kn_render_root())
        time.sleep(poll)
    raise TimeoutError("render %s did not finish within %ss" % (job, timeout + 120))


def kn_stage_map(deck, n_images=None):
    """Map exported images to slides when rendering with stages=True.

    Keynote writes one image per build stage in slide order, so a slide with
    buildEventCount N contributes N+1 images and the LAST of each group is the fully
    built slide. Returns [{"slide", "builds", "first", "last"}] with 1-based indices.

    Raises if any slide's build count is UNKNOWN -- Keynote's own save (so any deck
    written by kn_duplicate_slides) omits buildEventCount and records only
    hasExplicitBuilds, and guessing would silently misattribute images. For such decks
    render WITHOUT stages: that already gives each slide's FINAL state, which is what
    layout review needs."""
    idx = kn_index(deck)
    unknown = [s["n"] for s in idx["slides"] if s.get("builds") is None]
    if unknown:
        raise ValueError(
            "build counts unavailable for slide(s) %s (Keynote-saved deck): cannot map "
            "stages to slides. Render without stages=True -- a default render is each "
            "slide's final built state." % unknown[:10])
    out, cursor = [], 1
    for s in idx["slides"]:
        n = s["builds"] + 1
        out.append({"slide": s["n"], "builds": s["builds"], "first": cursor,
                    "last": cursor + n - 1})
        cursor += n
    total = cursor - 1
    if n_images is not None and n_images != total:
        raise ValueError("stage map predicts %d images but %d were exported; "
                         "the builds-per-slide assumption is wrong for this deck"
                         % (total, n_images))
    return out


def kn_slide_ops(src, dst, delete=None, order=None):
    """Delete and/or reorder slides, writing a NEW deck at dst.

    Runs scripts/kn_slide_ops.py in the `keynote` env (keynote-parser's codec), which
    rewrites only KN.ShowArchive.slideTree.slides in Index/Document.iwa and copies every
    other zip member through byte-for-byte: fast on GB decks, no YAML, no media
    rewriting, build animations preserved.

    delete: slide numbers (1-based, as kn_index reports) to drop.
    order:  new sequence of slide numbers, e.g. [3, 1, 2]; a partial list is allowed and
            unnamed slides keep their relative order after the named ones.
    Deleted slides' archives remain as orphans, so the file does not shrink.
    Returns the new slide count. Always RENDER the result before trusting it."""
    src_r, dst_r = os.path.realpath(src), os.path.realpath(dst)
    _kn_new_output(src_r, dst_r)
    kn_preflight(src)
    spec = json.dumps({"delete": list(delete or []), "order": list(order or [])})
    res = json.loads(_kn_py("kn_slide_ops.py", src_r, dst_r, spec))
    got = kn_index(dst)["n_slides"]
    if got != res["n_slides"]:
        raise RuntimeError("wrote %d slides but the new deck reports %d" % (res["n_slides"], got))
    return got


def kn_deck_ops(src, dst, ops, timeout=1800, poll=2.0):
    """Structural edits performed by KEYNOTE, writing a NEW deck at dst.

    Deep-copying a slide's protobuf graph (fresh ids for every shape, style and build)
    is the risky part, so Keynote's own commands do it, through the render service queue.

    ops is a list of dicts, applied in order:
      {"op": "dupslide", "slide": 4, "count": 2}                  copies land at the END
      {"op": "text",  "slide": 1, "x": 80, "y": 600, "width": 700, "text": "Hello"}
      {"op": "image", "slide": 1, "x": 80, "y": 100, "width": 400, "height": 0,
                      "path": "/abs/path.png"}                    0 = keep natural size
      {"op": "dupitem", "slide": 2, "index": 1, "to_slide": 5}    copy an item across
      {"op": "delitem", "slide": 2, "index": 3}
      {"op": "copyslide", "deck": "/abs/other.key", "slide": 7}   (Keynote refuses; see docs)
      {"op": "line",  "slide": 1, "x1": 100, "y1": 200, "x2": 300, "y2": 250}
                      a Keynote line in the theme's default line style (leader lines)
    Coordinates are slide points (kn_index(..., geometry=True) reports the same units;
    the deck's canvas size is index["slide_size"]); floats are rounded to integers here.
    Text may contain "\\n" for a line break but no tabs. Images and source decks must
    live under kn_allowed_root() (~/thermofiles); the handler copies them into Keynote's
    container itself.

    The saved deck loses buildEventCount (Keynote writes only hasExplicitBuilds), so
    kn_stage_map will refuse on the result; builds themselves survive.
    ALWAYS render the result and look at it. Returns dst."""
    req_dir = os.path.join(kn_render_root(), "requests")
    if not os.path.isdir(req_dir):
        raise RuntimeError("render queue missing (%s); is keynote-render installed?" % req_dir)
    if not ops:
        raise ValueError("no operations given")
    src_r, dst_r = os.path.realpath(src), os.path.abspath(dst)
    _kn_new_output(src_r, dst_r)
    for p_ in (src_r, dst_r):
        if not _kn_in_allowed(p_):
            raise ValueError("the render service only works under %s: %s" % (kn_allowed_root(), p_))
    kn_preflight(src)
    norm = []
    for o in ops:
        o = dict(o)
        for k, v in o.items():
            if k in ("path", "deck"):
                o[k] = os.path.realpath(os.path.expanduser(str(v)))
                if not _kn_in_allowed(o[k]):
                    raise ValueError("op %s: %s must be under %s" % (o.get("op"), o[k], kn_allowed_root()))
            elif k not in ("op", "text") and isinstance(v, float):
                o[k] = int(round(v))
        norm.append(o)
    ops = norm
    job = "d%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    tmp = os.path.join(kn_render_root(), ".%s.tmp" % job)
    with open(tmp, "w") as fh:
        json.dump({"job": job, "action": "duplicate", "input": src_r, "ops": list(ops),
                   "output": dst_r, "timeout": int(timeout)}, fh)
    os.replace(tmp, os.path.join(req_dir, job + ".json"))
    try:
        os.utime(req_dir, None)
    except OSError:
        pass
    status = os.path.join(kn_render_root(), "status", job + ".json")
    deadline = time.time() + timeout + 120
    while time.time() < deadline:
        if os.path.exists(status):
            st = json.load(open(status))
            if st["state"] == "done":
                if not os.path.exists(dst_r):
                    raise RuntimeError("handler reported done but %s is missing" % dst_r)
                return dst_r
            if st["state"] == "error":
                raise RuntimeError("deck ops %s failed: %s" % (job, st.get("error")))
        else:
            rej = [f for f in os.listdir(os.path.join(kn_render_root(), "rejected"))
                   if f.startswith(job)]
            if rej:
                raise RuntimeError("request rejected; see %s/render.log" % kn_render_root())
        time.sleep(poll)
    raise TimeoutError("deck ops %s did not finish within %ss" % (job, timeout + 120))


def kn_duplicate_slides(src, dst, spec, timeout=1800, poll=2.0):
    """Duplicate whole slides. spec "3x2" = two copies of slide 3; "3x2,7x1" adds one of
    slide 7. Copies are APPENDED AT THE END (verified), so existing numbering is
    unchanged -- follow with kn_slide_ops(order=...) to place them."""
    ops = []
    for part in spec.split(","):
        n, _, k = part.partition("x")
        ops.append({"op": "dupslide", "slide": int(n), "count": int(k)})
    return kn_deck_ops(src, dst, ops, timeout=timeout, poll=poll)


def kn_add_text(src, dst, slide, text, x, y, width, **kw):
    """Add one text box to a slide. Coordinates and width in slide points."""
    return kn_deck_ops(src, dst, [{"op": "text", "slide": int(slide), "x": int(x),
                                   "y": int(y), "width": int(width), "text": text}], **kw)


def kn_add_image(src, dst, slide, path, x, y, width=0, height=0, **kw):
    """Add one image to a slide. width/height 0 keeps the image's natural size."""
    return kn_deck_ops(src, dst, [{"op": "image", "slide": int(slide), "x": int(x),
                                   "y": int(y), "width": int(width), "height": int(height),
                                   "path": os.path.realpath(path)}], **kw)


def kn_duplicate_item(src, dst, slide, index, to_slide, **kw):
    """Copy one item onto another slide. NOTE: Keynote 12.2.1 refuses item copies
    (-1717); this reports that failure. Kept so a later Keynote can be tested."""
    return kn_deck_ops(src, dst, [{"op": "dupitem", "slide": int(slide), "index": int(index),
                                   "to_slide": int(to_slide)}], **kw)


def kn_merge_slides(src, dst, from_deck, slides):
    """Copy slides from another deck into this one, writing a NEW deck at dst.

    This is the file-level equivalent of dragging slides between presentations, and the
    only one available: Keynote's own `duplicate` refuses cross-document copies (-1717 /
    invalid reference), and `make image slides` flattens slides to pictures.

    Each merged slide's OWN objects (drawables, text, builds) are copied with fresh
    identifiers into a new component; the styles they use are referenced where they
    already live in the target, which is what "keep source formatting" means here. So the
    decks must share a theme lineage -- derived from the same original, or the same theme
    with the same style object ids. A foreign theme raises with the unresolvable styles
    listed rather than producing a deck that renders wrong.

    Media is matched by content digest: identical bytes already in the target are
    referenced, never re-registered. This is load-bearing, not an optimisation -- a second
    `datas` entry whose digest duplicates an existing one makes Keynote crash on open.

    slides: source slide numbers, 1-based as kn_index reports them, e.g. [20, 21].
            Merged slides are appended in that order; reorder afterwards with
            kn_slide_ops(order=...).
    Returns the merge report: per-slide object/reference/media counts and the validator's
    reference-integrity checks. Always RENDER the result before trusting it."""
    src_r, dst_r, from_r = (os.path.realpath(p) for p in (src, dst, from_deck))
    _kn_new_output(src_r, dst_r)
    kn_preflight(src)
    kn_preflight(from_deck)
    nums = [int(n) for n in slides]
    if not nums:
        raise ValueError("no slides given")
    n_from = kn_index(from_deck)["n_slides"]
    bad = [n for n in nums if not 1 <= n <= n_from]
    if bad:
        raise ValueError("slides %s outside %s (1-%d)" % (bad, os.path.basename(from_deck), n_from))
    before = kn_index(src)["n_slides"]
    res = json.loads(_kn_py("kn_merge.py", src_r, from_r, dst_r, json.dumps(nums)))
    if res.get("unresolved_styles"):
        raise RuntimeError("source styles absent from the target (the decks do not share "
                           "a theme lineage): %s" % json.dumps(res["unresolved_styles"]))
    got = kn_index(dst)["n_slides"]
    if got != before + len(nums):
        raise RuntimeError("expected %d slides, the new deck reports %d"
                           % (before + len(nums), got))
    if res.get("media_not_found_in_source") or res.get("n_missing_media"):
        raise RuntimeError("media did not land: %s" % json.dumps(
            {k: res[k] for k in ("media_not_found_in_source", "n_missing_media")}))
    res["n_slides"] = got
    return res


def kn_contact_sheet(images, out_path, cols=4, thumb_w=480, start=1):
    """Tile slide images into one labelled PNG for a whole-deck overview (runs in the
    keynote-kit env, so the calling kernel needs no Pillow)."""
    if not images:
        raise ValueError("no images")
    return _kn_py("kn_contact_sheet.py", out_path, cols, thumb_w, start, *images).strip()


def kn_offslide(index, slide_n, margin=2.0):
    """Shapes on a slide (needs kn_index(..., geometry=True)) whose box extends past the
    slide edge. Full-bleed images do this on purpose; text boxes usually should not.
    Group children are in group coordinates, so check those visually."""
    W, H = index["slide_size"]
    s = index["slides"][slide_n - 1]
    out = []
    for sh in s.get("shapes", []):
        if None in (sh["x"], sh["y"], sh["w"], sh["h"]):
            continue
        if (sh["x"] < -margin or sh["y"] < -margin or
                sh["x"] + sh["w"] > W + margin or sh["y"] + sh["h"] > H + margin):
            out.append(sh)
    return out


def kn_add_line(src, dst, slide, x1, y1, x2, y2, **kw):
    """Add one Keynote line (e.g. a leader line from a label to a mark) in the theme's
    default line style; coordinates in slide points. Restyle by hand in Keynote if needed:
    AppleScript cannot set a line's colour, width or arrowheads."""
    return kn_deck_ops(src, dst, [{"op": "line", "slide": int(slide), "x1": x1, "y1": y1,
                                   "x2": x2, "y2": y2}], **kw)


def kn_slide_text(src, dst, edits):
    """Per-slide text/geometry edits (scripts/kn_slide_text.py) into a NEW deck. `edits` is
    the list documented there and in SKILL.md (find/replace, settext, setlist, geom, zback,
    declare); `file` is the slide's internal file from kn_index. Returns the report."""
    src_r, dst_r = os.path.realpath(src), os.path.realpath(dst)
    _kn_new_output(src_r, dst_r)
    kn_preflight(src)
    spec = os.path.join(os.path.dirname(dst_r), ".kn_edits_%s.json" % uuid.uuid4().hex[:8])
    with open(spec, "w") as fh:
        json.dump(list(edits), fh)
    try:
        return json.loads(_kn_py("kn_slide_text.py", src_r, dst_r, spec))
    finally:
        os.remove(spec)


def kn_text_styles(src, dst, spec):
    """Add paragraph-style variations (font, size, colour, weight) to a deck's stylesheet,
    writing a NEW deck (scripts/kn_text_styles.py). Returns {key: style id}; apply with
    kn_slide_text's `declare` then `settext ... para_style=<id>`."""
    src_r, dst_r = os.path.realpath(src), os.path.realpath(dst)
    _kn_new_output(src_r, dst_r)
    kn_preflight(src)
    path = os.path.join(os.path.dirname(dst_r), ".kn_styles_%s.json" % uuid.uuid4().hex[:8])
    with open(path, "w") as fh:
        json.dump(list(spec), fh)
    try:
        return json.loads(_kn_py("kn_text_styles.py", src_r, dst_r, path))
    finally:
        os.remove(path)


def kn_pdf_png(pdf, out_png, dpi=150, page=1):
    """Rasterise one page of a (figure) PDF to PNG with poppler from the keynote-kit env,
    for looking at vector figures before they go on a slide. Returns out_png."""
    base = os.path.splitext(out_png)[0]
    p = subprocess.run([os.path.join(kn_bin(), "pdftoppm"), "-png", "-r", str(int(dpi)),
                        "-f", str(page), "-l", str(page), "-singlefile", pdf, base],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("pdftoppm failed: %s" % p.stderr[-1000:])
    return base + ".png"


def kn_build(spec, output=None, manifest=None, render=True, cwd=None, timeout=7200):
    """Build a deck from a YAML spec (scripts/kn_build.py; spec format in its docstring and
    SKILL.md). Relative paths resolve against the spec's `base_dir` or `cwd` (default: the
    spec file's directory's parent, i.e. the repository root for deck/deck.yaml).
    output/manifest override the spec (use them for test builds). Returns the build report."""
    spec = os.path.realpath(os.path.expanduser(spec))
    args = [spec] + (["--output", output] if output else []) + \
        (["--manifest", manifest] if manifest else []) + ([] if render else ["--no-render"])
    p = subprocess.run([os.path.join(kn_bin(), "python"),
                        os.path.join(kn_skill_dir(), "scripts", "kn_build.py")] + args,
                       capture_output=True, text=True, timeout=timeout,
                       cwd=cwd or os.path.dirname(os.path.dirname(spec)),
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                                KN_SKILL_DIR=kn_skill_dir()))
    if p.returncode != 0:
        raise RuntimeError("kn_build failed: %s" % (p.stderr or p.stdout)[-3000:])
    return json.loads(p.stdout.strip().splitlines()[-1])


def kn_to_workspace(paths, dest="keynote_renders"):
    """Copy files (renders, contact sheets) into a folder under the CURRENT directory and
    return the relative paths. Open-Science's host.viewImage({path}) and artifact tools take
    paths relative to the execution workspace, while renders land in the render service's
    folder; call this from the python kernel, then view in the JS REPL with the same
    relative path."""
    import shutil
    if isinstance(paths, str):
        paths = [paths]
    os.makedirs(dest, exist_ok=True)
    out = []
    for p in paths:
        parent = os.path.basename(os.path.dirname(p))
        name = "%s_%s" % (parent, os.path.basename(p)) if parent.startswith(("r2", "d2")) else os.path.basename(p)
        shutil.copy2(p, os.path.join(dest, name))
        out.append(os.path.join(dest, name))
    return out
