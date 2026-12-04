# Win-Gemini Bridge (Chrome extension)

Lets the local `gemini-cli` relay inspect pages in your Chrome over a localhost WebSocket:

- **You** pick an element (toolbar popup or **Alt+Shift+P**); it appears in the `gemini-cli` terminal, and **[e]** copies its details for Neon.
- **Neon** can call `browser_tabs`, `browser_query`, `browser_inspect` and `browser_pick` like any other relay tool.

## Install (unpacked)

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and choose this `chrome-extension/` folder.
3. Check that the ID is `jfhjphlnkfcilhmaibgmbecopnpndnij`. The `key` in `manifest.json` pins it, and `gemini-cli` only accepts connections from that origin.
4. Optional: to inspect `file://` pages, open the extension's **Details** and enable **Allow access to file URLs**.

## Use

1. Start `gemini-cli` in a terminal. The banner shows `Chrome bridge: ws://127.0.0.1:17337`.
2. The extension connects within about 30 s; click its icon to connect immediately. A green **ON** badge means it's connected, and the terminal prints `✓ Chrome extension connected`.
3. To hand Neon an element yourself, click **Pick an element** in the popup (or press **Alt+Shift+P**), hover, then click. You can also use **↑ / ↓** to move to the parent or child, **Enter** to confirm and **Esc** to cancel. The terminal shows the element; press **[e]** to copy a `[BROWSER ELEMENT]` block, then paste it into Neon.
4. To let Neon ask, have it call `browser_pick`. The picker opens in the active tab and follows you when you switch tabs. Clicking an element sends the details straight back as the tool result.

While the picker is open, clicks on the page are swallowed, so picking a button doesn't press it. If you click to focus the Chrome window after coming back from the terminal, that click doesn't count as a pick.

## Neon tools

| Tool | What it returns |
| --- | --- |
| `browser_tabs` | Open tabs with ids, titles and URLs. The default target (the active tab of the focused window) is marked `*`. |
| `browser_query` | Matches for a CSS selector: a unique selector, text, key attributes, role/name, box and visibility for each. |
| `browser_inspect` | One element in depth: every attribute, computed styles, ancestors, children, XPath and sanitized outer HTML. |
| `browser_pick` | Whatever element the user clicks, with the same detail as `browser_inspect`. |

The default target is usually the Gemini chat itself, so Neon should call `browser_tabs` first and pass a `tab_id`. These are `[read]` tools, so they auto-run in the default `tiered` approval mode, just like `fs_read`.

## Settings

| Where | Setting |
| --- | --- |
| `gemini-cli --bridge-port N` (or `WIN_GEMINI_BRIDGE_PORT`) | Port to listen on (default `17337`). Set the same port in the popup under **Connection**. |
| `gemini-cli --no-bridge` | Don't listen at all. The `browser_*` tools then report that the bridge is off. |
| `gemini-cli --bridge-allow-origin chrome-extension://<id>` | Trust another extension ID, for example if you change the manifest `key`. |

## Security and privacy

- `gemini-cli` binds `127.0.0.1` only, with an exclusive port bind on Windows.
- Handshakes without the pinned `chrome-extension://…` origin get HTTP 403. Web pages can't forge that header, and DNS-rebinding pages present their own origin. Rejected origins are reported once in the terminal.
- Only one Chrome profile is served at a time. A second profile is refused with close code 4002.
- Nothing is injected into pages until it's needed. The inspector runs in Chrome's isolated world, in the top frame only.
- Before anything leaves the page, the following are redacted:
  - values of password fields, hidden inputs and fields that look secret (by name, id or autocomplete);
  - attributes named like tokens, CSRF, secrets, nonces or API keys;
  - the bodies of `<script>` and `<style>`;
  - SVG internals (dropped to save space).
- `<all_urls>` host access is what lets `gemini-cli` query a tab you didn't just click. Picks and queries still only happen when you or Neon ask for one.

## Limitations

- Chrome blocks extensions on `chrome://` pages, the Chrome Web Store and other extensions' pages. The tools say so in their error.
- Only the top frame is inspected. Iframe contents and closed shadow roots are out of reach. Picks inside open shadow roots are supported, with a selector relative to the shadow root plus the host chain.
- A selector is unique when it's generated; dynamic pages can invalidate it later.

## Wire protocol (`win-gemini-bridge/v1`)

Before each connection attempt, the extension sends a plain `GET /probe`, which `gemini-cli` answers with the protocol name. It opens the WebSocket only if that succeeds, because Chrome lists every refused WebSocket on the extension's Errors page while a refused `fetch` stays silent. The probe also lets the popup tell "not running" apart from "wrong extension ID" and "port taken by another program". Chrome sends no `Origin` header on an extension's `fetch`, so the probe identifies the extension with an `X-Win-Gemini-Extension` header instead. That header is honoured only on `/probe`; the WebSocket handshake still requires the real `Origin`.

The protocol uses one JSON object per text frame. `src/win_gemini_cli/bridge.py` has the full description; in short:

- **CLI → extension:** `welcome`, then `request {id, method, params}` with methods `tabs.list`, `dom.query`, `dom.inspect` and `dom.pick`.
- **Extension → CLI:** `hello`, then `response {id, ok, result|error}`, `event element_picked {tab, element}`, and a `ping` every 20 s, which keeps the MV3 service worker alive.

The tests in `tests/test_browser_tools.py` check that the shared constants in `src/shared.js` match the Python side and that the manifest key still derives the trusted ID.

## Files

| File | Purpose |
| --- | --- |
| `manifest.json` | MV3 manifest, including the pinned `key` and the Alt+Shift+P command. |
| `src/background.js` | Service worker: the WebSocket client with reconnect alarm, request dispatch and pick sessions. |
| `src/inspector.js` | Injected on demand: queries, element descriptions, redaction and the picker overlay. |
| `src/popup.*` | Toolbar popup: status, Pick button, last picked element and port setting. |
| `src/shared.js` | Constants shared by the service worker and the popup. |
