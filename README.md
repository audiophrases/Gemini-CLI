# Web AI CLI

Web AI CLI gives a web chat access to local Windows tools through a reviewed tool-call relay. Its source-control UI works directly with a Git checkout and can run alongside the relay or on its own.

## Choose a chat

Run `web-ai-cli` for clipboard delivery. Paste the startup prompt into your chosen chat, copy its JSON tool calls, then paste each result back into the same conversation. This mode works with any web UI that supports copying text and a model that can follow the tool-call format.

For automatic text delivery, load or reload the [Chrome extension](chrome-extension/README.md) and choose a target:

```powershell
web-ai-cli --gemini
web-ai-cli --chat-url "http://localhost:3000/chat"
```

`--gemini` selects the built-in adapter, including its image support. `--chat-url` opens the supplied URL in a new tab in the connected Chrome profile. Use the final signed-in address. The generic adapter sends text and watches for a new assistant reply in that conversation. Use **T** in the terminal for follow-ups. For images, follow the clipboard instructions and copy that turn’s reply back to the terminal.

If a site uses custom controls, pass CSS selectors matching its editor, submit button and individual assistant messages, for example `--composer-selector "#prompt" --send-selector "#send" --reply-selector ".assistant-message"`. Use `--busy-selector` for a visible indicator while the reply is streaming. The adapter returns the reply once the text has settled for three seconds and the indicator is clear. For chats that assign a new URL after the first submission, `--user-selector` identifies the posted prompt. When controls or replies cannot be detected, copy the reply manually and continue through the clipboard.

## Open source control

Run `install.bat` once, then launch the UI from a repository.

```powershell
web-ai-cli --ui
```

Use `web-ai-cli --ui --cwd D:/projects/my-repo` to open another checkout. From an interactive relay session, press **W**. The UI opens in your browser and uses a loopback server on your machine. Closing the terminal session stops its server. Use `--no-open` to print the URL or `--ui-port` to choose a port.

Select a changed file to review its unified or split diff. The **+** and **−** controls stage or unstage that file. Enter a message and choose **Commit staged changes**. **Commit history** shows the last 30 commits and their patches.

Drop files onto the workspace or use **Upload files** to add them to the repository root, up to 16 MiB per file. Existing names are preserved. **Push** previews the remote branch before sending committed work. Ahead and behind counts use the locally known upstream reference.

The existing `gemini-cli` and `win-gemini` commands also accept `--ui`. For browser-assisted chat relay setup, see the [Chrome extension guide](chrome-extension/README.md).
