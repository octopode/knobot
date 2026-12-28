## Slides (paste into a project's instructions)

Slides: for any work with Keynote decks, slides or talk figures, load the `keynote` skill first
(editable-slide rules, deck building, rendering). Its tools run in the `keynote-kit` connector.

- Never modify an existing deck: every edit goes to a NEW file (default
  `teaching/_keynote_work/`); `teaching/pastslides/` is read-only. Tell the user the new path.
- Every edit gets a visual check: render through the keynote-render service and look at each
  changed slide (overflow, clipping, overlaps, objects past the edge) before reporting. Never
  judge layout from a deck's embedded previews.
- Everything on a slide stays manually editable: explanatory text, labels and leader lines are
  Keynote elements, never baked into figure images. One big title per slide, no subtitles.
- Only process decks the user provided or created (keynote-parser has a known code-execution
  issue with crafted YAML members; the tools refuse such decks).
- If rendering fails (not picked up, timeout), check the connector's `status`; the fix is
  usually on the Mac: a macOS permission prompt or a Keynote dialog waiting for the user.
