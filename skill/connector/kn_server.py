#!/usr/bin/env python3
"""keynote-kit: stdio MCP server (stdlib only) exposing the `keynote` skill's helpers to
Open-Science agents.

Why a connector: Open-Science's Python/R kernels are sandboxed (remapped HOME, no access to
the skill folder or to ~/thermofiles without per-project grants), so the helpers run here,
outside the sandbox, as the user, and agents call them from the JS REPL with
`await host.mcp('keynote-kit', '<tool>', {...})`.

Open-Science drops a connector call that takes longer than 60 s, so every tool that can run
long is a job: it returns its result if done within `wait_seconds` (max 40), else
{status:'running', job_id} for job_wait. Run with the keynote-kit env python.
"""
import json
import os
import shutil
import sys
import threading
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
KIT = os.path.expanduser(os.environ.get("KN_KIT_DIR", "~/thermofiles/keynote-kit"))
NS = {"__name__": "kn_kernel", "KN_SKILL_DIR": SKILL}
exec(compile(open(os.path.join(SKILL, "kernel.py")).read(), os.path.join(SKILL, "kernel.py"), "exec"), NS)
kn = type("kn", (), {k: staticmethod(v) for k, v in NS.items() if k.startswith(("kn_", "_kn"))})

VERSION = "1.0.0"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_WAIT = 40.0
OUT_LOCK = threading.Lock()
JOBS = {}
JOBS_LOCK = threading.Lock()
DECK_LOCK = threading.Lock()     # one Keynote-service request at a time from this process

INSTRUCTIONS = (
    "Keynote deck helpers (`keynote` skill): index/find/replace, per-slide text, slide ops, "
    "Keynote ops (duplicate, add text/image/line), merge, render through the user's "
    "keynote-render service, contact sheets, spec-driven deck builds. Every edit writes a NEW "
    "deck; originals and protected folders are never written. Load the `keynote` skill first. "
    "Long tools return {status:'running', job_id}: call job_wait until done.")


def log(msg):
    try:
        d = os.path.join(KIT, "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "keynote-kit.log"), "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg.rstrip() + "\n")
    except Exception:
        pass


def send(obj):
    data = json.dumps(obj, ensure_ascii=False, default=str)
    with OUT_LOCK:
        sys.stdout.write(data + "\n")
        sys.stdout.flush()


# ---------- jobs ----------

def jobs_dir():
    d = os.path.join(KIT, "jobs")
    os.makedirs(d, exist_ok=True)
    return d


def persist_job(j):
    try:
        rec = {k: j[k] for k in ("id", "tool", "status", "started", "finished", "result", "error") if k in j}
        tmp = os.path.join(jobs_dir(), ".%s.tmp" % j["id"])
        with open(tmp, "w") as fh:
            json.dump(rec, fh, default=str)
        os.replace(tmp, os.path.join(jobs_dir(), j["id"] + ".json"))
        cutoff = time.time() - 7 * 86400
        for f in os.listdir(jobs_dir()):
            p = os.path.join(jobs_dir(), f)
            if f.endswith(".json") and os.path.getmtime(p) < cutoff:
                os.remove(p)
    except Exception as e:
        log("persist_job failed: %s" % e)


def err(e):
    return {"status": "error", "detail": "%s: %s" % (type(e).__name__, str(e)[:1500])}


def job_view(j):
    out = {"job_id": j["id"], "tool": j["tool"], "status": j["status"],
           "elapsed_s": round((j.get("finished") or time.time()) - j["started"], 1)}
    if j["status"] == "done":
        out["result"] = j["result"]
    elif j["status"] == "error":
        out["error"] = j["error"]
    else:
        out["next"] = "call job_wait with this job_id (timeout_seconds <= 40) until status is done or error"
    return out


def start_job(tool, fn, wait):
    j = {"id": "job-" + uuid.uuid4().hex[:12], "tool": tool, "status": "running",
         "started": time.time(), "done_evt": threading.Event()}

    def run():
        try:
            j["result"] = fn()
            j["status"] = "done"
        except Exception as e:
            j["status"] = "error"
            j["error"] = err(e)
            log("%s failed: %s" % (tool, traceback.format_exc()[-2000:]))
        j["finished"] = time.time()
        persist_job(j)
        j["done_evt"].set()

    with JOBS_LOCK:
        JOBS[j["id"]] = j
    threading.Thread(target=run, daemon=True).start()
    j["done_evt"].wait(max(0.0, min(float(wait if wait is not None else MAX_WAIT), MAX_WAIT)))
    if j["status"] == "done":
        return j["result"]
    if j["status"] == "error":
        return dict(job_view(j), status="error")
    return job_view(j)


def t_job_wait(a):
    jid = a["job_id"]
    j = JOBS.get(jid)
    if not j:
        p = os.path.join(jobs_dir(), jid + ".json")
        if os.path.exists(p):
            return json.load(open(p))
        return {"status": "unknown_job", "detail": "no such job (the connector may have restarted; rerun the tool)"}
    j["done_evt"].wait(max(0.0, min(float(a.get("timeout_seconds", MAX_WAIT)), MAX_WAIT)))
    return job_view(j)


def t_jobs(a):
    return [job_view(j) for j in JOBS.values()]


# ---------- helpers ----------

def absp(p):
    return os.path.abspath(os.path.expanduser(str(p)))


def out_path(a, src, suffix):
    """`dst` if given, else a fresh path in _keynote_work."""
    return absp(a["dst"]) if a.get("dst") else kn.kn_new_copy_path(src, suffix)


def copy_to(paths, dest_dir):
    """Copy files into dest_dir (normally the session workspace) -> {abs, rel} pairs, rel to
    the workspace root being dest_dir's parent-most 'data' or dest_dir itself."""
    dest = absp(dest_dir)
    root = os.path.realpath(os.path.expanduser("~/thermofiles"))
    if not os.path.realpath(dest).startswith(root + os.sep):
        raise ValueError("to_workspace must be under ~/thermofiles (pass the REPL's process.cwd() + '/<folder>')")
    os.makedirs(dest, exist_ok=True)
    out = []
    for p in paths:
        parent = os.path.basename(os.path.dirname(p))
        name = ("%s_%s" % (parent, os.path.basename(p))) if parent.startswith(("r2", "d2")) else os.path.basename(p)
        shutil.copy2(p, os.path.join(dest, name))
        out.append(os.path.join(dest, name))
    return out


def service_status():
    import subprocess
    rr = kn.kn_render_root()
    req = os.path.join(rr, "requests")
    pending = sorted(f for f in os.listdir(req) if f.endswith(".json")) if os.path.isdir(req) else None
    p = subprocess.run(["/bin/launchctl", "print", "gui/%d/local.keynote-render" % os.getuid()],
                       capture_output=True, text=True)
    loaded = p.returncode == 0
    prog = next((ln.split("=", 1)[1].strip() for ln in p.stdout.splitlines()
                 if ln.strip().startswith("program =")), None)
    tail = []
    try:
        with open(os.path.join(rr, "render.log")) as fh:
            tail = fh.read().splitlines()[-3:]
    except OSError:
        pass
    oldest = None
    if pending:
        oldest = round(time.time() - min(os.path.getmtime(os.path.join(req, f)) for f in pending))
    note = None
    if pending and oldest and oldest > 60:
        note = ("requests are waiting unclaimed: the service is probably blocked on a macOS "
                "permission prompt (python3.12) or a Keynote dialog; ask the user to look for it")
    return {"launchagent_loaded": loaded, "service_python": prog, "queue": req,
            "pending_requests": pending, "oldest_pending_s": oldest, "render_log_tail": tail,
            "note": note}


# ---------- tools ----------

def t_status(a):
    b = kn.kn_bin()
    return {"skill_dir": kn.kn_skill_dir(), "kn_bin": b,
            "keynote_parser": os.path.exists(os.path.join(b, "keynote-parser")),
            "deck_root": kn.kn_deck_root(), "work_dir": kn.kn_work_dir(),
            "allowed_root": kn.kn_allowed_root(), "protected": list(kn.kn_protected_dirs()),
            "service": service_status()}


def t_index(a):
    return kn.kn_index(absp(a["deck"]), geometry=bool(a.get("geometry")))


def t_find(a):
    return kn.kn_find(absp(a["deck"]), a["pattern"], notes=bool(a.get("notes")), regex=bool(a.get("regex")))


def t_new_copy_path(a):
    return kn.kn_new_copy_path(absp(a["src"]), a.get("suffix", "edit"))


def t_replace(a):
    src = absp(a["src"])
    dst = out_path(a, src, "edit")
    return {"dst": dst, "report": kn.kn_replace(src, dst, [tuple(p) for p in a["pairs"]],
                                                regex=bool(a.get("regex")))}


def t_slide_text(a):
    src = absp(a["src"])
    dst = out_path(a, src, "text")
    return {"dst": dst, "report": kn.kn_slide_text(src, dst, a["edits"])}


def t_text_styles(a):
    src = absp(a["src"])
    dst = out_path(a, src, "styles")
    return {"dst": dst, "style_ids": kn.kn_text_styles(src, dst, a["spec"])}


def t_slide_ops(a):
    src = absp(a["src"])
    dst = out_path(a, src, "ops")
    return start_job("slide_ops", lambda: {"dst": dst, "n_slides": kn.kn_slide_ops(
        src, dst, delete=a.get("delete"), order=a.get("order"))}, a.get("wait_seconds"))


def keynote_job(tool, a, suffix, ops):
    src = absp(a["src"])
    dst = out_path(a, src, suffix)

    def run():
        with DECK_LOCK:
            return {"dst": kn.kn_deck_ops(src, dst, ops)}
    return start_job(tool, run, a.get("wait_seconds"))


def t_deck_ops(a):
    return keynote_job("deck_ops", a, "ops", a["ops"])


def t_duplicate_slides(a):
    ops = []
    for part in a["spec"].split(","):
        n, _, k = part.partition("x")
        ops.append({"op": "dupslide", "slide": int(n), "count": int(k)})
    return keynote_job("duplicate_slides", a, "dup", ops)


def t_add_text(a):
    return keynote_job("add_text", a, "text", [{"op": "text", "slide": a["slide"], "x": a["x"], "y": a["y"],
                                                "width": a["width"], "text": a["text"]}])


def t_add_image(a):
    return keynote_job("add_image", a, "img", [{"op": "image", "slide": a["slide"], "x": a["x"], "y": a["y"],
                                                "width": a.get("width", 0), "height": a.get("height", 0),
                                                "path": a["path"]}])


def t_add_line(a):
    return keynote_job("add_line", a, "line", [{"op": "line", "slide": a["slide"], "x1": a["x1"],
                                                "y1": a["y1"], "x2": a["x2"], "y2": a["y2"]}])


def t_merge_slides(a):
    src = absp(a["src"])
    dst = out_path(a, src, "merged")
    return start_job("merge_slides", lambda: dict(kn.kn_merge_slides(src, dst, absp(a["from_deck"]),
                                                                     a["slides"]), dst=dst),
                     a.get("wait_seconds"))


def t_render(a):
    deck = absp(a["deck"])

    def run():
        with DECK_LOCK:
            imgs = kn.kn_render(deck, fmt=a.get("fmt", "png"), stages=bool(a.get("stages")),
                                timeout=int(a.get("timeout", 900)))
        out = {"outputs": imgs, "n": len(imgs)}
        idx = kn.kn_index(deck)
        out["shown_slides"] = [s["n"] for s in idx["slides"] if not s["skipped"]]
        if a.get("to_workspace"):
            out["workspace_copies"] = copy_to(imgs, a["to_workspace"])
        if a.get("contact_sheet") and a.get("fmt", "png") != "pdf":
            dest = absp(a.get("to_workspace") or os.path.dirname(imgs[0]))
            os.makedirs(dest, exist_ok=True)
            sheet = os.path.join(dest, "contact_sheet_%s.png" % os.path.basename(os.path.dirname(imgs[0])))
            out["contact_sheet"] = kn.kn_contact_sheet(imgs, sheet, cols=int(a.get("cols", 4)))
        return out
    return start_job("render", run, a.get("wait_seconds"))


def t_stage_map(a):
    return kn.kn_stage_map(absp(a["deck"]), a.get("n_images"))


def t_contact_sheet(a):
    return {"path": kn.kn_contact_sheet([absp(p) for p in a["images"]], absp(a["out_path"]),
                                        cols=int(a.get("cols", 4)), start=int(a.get("start", 1)))}


def t_offslide(a):
    idx = kn.kn_index(absp(a["deck"]), geometry=True)
    slides = a.get("slides") or [s["n"] for s in idx["slides"]]
    return {str(n): kn.kn_offslide(idx, n, margin=float(a.get("margin", 2.0))) for n in slides}


def t_pdf_png(a):
    return {"path": kn.kn_pdf_png(absp(a["pdf"]), absp(a["out_png"]), dpi=int(a.get("dpi", 150)),
                                  page=int(a.get("page", 1)))}


def t_build(a):
    def run():
        with DECK_LOCK:
            rep = kn.kn_build(absp(a["spec"]), output=absp(a["output"]) if a.get("output") else None,
                              manifest=absp(a["manifest"]) if a.get("manifest") else None,
                              render=a.get("render", True) is not False,
                              cwd=absp(a["cwd"]) if a.get("cwd") else None)
        if a.get("to_workspace") and rep.get("contact_sheet"):
            rep["workspace_copies"] = copy_to([rep["contact_sheet"]], a["to_workspace"])
        return rep
    return start_job("build", run, a.get("wait_seconds"))


def t_to_workspace(a):
    return {"paths": copy_to([absp(p) for p in a["paths"]], a["dest_dir"])}


S = lambda **props: {"type": "object", "properties": props, "additionalProperties": False}  # noqa: E731
STR = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}
INTS = {"type": "array", "items": {"type": "integer"}}
STRS = {"type": "array", "items": {"type": "string"}}
WAIT = {"type": "number", "description": "seconds to wait inline before returning a job_id (max 40, default 40)"}
DECK = {"type": "string", "description": "absolute path of a .key deck (under ~/thermofiles)"}
SRC = {"type": "string", "description": "absolute path of the input deck (never modified)"}
DST = {"type": "string", "description": "absolute path of the NEW output deck; default: a fresh path in teaching/_keynote_work"}
WSD = {"type": "string", "description": "absolute folder to copy results into, normally the REPL's process.cwd() + '/keynote_renders' (then host.viewImage({path: 'keynote_renders/<file>'}))"}

TOOLS = [
    ("status", t_status, True, "Health check: env, paths, render service (LaunchAgent loaded, pending requests; a request waiting > 60 s usually means a macOS permission prompt or Keynote dialog on the user's screen).", S()),
    ("index", t_index, True, "Ordered slides: n, internal file, skipped, builds, body text, notes; geometry=true adds shapes (type, x, y, w, h in points) and slide_size.", dict(S(deck=DECK, geometry=BOOL), required=["deck"])),
    ("find", t_find, True, "Slides whose text (or notes) matches: [[slide_n, text], ...].", dict(S(deck=DECK, pattern=STR, notes=BOOL, regex=BOOL), required=["deck", "pattern"])),
    ("new_copy_path", t_new_copy_path, True, "A fresh timestamped output path in teaching/_keynote_work.", dict(S(src=SRC, suffix=STR), required=["src"])),
    ("replace", t_replace, False, "Deck-wide literal text replace into a NEW deck. pairs: [[find, replace], ...]. Cannot change a storage's number of lines (use slide_text). Empty report = nothing matched.",
     dict(S(src=SRC, dst=DST, pairs={"type": "array", "items": STRS}, regex=BOOL), required=["src", "pairs"])),
    ("slide_text", t_slide_text, False, "Per-slide edits into a NEW deck (list of edits, see SKILL.md): find/replace, settext (+para_style, char_runs), setlist, geom (x,y,w,h; w/h also resize the text outline), zback, declare.",
     dict(S(src=SRC, dst=DST, edits={"type": "array", "items": {"type": "object"}}), required=["src", "edits"])),
    ("text_styles", t_text_styles, False, "Add paragraph-style variations (font, size, colour, bold) to the stylesheet of a NEW deck; returns style_ids {key: id}.",
     dict(S(src=SRC, dst=DST, spec={"type": "array", "items": {"type": "object"}}), required=["src", "spec"])),
    ("slide_ops", t_slide_ops, False, "Delete and/or reorder slides into a NEW deck (file level; builds kept).", dict(S(src=SRC, dst=DST, delete=INTS, order=INTS, wait_seconds=WAIT), required=["src"])),
    ("deck_ops", t_deck_ops, False, "Keynote ops in ONE pass into a NEW deck: dupslide{slide,count} (copies appended at end), text{slide,x,y,width,text}, image{slide,x,y,width,height,path}, line{slide,x1,y1,x2,y2}, delitem{slide,index}, dupitem, copyslide. Floats rounded.",
     dict(S(src=SRC, dst=DST, ops={"type": "array", "items": {"type": "object"}}, wait_seconds=WAIT), required=["src", "ops"])),
    ("duplicate_slides", t_duplicate_slides, False, "Duplicate slides via Keynote: spec '3x2' = two copies of slide 3 ('3x2,7x1'); copies appended at the end.", dict(S(src=SRC, dst=DST, spec=STR, wait_seconds=WAIT), required=["src", "spec"])),
    ("add_text", t_add_text, False, "Add one text box (Keynote).", dict(S(src=SRC, dst=DST, slide=INT, text=STR, x=NUM, y=NUM, width=NUM, wait_seconds=WAIT), required=["src", "slide", "text", "x", "y", "width"])),
    ("add_image", t_add_image, False, "Add one image from a file (PNG/JPEG/PDF; PDF stays vector); width/height 0 = natural size.", dict(S(src=SRC, dst=DST, slide=INT, path=STR, x=NUM, y=NUM, width=NUM, height=NUM, wait_seconds=WAIT), required=["src", "slide", "path", "x", "y"])),
    ("add_line", t_add_line, False, "Add one Keynote line (theme default style; colour/width/arrows are not scriptable).", dict(S(src=SRC, dst=DST, slide=INT, x1=NUM, y1=NUM, x2=NUM, y2=NUM, wait_seconds=WAIT), required=["src", "slide", "x1", "y1", "x2", "y2"])),
    ("merge_slides", t_merge_slides, False, "Copy slides from another deck with the same theme lineage into a NEW deck (appended).", dict(S(src=SRC, dst=DST, from_deck=DECK, slides=INTS, wait_seconds=WAIT), required=["src", "from_deck", "slides"])),
    ("render", t_render, True, "Export a deck through the keynote-render service: PNG per (non-skipped) slide, final build state; stages=true for every build stage; fmt pdf for one PDF. to_workspace copies the images for host.viewImage; contact_sheet=true adds an overview grid. shown_slides maps image k to slide numbers.",
     dict(S(deck=DECK, fmt={"type": "string", "enum": ["png", "jpeg", "pdf"]}, stages=BOOL, timeout=INT, to_workspace=WSD, contact_sheet=BOOL, cols=INT, wait_seconds=WAIT), required=["deck"])),
    ("stage_map", t_stage_map, True, "With a stages render: which image indices belong to which slide.", dict(S(deck=DECK, n_images=INT), required=["deck"])),
    ("contact_sheet", t_contact_sheet, False, "Tile images into one labelled PNG.", dict(S(images=STRS, out_path=STR, cols=INT, start=INT), required=["images", "out_path"])),
    ("offslide", t_offslide, True, "Shapes crossing the slide edge, per slide.", dict(S(deck=DECK, slides=INTS, margin=NUM), required=["deck"])),
    ("pdf_png", t_pdf_png, False, "Rasterise one page of a PDF (figure) to PNG to look at it.", dict(S(pdf=STR, out_png=STR, dpi=INT, page=INT), required=["pdf", "out_png"])),
    ("build", t_build, False, "Build a deck from a YAML spec (see SKILL.md): templates from the user's deck, pipeline figure PDFs, detached labels/boxes/lines as editable Keynote elements, text and notes from pipeline tables; renders, contact sheet, manifest. output/manifest override the spec (test builds). Relative spec paths resolve against base_dir or cwd (default: the spec's folder's parent).",
     dict(S(spec=STR, output=STR, manifest=STR, render=BOOL, cwd=STR, to_workspace=WSD, wait_seconds=WAIT), required=["spec"])),
    ("to_workspace", t_to_workspace, False, "Copy files (renders, decks, sheets) into a workspace folder, e.g. for host.viewImage or write_artifact_file.", dict(S(paths=STRS, dest_dir=WSD), required=["paths", "dest_dir"])),
    ("job_wait", t_job_wait, True, "Wait (<= 40 s) for a running job; returns its result when done.", dict(S(job_id=STR, timeout_seconds=NUM), required=["job_id"])),
    ("jobs", t_jobs, True, "List jobs started by this connector process.", S()),
]
BY_NAME = {t[0]: t for t in TOOLS}


def tool_list():
    return [{"name": n, "description": d, "inputSchema": schema,
             "annotations": {"readOnlyHint": ro, "destructiveHint": False, "openWorldHint": False}}
            for n, _, ro, d, schema in TOOLS]


def handle_call(rid, params):
    name = params.get("name")
    args = params.get("arguments") or {}
    t = BY_NAME.get(name)
    if not t:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown tool %s" % name}})
        return
    schema = t[4]
    missing = [k for k in schema.get("required", []) if args.get(k) in (None, "", [])]
    unknown = [k for k in args if k not in schema.get("properties", {})]
    if missing or unknown:
        res = {"status": "error", "detail": ("missing required argument(s): %s. " % ", ".join(missing) if missing else "")
               + ("unknown argument(s): %s" % ", ".join(unknown) if unknown else "")}
        send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps(res)}], "isError": True}})
        return
    try:
        res = t[1](args)
        is_err = isinstance(res, dict) and res.get("job_id") and res.get("status") == "error"
    except Exception as e:
        res = err(e)
        is_err = True
        log("%s failed: %s" % (name, traceback.format_exc()[-2000:]))
    text = json.dumps(res, ensure_ascii=False, default=str)
    send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": bool(is_err)}})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            method, rid = m.get("method"), m.get("id")
            if method == "initialize":
                want = (m.get("params") or {}).get("protocolVersion")
                send({"jsonrpc": "2.0", "id": rid, "result": {
                    "protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "keynote-kit", "version": VERSION},
                    "instructions": INSTRUCTIONS}})
            elif method == "ping":
                send({"jsonrpc": "2.0", "id": rid, "result": {}})
            elif method == "tools/list":
                send({"jsonrpc": "2.0", "id": rid, "result": {"tools": tool_list()}})
            elif method == "tools/call":
                threading.Thread(target=handle_call, args=(rid, m.get("params") or {}), daemon=True).start()
            elif method in ("resources/list", "prompts/list"):
                send({"jsonrpc": "2.0", "id": rid, "result": {method.split("/")[0]: []}})
            elif rid is not None and method:
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found: %s" % method}})


if __name__ == "__main__":
    main()
