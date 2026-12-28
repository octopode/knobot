# Setup notes and hard-won constraints

Everything here was established by testing on the target Mac (Keynote 12.2.1,
macOS 15.7.7). Where a claim is a guess, it says so. Change these with evidence.

## Configuration

Every path has an environment variable with a default. Service side (export before
`service/install.sh`):

| variable | default | meaning |
|---|---|---|
| `DECK_ROOT` | `$HOME/thermofiles` | the ONLY tree the service reads decks/images from or writes decks to |
| `KR_ROOT` | `$HOME/thermofiles/teaching/_keynote_render` | queue folder (requests, renders, status, render.log); inside `DECK_ROOT` |
| `KR_PROTECTED` | `$HOME/thermofiles/teaching/pastslides:$HOME/thermofiles/0-claudesci` | folders an output deck may never be written into |
| `KR_PYTHON` | `$HOME/thermofiles/keynote-kit/env/bin/python3.12` | a NON-Apple python 3.10+ (Apple's `/usr/bin/python3` is denied access to non-boot volumes under launchd) |

`install.sh` renders `service/local.keynote-render.plist.in` with those values into
`~/Library/LaunchAgents/local.keynote-render.plist`, passing `KR_ALLOWED_ROOT`, `KR_ROOT` and
`KR_PROTECTED` to the handler through `EnvironmentVariables`.

Skill side (`skill/kernel.py`, also used by the connector): `KN_DECK_ROOT`
(`~/thermofiles/teaching`), `KN_WORK_DIR` (`$KN_DECK_ROOT/_keynote_work`), `KN_RENDER_ROOT`
(`$KN_DECK_ROOT/_keynote_render`), `KN_ALLOWED_ROOT` (`~/thermofiles`), `KN_PROTECTED_DIRS`
(colon-separated), `KN_BIN` (`~/thermofiles/keynote-kit/env/bin`), `KN_SKILL_DIR`. They are read
through accessor functions (`kn_deck_root()`, ...) at call time.

Open-Science specifics: the notebook kernels run in a sandbox with a remapped HOME and no access
to the skill folder or `~/thermofiles` without folder grants, so the helpers are served by the
`keynote-kit` stdio connector (`skill/connector/kn_server.py`), which Open-Science launches as
the user. Connector calls are cut off at 60 s, so long tools return a job id for `job_wait`.

## Architecture

```
agent / keynote-kit connector          │  LaunchAgent on the same Mac
───────────────────────────────────────┼──────────────────────────────────────────
kn_replace / kn_index  (keynote-parser)│
   edits .key files directly           │
                                       │
kn_render writes                       │  LaunchAgent local.keynote-render
  _keynote_render/requests/<job>.json ──▶   render_queue.py
                                       │     copies deck → Keynote's container
                                       │     clears xattrs, waits, opens + exports
                                       │     (export_slides.applescript)
reads renders/<job>/slide-NNN.png   ◀──┼     copies images back, writes status.json
```

The handler lives in `~/Library/Application Support/keynote-render/`, which the agent
cannot write. The agent's only influence is the request JSON, which is validated:
input must be a `.key` under the allowed root, job id and format are whitelisted.

## Constraints that are load-bearing

1. **Stage the clone inside Keynote's own container**
   (`~/Library/Containers/com.apple.iWork.Keynote/Data/Documents/keynote-render`).
   Handler runs staging anywhere else were refused with *"can't be opened right now /
   Operation not permitted"*: on the separate `thermofiles` APFS volume, under
   `~/Library/Application Support`, and in a plain home folder — through every
   combination of copy method (`cp` vs `cp -c`), xattr state, launch context
   (launchd vs Terminal), settle delays and retries. The first run staging into the
   container succeeded. **The mechanism is unverified** — Keynote needing no sandbox
   extension for its own container is a plausible guess, not a proven cause.
   Decks the user has opened BY HAND behave differently and are not a valid control.
2. **Never run the handler under an Apple platform binary.** `/usr/bin/python3` under
   launchd is denied access to the `thermofiles` volume (`PermissionError` on
   `os.listdir`). The plist runs the conda env's `python3.12`; `install.sh` checks it.
3. **macOS permission prompts.** A new interpreter triggers prompts (files on the volume,
   Keynote's container, controlling Keynote); requests sit unclaimed until the user clicks
   Allow. Under Claude Science the container prompt recurred on every render because the grant
   did not persist for an unsigned binary; Full Disk Access on the interpreter stops that. Trade-off: anything run through that
   interpreter gains full file access, including the skill's own helpers, which shell
   out to it. A dedicated env limits the blast radius. The alternative is one click per
   render, which works fine for batched work.
4. **Cross-volume moves.** Outputs move from the container (boot volume) to
   `teaching/` (its own volume); `os.replace` raises `EXDEV`, so the handler
   copy-then-deletes.
5. **AppleScript, not JXA.** JXA cannot coerce Keynote's enum values and fails with
   `-1700 Can't convert types`, even with correct parameter names. AppleScript passes
   them as keywords (`as slide images`, `image format:PNG`).
6. **Wrap the export in `with timeout of N seconds`.** The default 2-minute Apple Event
   limit fires on a large deck (`-1712`).
7. **Keynote's dictionary is readable** at
   `/Applications/Keynote.app/Contents/Resources/Keynote.sdef` — parse that XML for the
   installed version's exact parameters. The `sdef` command needs full Xcode.

## Slide operations

`duplicate`, `delete`, `move` and `save` come from the Cocoa Standard Suite that Keynote
inherits (`/System/Library/ScriptingDefinitions/CocoaStandard.sdef`) — they are NOT in
Keynote.sdef, so parsing that file alone makes them look unavailable.

Two measured quirks of Keynote's own save:
- `duplicate` **appends copies at the end** of the deck, not after the source slide.
- The saved file **omits `buildEventCount`**, keeping only `hasExplicitBuilds`. Builds
  still work, but any stage↔slide mapping derived from counts is impossible on such a
  deck, so `kn_stage_map` refuses rather than guessing.

Delete and reorder do not need Keynote at all: slide order is
`KN.ShowArchive.slideTree.slides` in `Index/Document.iwa`.

## Failure modes worth recognising

- **A run of fast, identical failures usually means a modal dialog** is waiting on the
  user's screen, often behind other windows, and it blocks every later job. Deleting a
  clone Keynote still holds is what creates those dialogs, so the handler only clears a
  clone on success. Ask the user to check and to quit Keynote before retrying.
- **"not picked up after 60 s"** — launchd's `WatchPaths` occasionally misses a new
  file. `kn_render` touches the requests directory to re-trigger it. If it persists, the
  LaunchAgent is not loaded (`launchctl print gui/$(id -u)/local.keynote-render`).
  `QueueDirectories` does NOT work here at all; it never fired once.
- **The agent cannot read `~/Library`**, so a failed clone there is not inspectable.
  `status/<job>.json` and `render.log` (both under `teaching/`) carry the error instead.

## Render semantics

A default render writes ONE image per slide and it is that slide's **final** build stage
(verified byte-identical to the last image of a `stages=True` export). `stages=True`
exports every stage, so the image count equals `sum(buildEventCount + 1)`.

## Diagnosing by hand

Run the handler yourself to separate host problems from launchd problems — Terminal
holds permissions a launchd job may not:

```bash
launchctl bootout gui/$(id -u)/local.keynote-render      # stop it stealing the job
~/thermofiles/keynote-kit/env/bin/python3.12 \
  "$HOME/Library/Application Support/keynote-render/render_queue.py"
~/thermofiles/keynote-kit/service/install.sh                  # restore
```

Check a deck opens at all: `osascript -e 'tell application "Keynote" to open POSIX file "/abs/path.key"'`
