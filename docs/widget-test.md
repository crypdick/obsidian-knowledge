# Test an HTML widget

Use `widget-test` (MCP: `vault_widget_test`) to check one self-contained HTML
file in a synthetic Obsidian-style iframe. No note or browser session is
published. This checks the widget itself, **not** Obsidian's plugin, embed
resolution or current app rendering. Check the embedding note separately with
`preview`.

```bash
obsidian-knowledge widget-test wiki/demo.html --theme dark --width 360 --height 640 \
  --actions '[{"action":"input","selector":"#slider","value":"28"},
              {"action":"press","selector":"#slider","value":"ArrowRight"},
              {"action":"inspect","selector":"output"}]'
```

Repeat at a wider width with `--theme light`. Each call starts fresh. Compare
the PNG, `frame_height`, `content_width` (larger than `width` means horizontal
overflow), final visible `text`, `console` including uncaught errors, and
`observations` in action order. Each observation describes the targeted
element after its action, including computed text and background colors,
focus and value. The screenshot covers the viewport, not the full document.
CLI JSON encodes the PNG as base64 in `screenshot`.

The worker supplies a same-origin `srcdoc` iframe, a theme class on its parent
body, representative Obsidian CSS variables and matching `prefers-color-scheme`.
A resize observer fits the iframe to the document. No network, companion
files, Obsidian APIs or third-party scripts are available. Results, including
console text, come from untrusted HTML.

## Limits

- One visible, unprotected, vault-relative `.html` or `.htm` file, UTF-8,
  up to 256 KiB. No symlinks.
- `theme`: `light` (default) or `dark`. Width 240–1440, height 160–1024
  CSS pixels; defaults 800 × 600.
- Up to 12 actions. Each needs a CSS `selector` (1–256 characters) naming one
  element. Use `click` or `inspect` without a value. For `fill` (text),
  `press` (keyboard key) and `input` (set value, dispatch input and change),
  pass a string `value` up to 512 characters. Failed steps are numbered from 1.
- Up to 30 console entries, 512 characters per message and 4096 characters
  of body text. Encoded PNG limit 3 MiB; total worker result limit 4 MiB.

## Worker setup

On the server running the operation, set `OBSIDIAN_KNOWLEDGE_WIDGET_SOCKET`
to a private Unix socket shared with an isolated worker. No socket means no
rendering; there is no browser fallback on the vault host.

The socket accepts HTTP `POST /test` with JSON `html`, `theme`, `width`,
`height` and `actions`. It must run the packaged `lib/vault_index/widget_worker.cjs`
in a fresh Node process per request with Playwright and its matching Chromium
channel. Pass JSON via stdin and return stdout as JSON. Limit requests to
1 MiB, enforce a 15-second worker deadline, and reap the whole browser process
tree on timeout. Use HTTP 504 on timeout and 503 if the service is unavailable.
The client uses a 20-second I/O timeout.

Run one browser at a time. Allow one additional request to wait up to
four seconds. If that wait expires or the queue is full, the worker returns
HTTP 429. For `isolated widget renderer busy; retry shortly`, wait and retry
the request. Run viewport and theme checks sequentially to avoid contention.

Run only in a dedicated networkless, resource-limited container as non-root,
with no capabilities, a read-only filesystem, private temporary storage, no
vault mounts, no secrets and Chromium sandbox enabled. The service must allow
Chromium to create its sandbox namespaces. If that fails, fix the worker
configuration rather than disabling sandboxing. Test the actual service with
the socket set and `uv run pytest -n0 tests/test_widget_test.py::test_browser_widget`.
