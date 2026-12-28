# knobot

Edit, build and visually check Apple Keynote `.key` decks from an AI agent, and let the agent
**see** what it changed by having Keynote itself render the slides to PNG. Packaged as an
AIPOCH Open-Science skill (`keynote`) plus a local stdio connector
(`keynote-kit`); the helpers also work from plain Python.

Built and verified against **Keynote 12.2.1 on macOS 15.7.7** (2026-10, ported 2026-12; it began
as a Claude Science skill, `keynote-files`).

## How it works

- **Editing** (text, per-slide text and geometry, slide delete/reorder, cross-deck merges,
  paragraph styles) happens on the FILE with [`keynote-parser`](https://github.com/psobot/keynote-parser):
  no app involved, every edit into a NEW deck.
- **Keynote work** (rendering, duplicating slides, adding text boxes, images and lines) goes
  through a LaunchAgent: the agent drops a JSON request in a watched folder, the handler has
  Keynote work on a clone inside Keynote's own container, and results land where the agent can
  read them. Originals are never opened.
- **Open-Science**: notebook kernels are sandboxed (remapped HOME, no access to the skill folder
  or the deck tree without grants), so the helpers run in the `keynote-kit` MCP connector
  (`skill/connector/kn_server.py`, stdlib-only, long calls as jobs) and agents call it from the
  JS REPL: `await host.mcp('keynote-kit', 'render', {deck, to_workspace})`.
- **Deck builds** (`skill/scripts/kn_build.py`): a YAML spec lays pipeline figures (vector PDF)
  onto template slides cut from your own deck, with every label and explanatory text as an
  editable Keynote text box (from an `unlabeled` figure variant plus a label table written by
  `skill/scripts/kn_figlabels.py` on the matplotlib side), numbers pulled from pipeline tables,
  a manifest of figure sha256s, render and contact sheet. Rerun after the figures change and
  the deck follows.

Net effect: an edit/build -> render -> inspect loop the agent can run unattended, so it catches
text overflow, clipped titles and object collisions instead of guessing.

## Layout

```
skill/            the `keynote` skill: SKILL.md, kernel.py (helpers), scripts/, connector/kn_server.py
service/          the macOS render service (LaunchAgent template, queue handler, AppleScripts)
environment.yml   the Python env (keynote-parser, python-pptx, pillow, poppler, pyyaml)
docs/             setup notes, troubleshooting, project instructions
```

## Install

1. **Env** (anywhere; the defaults assume `~/thermofiles/keynote-kit/env`):
   ```bash
   micromamba create -y -p ~/thermofiles/keynote-kit/env -f environment.yml
   ```
   Apple's own `python3` will not do: it is too old and is denied access to non-boot volumes
   under launchd.
2. **Render service**:
   ```bash
   cp -R service ~/thermofiles/keynote-kit/service && ~/thermofiles/keynote-kit/service/install.sh
   ```
   Defaults: decks/images/outputs anywhere under `DECK_ROOT=~/thermofiles`; never written:
   `KR_PROTECTED=~/thermofiles/teaching/pastslides:...`; queue `KR_ROOT=~/thermofiles/teaching/_keynote_render`;
   `KR_PYTHON=~/thermofiles/keynote-kit/env/bin/python3.12`. Export any of them to override.
   `install.sh` compile-checks both AppleScripts, installs the handler to
   `~/Library/Application Support/keynote-render/` (outside any agent-writable folder) and loads
   the LaunchAgent. On the first job macOS asks to allow the interpreter: click Allow.
3. **Skill**: copy `skill/` to `~/.open-science/skills/personal/keynote/` and register the
   connector (`open-science connector add`): stdio, command = the env's `python3.12`, args =
   `[".../keynote/connector/kn_server.py"]`. Add a line to the project's instructions telling
   agents to load the `keynote` skill for slide work.

## Use (Open-Science JS REPL)

```js
const kk = async (tool, args = {}) => { let r = await host.mcp('keynote-kit', tool, args);
  while (r && r.status === 'running' && r.job_id)
    r = await host.mcp('keynote-kit', 'job_wait', { job_id: r.job_id, timeout_seconds: 40 });
  return r && r.job_id && r.status === 'done' ? r.result : r; };
const idx = await kk('index', { deck });                                  // slides, text, notes, builds
const { dst } = await kk('replace', { src: deck, pairs: [['old', 'new']] });  // never edits an original
const r = await kk('render', { deck: dst, to_workspace: process.cwd() + '/renders' });
await host.viewImage({ path: r.workspace_copies[0].replace(process.cwd() + '/', '') });  // look
```

Plain Python: `exec(open("skill/kernel.py").read())`, then `kn_index`, `kn_replace`,
`kn_render`, `kn_build`, ... (same names with a `kn_` prefix).

## Scope

Works: reading structure/text/notes/geometry/builds, text find-and-replace, per-slide text,
geometry and paragraph styles, **slide delete, reorder, duplicate and cross-deck merge**,
**adding text boxes, images (PNG/JPEG/PDF) and lines**, spec-driven deck builds, rendering to
PNG/JPEG/PDF, build stages, contact sheets.

An added image is embedded in the saved deck, not linked (verified by digest against the
source file), so decks stay self-contained. Keynote omits skipped slides from exports, so
image k is the k-th non-skipped slide — map through `kn_index`'s `skipped` flags.

Cross-deck merge (`kn_merge_slides`) is also file-level, because Keynote refuses every
cross-document copy: `duplicate` reports "Text items can not be copied" (-1717) and a
cross-document slide reference goes invalid mid-script (-609). Each merged slide's own
objects are copied with fresh identifiers into a new component and keep referencing the
target's existing styles, which requires the decks to share a theme lineage — a foreign
theme is refused with the unresolvable style ids rather than rendered wrong. Verified:
merged slides render **byte-identically** to the source deck's renders of them.

One rule is load-bearing: Keynote deduplicates media by content digest, and registering a
second `datas` entry for bytes the deck already holds makes it **crash on open**. Media
is therefore matched by digest and referenced, not copied.

Delete and reorder are done at the file level — slide order is a single list of
references, so only that list is rewritten and every other zip member is copied through
byte-for-byte (~6 s on a 158 MB deck, Keynote not involved). Duplication is done by
Keynote itself, because deep-copying a slide's protobuf graph is the risky part.

**Two different things, do not confuse them:**

- **Adding an image from a file on disk — WORKS.** `kn_add_image(deck, out, slide=5,
  path="/abs/photo.png", x=…, y=…, width=…)` puts a picture on an existing slide, via
  Keynote's `make new image`. Verified, and the bytes are embedded in the saved deck.
- **Picture IMPORT of whole slides — REMOVED, because it crashes Keynote 12.2.1.** The
  separate command `make image slides`, which turns image files into NEW slides (the
  intended fallback for remixing a foreign-theme deck), kills the app for every image
  tried — including the same files `make new image` places without complaint moments
  earlier, so the fault is the command, not the image. The helper, the service op and its
  AppleScript branch have all been deleted rather than left as a trap, so cross-theme
  remixing has no fallback for now.

Not yet: inserting a blank slide (duplicate a template instead), replacing an existing
image in place (ADDING one works; `file` is read-only after creation, so swapping means
delete-then-add in the same frame), editing tables or charts, package-style (directory) decks, merging across different
themes, and duplicating an individual text box or image — Keynote refuses to copy items
even within one document, so that helper reports the failure instead of faking it. New decks from scratch:
`python-pptx` (Keynote imports .pptx).

## Credits

Editing is [psobot/keynote-parser](https://github.com/psobot/keynote-parser) (MIT).
Note its open issue on unsafe YAML loading: only process decks you trust. The skill's
`kn_preflight` refuses decks containing `.iwa.yaml` members for that reason.

MIT licensed.
