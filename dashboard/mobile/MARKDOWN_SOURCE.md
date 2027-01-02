# Bundled Markdown renderer

`conversation_markdown.js` is from `gyroid-eth/orrery`,
`bridge/conversation_markdown.js` at commit `5dd166ab`, under the
Apache License 2.0 with the "Commons Clause" License Condition v1.0 (Copyright © 2026 gyroid).
The first line records the upstream pin plus the Orrery #442 Reader-only
Intelligent UI fence-hook overlay, shared verbatim with the Core parser.
Every other byte of the body is unchanged from the pinned upstream source.
Exact `orrery-ui` fences keep their source and copy controls as literal code
when disabled or rejected. Fences whose first language token is `orrery-ui`
but whose info string has extra text are also literal code, never widgets.
Ordinary code and Markdown retain their behavior.
Readers may lower the successful widget limit from four to the remaining
local capacity; the separate four-attempt and 32 KiB limits do not change.
Mobile styling and integration belong in `mobile.css` and `conversation.js`.
Do not edit the bundled parser independently.

To update, start from the reviewed upstream source, apply the reviewed Core
fence-hook overlay, and update the upstream commit, overlay and pinned SHA-256
in `tests/test_mobile_markdown_source.py`. The test verifies the exact overlay
and reconstructs the unmodified upstream bytes. Run the source comparison with
`ORRERY_MARKDOWN_SOURCE` pointing to the pinned, unmodified upstream
`bridge/conversation_markdown.js`:

```sh
PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_mobile_markdown_source.py
```

The overlay and reconstructed upstream checksums always run. The byte
comparison after reversing the overlay skips if no upstream source is supplied.
Both run without a network request or an upstream checkout dependency.
The mobile Reader decorates the renderer's `a[data-markdown-image]` markers.
Local raster images use only preview IDs issued for their conversation event.
HTTP(S) image targets become links. An absolute path in an assistant reply
becomes a link only after the cockpit's existing path probe; tapping it opens
the same preview as the PC cockpit (Markdown, text or image).

`conversation_document.js` is adapted from `bridge/conversation_document.js` from the same repository.
Its source blob is `ef45204268b738d38ef30e1fc82ff750927cf0e6`. Preserve the phone’s onComment callback, selection range and speaker placement when updating.
The helper shares link activation, headings, media elements and reading position.
It needs `conversation_document_quote.js`, a copy of the upstream file of the same name
(source blob `6492f9b037577d9f3ca7fe3278dd1b7c1f57d295`), loaded before it.
The phone's own quote icon and the room beside the text are set in `conversation.js` and `mobile.css`.

`conversation_find.js` and `conversation_find.css` are based on the upstream files of the same name, for the find field
that the PC and the phone share. Their first line names the source blob. The Find JavaScript includes
an exact shared Orrery #442 query-activity overlay; the source test pins its body and verifies the
inverse overlay against the original upstream blob. The phone's sizes are in `mobile.css`.
The cockpit stylesheet also hides desktop reply and approval controls. The source test pins both variants separately.
