---
name: keynote
displayName: Keynote decks
description: "Read, edit, build and visually check Apple Keynote (.key) decks: index slides, find/replace text, per-slide text and geometry, delete/reorder/duplicate/merge slides, add text boxes, images and lines, render slides to PNG/PDF through the user's keynote-render service and inspect them. Also builds talk/seminar decks from pipeline figures (vector PDFs) onto templates from the user's own decks, with every label and explanatory text as an editable Keynote element, so the deck rebuilds when the figures change. Use for ANY task involving a .key file, Keynote, slides, a slide deck, a talk, lecture or seminar presentation, or slide figures. For a brand-new deck with no Keynote template, python-pptx is the fallback."
metadata:
  ported_from: "Claude Science skill keynote-files v1.1 (knobot, 2026-10-27), ported to Open-Science 2026-12-27"
---

# Keynote decks

Work on decks as FILES, with Keynote doing only what needs Keynote (duplicating slides, adding
items, exporting images) through the user's **keynote-render** service: a LaunchAgent that watches
a request folder, works on a clone of the deck inside Keynote's own container and writes results
back. Never drive Keynote yourself with osascript/JXA: the service is the tested path, it never
opens an original, and it reports a blocking dialog instead of hanging.

## Setup in Open-Science: the `keynote-kit` connector

The notebook's Python/R kernels are sandboxed (remapped HOME, no access to this skill's folder or
to `~/thermofiles` without grants), so all helpers run in the **`keynote-kit` connector**, outside
the sandbox. Call it from the JS control REPL (`repl_execute`). Define this once per session:

```js
globalThis.kk = async (tool, args = {}) => {
  let r = await host.mcp('keynote-kit', tool, args); const t0 = Date.now();
  while (r && r.status === 'running' && r.job_id && Date.now() - t0 < 25 * 60e3)
    r = await host.mcp('keynote-kit', 'job_wait', { job_id: r.job_id, timeout_seconds: 40 });
  return r && r.job_id && r.status === 'done' ? r.result : r;
};
const WS = process.cwd();                       // this session's workspace (absolute)
```

Long tools (render, deck_ops, duplicate/add_*, slide_ops, merge, build) are jobs; `kk` waits them
out. Failures throw `connector_tool_error` with a JSON `detail`. Start with `await kk('status')`:
it reports the env, paths and the render service (a request pending > 60 s = a macOS permission
prompt or Keynote dialog on the user's screen: ask the user to deal with it). If the connector is
missing, it is `~/.open-science/skills/personal/keynote/connector/kn_server.py` run by
`~/thermofiles/keynote-kit/env/bin/python3.12`.

All paths are ABSOLUTE (`~` is expanded by the connector, as the real user). Every editing tool
takes `src` and an optional `dst` (default: a fresh file in `teaching/_keynote_work/`) and returns
`{dst, ...}`; chain on `dst`.

| what | where |
|---|---|
| keynote-parser env (`KN_BIN`) | `~/thermofiles/keynote-kit/env` (rebuild from `~/thermofiles/keynote-kit/environment.yml`) |
| render service source + installer | `~/thermofiles/keynote-kit/service/` (`install.sh`; the user runs it) |
| deck root | `~/thermofiles/teaching`: the user's decks; `_keynote_work/` scratch; `_keynote_render/` queue, renders, `render.log` |
| service scope | `~/thermofiles`: decks, images and outputs must be under it |
| protected | `~/thermofiles/teaching/pastslides`, `~/thermofiles/0-claudesci`: never written |
| connector log / jobs | `~/thermofiles/keynote-kit/logs/`, `~/thermofiles/keynote-kit/jobs/` |

Nothing lives on the internal SSD and nothing depends on `~/.claude-science`.

**Looking at renders.** `host.viewImage({path})` takes paths relative to the workspace, so pass
`to_workspace: WS + '/keynote_renders'` to `render` (or use `to_workspace`), then
`await host.viewImage({path: 'keynote_renders/<file>'})` (crop to zoom). Use the paths the tool
RETURNS (`workspace_copies`, `paths`): copied renders are renamed `<job>_slide-NNN.png` so renders
of different decks never collide. `contact_sheet: true` adds an overview grid for a whole-deck
pass. (`process.cwd()` in the REPL is the notebook's `data` folder; `host.viewImage` resolves
relative paths from there.)

**Delivering.** Copy the final deck into the workspace (`kk('to_workspace', {paths: [dst],
dest_dir: WS + '/deck'})`) and publish it with `write_artifact_file({filename, mimeType:
'application/zip', source: {kind: 'localPath', path}})` (a .key is a zip); contact sheets and
renders as `image/png`. In a project repo the deck also goes to the repo path its spec names;
commit there when the project's instructions say so.

## Hard rules

1. **Never modify an original deck.** Every tool writes a NEW file (default `teaching/_keynote_work/`)
   and refuses to overwrite or to write into a protected folder.
2. **Trusted decks only; preflight first.** keynote-parser loads `*.iwa.yaml` members with an unsafe
   YAML loader (upstream issue #90 = code execution). Every tool preflights the deck and refuses
   decks with YAML members.
3. **Never trust a deck's embedded previews** (`preview*.jpg`, Data thumbnails): stale after any edit. Render.
4. **Do not `rm` in the user's folders.** Leave old work files; the service prunes its own renders
   (newest 40 jobs).
5. **Verify every structural edit by RENDERING it and looking.** `index` reads the file; only a
   render shows what Keynote draws, and the two can disagree.

## Composing slides (the user's standing rules)

These are defaults for every deck built or restyled for this user, from their seminar work
(a seminar deck built from pipeline figures, Dec 2026). Follow them unless the user says otherwise for a deck.

1. **Everything on a slide must be manually editable in Keynote.** All explanatory text, callouts,
   record-holder/region labels and leader lines are separate Keynote elements (text boxes, lines),
   never baked into a figure image. Only axis labels, tick labels and legends stay in the figure.
   If a leader line cannot be a Keynote line, leave it out.
2. **One big title per slide, no subtitles.** Minimise on-slide text to the essentials; legends only.
   Explanations, caveats and figure notes go into the speaker notes.
3. **Figures:** white-on-black (match the template), heavily simplified so they are easy to
   understand, but every quantity stays accurate. Vector PDF.
4. **Figures are pipeline outputs** (e.g. Snakemake rules), registered as artifacts in vector form.
   The slides may be built outside the pipeline, but must reference figures programmatically and
   deterministically (spec + content-addressed staging + manifest with sha256), so the deck can be
   regenerated reliably when figures change. No number on a slide is typed by hand: quote pipeline
   outputs (facts/scale tables) through format fields.
5. **Detached labels:** a figure with labels is made in two variants by one plotting script,
   `labeled` and `unlabeled` (a pipeline wildcard), plus `<name>.labels.tsv`. The slide uses the
   unlabeled PDF and sets each label as a Keynote text box at the same spot, colour and size
   (`scripts/kn_figlabels.py` on the matplotlib side, `build` on the deck side). Labels are
   text boxes, never separate PDFs or images.
6. **Templates:** use slides from the user's own Keynote decks in `~/thermofiles/teaching` (theme,
   fonts, numbering), not a generic theme.
7. **Structure:** state the scale of the analysis (e.g. conditions, organisms, papers) somewhere on
   the main slides; add a **back-deck** after a divider for Q&A figures.
8. **One switch per setting:** any design choice that affects many figures or slides (palette,
   axis order, log/linear axes, font) is a single config value, never repeated per figure.
9. **Review:** for a new deck, have independent reviewer agents (including a "robo-Tufte"
   data-ink/clarity critic) critique figures and slides; run two feedback cycles, each picking
   favourites among variants, before presenting. Then render, look at every slide, and report.

## Tools (`kk(tool, args)`)

| tool | args | does |
|---|---|---|
| `status` | | env, paths, render-service health |
| `index` | `deck, geometry?` | ordered slides: `n`, internal `file`, `skipped`, `builds`, `body`, `notes`; geometry adds `shapes` (type, x, y, w, h in points) and `slide_size`. Fast, no YAML. |
| `find` | `deck, pattern, notes?, regex?` | `[[slide_n, text]]` |
| `replace` | `src, dst?, pairs: [[find, repl]], regex?` | deck-wide literal replace; `report` empty = no match. Cannot change a storage's line count (use `slide_text`). |
| `slide_text` | `src, dst?, edits` | per-slide text/geometry/style edits (below) |
| `text_styles` | `src, dst?, spec` | add paragraph-style variations (font, size, colour, bold) -> `style_ids` |
| `slide_ops` | `src, dst?, delete?, order?` | delete/reorder slides (file level, seconds, builds kept) |
| `duplicate_slides` | `src, dst?, spec: "3x2"` | duplicate via Keynote; copies APPENDED at the end |
| `add_text` / `add_image` / `add_line` | `src, dst?, slide, ...` | one new text box / image (PNG/JPEG/PDF, PDF stays vector) / line (Keynote) |
| `deck_ops` | `src, dst?, ops` | several Keynote ops in ONE pass: `dupslide{slide,count}`, `text{slide,x,y,width,text}`, `image{slide,x,y,width,height,path}`, `line{slide,x1,y1,x2,y2}`, `delitem{slide,index}`; floats rounded |
| `merge_slides` | `src, dst?, from_deck, slides` | copy slides from a deck with the same theme lineage (file level) |
| `render` | `deck, fmt?, stages?, to_workspace?, contact_sheet?` | export via the service -> `outputs`, `shown_slides` |
| `stage_map` | `deck, n_images` | after a stages render: images per slide |
| `contact_sheet` | `images, out_path, cols?` | labelled overview grid |
| `offslide` | `deck, slides?` | shapes crossing the slide edge |
| `pdf_png` | `pdf, out_png, dpi?` | rasterise a figure PDF to look at it |
| `build` | `spec, output?, manifest?, render?, to_workspace?` | build a deck from a YAML spec (below) |
| `to_workspace` | `paths, dest_dir` | copy files into the workspace |
| `new_copy_path` | `src, suffix?` | a fresh path in `_keynote_work/` |
| `job_wait`, `jobs` | | job control (`kk` handles it) |

Outside Open-Science (a plain Python or Claude Code), the same helpers are functions in
`kernel.py` (`kn_index`, `kn_render`, ...): `exec(open(<skill>/kernel.py).read())`.

## Workflow: edit or review a deck

1. **Locate:** `idx = await kk('index', {deck})`; map the user's words to slide numbers with `find`.
2. **Baseline render** when layout matters: `before = await kk('render', {deck, to_workspace: WS + '/keynote_renders'})`.
3. **Edit into a new file:** `replace` / `slide_text` / `deck_ops` (each returns `dst`); check the
   report, then `find` on `dst`.
4. **Render and look** at every changed slide: overflow or clipping, auto-shrunk text, wrapped
   titles running into objects, text/image overlaps, anything past the slide edge. A default render
   gives one image per slide, its FINAL build state. Report what the RENDER shows: Keynote can clip
   text the file holds in full.
5. **Fix and repeat** from the last good file into a new path. Report final path and changed slides.

## Workflow: build a deck from pipeline figures (`build`)

Spec-driven, deterministic. A project keeps `deck/deck.yaml`; figures come from the pipeline as
`<figures>/labeled/<name>.pdf` and `<figures>/unlabeled/<name>.pdf` with `.labels.tsv` and
`.notes.txt` (a flat `<figures>/<name>.pdf` works for figures without labels). The full spec
format is in the docstring of `scripts/kn_build.py`; in short:

```yaml
output: deck/talk.key                 # relative paths: against base_dir (default: repo root)
manifest: deck/build_manifest.json
figures: results/slides
fields:
  facts: {path: results/slides/facts.tsv, kind: keyvalue}         # {fields.facts.p_4d:.3f}
  scale: {path: results/slides/scale.tsv, kind: rows, key: view}  # {fields.scale[four_d].organisms}
labels: {font: Helvetica, italic_style: Italic}
template_deck: Lectures/2026_lecture.key                        # under ~/thermofiles/teaching
templates:
  wide: {title: "<template slide title>", text: {title: "<...>", footer: "<...>", notes: "<...>"},
         image_index: 5, figure_box: [60, 190, 1800, 780], geom: {footer: {x: 40, y: 945, w: 1200}}}
slides:
  - {template: wide, figure: limits, title: "One big title", notes: "... {notes}",
     footer: "{fields.scale[per_factor].conditions:,} conditions",
     boxes: [{text: "n = {fields.facts.n}", x: 1500, y: 900, width: 300, size: 28, color: "#ffffff"}],
     lines: [{in: figure, x1: 0.20, y1: 0.30, x2: 0.25, y2: 0.40}]}
```

```js
const rep = await kk('build', {spec: '/Users/.../<project>/deck/deck.yaml', to_workspace: WS + '/keynote_renders'});
// writes the spec's output + manifest; a test build that leaves the repo alone:
await kk('build', {spec, output: '/abs/scratch/test.key', manifest: '/abs/scratch/test_manifest.json'});
```

It cuts the templates from the user's deck, duplicates them, places each figure fitted into the
template's `figure_box` (unlabeled variant + one text box per label when labels are detached),
adds `boxes` and `lines`, styles label text in the figure's font/colour/size (italic spans kept),
fills template boxes and speaker notes (boxes a slide does not use move off-slide to x = -3000,
still editable), orders slides, renders, writes a contact sheet and the manifest. Box `y` is the
box's vertical centre (auto-height text boxes store their centre).

On the plotting side, `scripts/kn_figlabels.py` provides `detachable(text, key)` and
`save(fig, out, notes, labels="labeled"|"unlabeled")`: copy it into the pipeline's scripts.

## Per-slide edits: `slide_text`

`edits` is a list; `file` is the slide's internal file (`index`'s `file`, e.g. `Index/Slide-123.iwa`):

| edit | effect |
|---|---|
| `{"file":…, "find":"old", "replace":"new", "expect":1}` | literal replace in that slide only; inline styling survives |
| `{"file":…, "settext":"<match>", "text":"new", "para_style":id, "char_runs":[[s,e,id]]}` | replace a whole storage, optionally restyle |
| `{"file":…, "setlist":"<match>", "list_style":id}` | swap list style (kill stray numbering) |
| `{"file":…, "geom":"<id>"\|"match", "match":"<text>", "x":…, "y":…, "w":…, "h":…}` | move/resize; `w`/`h` also resize the text box's outline, so it wraps at the new width |
| `{"file":…, "zback":<id>}` | send to back |
| `{"file":…, "declare":[style ids]}` | declare styles on the slide (required before restyling) |

Traps: restyling to a style the slide does not reference CRASHES Keynote on open (-609): `declare`
first, character styles included. An auto-height box (`h=0`) stores `y` as its vertical CENTRE.
`tableParaStyle` needs one entry per paragraph (the script maintains it). Matching works on decks
from any Keynote version (`ownedStorage` and older `deprecatedStorage`).

## Gotchas worth knowing

- **Replace:** keynote-parser feeds find/replace to `re.sub`; `replace` escapes both unless
  `regex=True`. Matching is per text storage; it also hits speaker notes. Longer text does not
  resize boxes. It refuses to change a storage's number of lines.
- **Duplicate:** copies land at the END; reorder with `slide_ops` `order`. Keynote's save drops
  `buildEventCount`, so on Keynote-written decks `builds` is None and `stage_map` refuses (render
  without stages: final states).
- **Items:** Keynote 12.2.1 refuses to copy items (-1717); replacing an image = `delitem` + `image` in
  the same frame. `make image slides` crashes Keynote (removed; do not add back). Inserting a blank
  slide: duplicate a template instead.
- **Lines:** AppleScript cannot set a line's colour, width or arrowheads: lines get the theme's
  default line style; the user restyles in Keynote if needed.
- **Skipped slides** are omitted from exports: image k is the k-th NON-skipped slide; `render`
  returns `shown_slides` for that mapping.
- **Merge** needs a shared theme lineage (styles referenced by id); media dedup by digest is
  load-bearing (a duplicate-digest `datas` entry crashes Keynote on open). Validator counts are a
  DELTA against the untouched deck.
- **keynote-parser:** `IWAFile.from_dict` mutates its input (deepcopy to reuse); `dump_yaml` returns
  bytes (write to a temp file, then `os.replace`).

## Rendering service (keynote-render)

LaunchAgent `local.keynote-render` (python: keynote-kit env) watches
`teaching/_keynote_render/requests/`. Per request it validates paths (under `~/thermofiles`, outputs
not in protected folders), clones the deck into ONE reused folder in Keynote's container, clears
xattrs, runs Keynote via AppleScript, moves results to `renders/<job>/slide-NNN.png` (or the edited
deck to its output path) and writes `status/<job>.json` + `render.log`.

Constraints, each found the hard way:
- Staging must be inside `~/Library/Containers/com.apple.iWork.Keynote/Data/Documents/keynote-render`;
  staging elsewhere was refused by Keynote.
- The interpreter must not be Apple's `/usr/bin/python3` (denied access to the thermofiles volume
  under launchd).
- macOS may ask the user to allow the interpreter (file access, Keynote's container, controlling
  Keynote). Until they click Allow, requests sit unclaimed: `render` fails with "not picked up
  after 60 s". Ask the user to look for a python3.12 prompt.
- Progress: `status/<job>.json` carries `n_done`; `OPEN_GRACE_S` 900 s for the open, `STALL_S` 180 s
  between images. A run of fast identical failures usually means a Keynote dialog is waiting on the
  user's screen: ask them to dismiss it and quit Keynote before retrying.

If the service is missing or broken, the user reinstalls it: `~/thermofiles/keynote-kit/service/install.sh`.
