# Web AI CLI

Web AI CLI gives a web chat access to local Windows tools through a reviewed tool-call relay. Each relay session also opens a local web page with a chat view and, inside a Git checkout, source control.

## Choose a chat

Run `web-ai-cli` for clipboard delivery. Paste the startup prompt into your chosen chat, copy its JSON tool calls, then paste each result back into the same conversation. This mode works with any web UI that supports copying text and a model that can follow the tool-call format.

For automatic text delivery, load or reload the [Chrome extension](chrome-extension/README.md) and choose a target:

```powershell
web-ai-cli --gemini
web-ai-cli --chat-url "http://localhost:3000/chat"
```

`--gemini` selects the built-in adapter, including its image support. `--chat-url` opens the supplied URL in a new tab in the connected Chrome profile. Use the final signed-in address. The generic adapter sends text and watches for a new assistant reply in that conversation. Use **T** in the terminal for follow-ups. For images, follow the clipboard instructions and copy that turn’s reply back to the terminal.

If a site uses custom controls, pass CSS selectors matching its editor, submit button and individual assistant messages, for example `--composer-selector "#prompt" --send-selector "#send" --reply-selector ".assistant-message"`. Use `--busy-selector` for a visible indicator while the reply is streaming. The adapter returns the reply once the text has settled for three seconds and the indicator is clear. For chats that assign a new URL after the first submission, `--user-selector` identifies the posted prompt. When controls or replies cannot be detected, copy the reply manually and continue through the clipboard.

## Web UI

Run `install.bat` once. Every `web-ai-cli` session starts a local web UI and opens it in your browser after the startup prompt is sent. Its server listens only on this machine (127.0.0.1) and stops when the terminal session ends. Press **W** to open the page again. Use `--no-open` to print its address instead, `--ui-port` to choose the port, or `--no-ui` to leave it off.

In a Git checkout the page shows source control and chat. In any other folder it shows chat only. When **C** changes the working directory, the open page follows the new folder at the same address.

To review a repository without a relay session, open source control on its own:

```powershell
web-ai-cli --ui
web-ai-cli --ui --cwd D:/projects/my-repo
```

### Source control

Select a changed file to review its unified or split diff. The **+** and **−** controls stage or unstage that file, and **Stage all** and **Unstage all** move every change at once. The discard control restores an unstaged file to its staged or committed version, or deletes an untracked file, after you confirm. Enter a message and choose **Commit staged changes**. **Commit history** shows the last 30 commits and their patches.

Select the branch name, or press **B**, to switch to another local branch or create a new one from the current commit. Uncommitted changes come along unless Git would have to overwrite them.

Drop files onto the workspace or use **Upload files** to add them to the repository root, up to 16 MiB per file. Existing names are preserved. **Fetch** updates the remote branches without changing your files. **Pull** fetches and fast-forwards the current branch to its upstream. If both sides have new commits, it stops and leaves the merge or rebase to you. **Push** previews the remote branch before sending committed work. Ahead and behind counts use the upstream as of the last fetch.

### Chat

**Chat** shows the relay conversation: your tasks, the assistant's replies, and each batch of tool calls with its result. A message sent there goes to the chat the same way as **T** in the terminal: typed in by the browser adapter, or copied to the clipboard for you to paste. **New chat** starts a fresh relay chat, like **B**, and uses any text in the box as its first task. Tool approvals still happen in the terminal, and the chat view tells you when one is waiting. `web-ai-cli --ui` has no relay session, so its chat view only explains how to start one.

The existing `gemini-cli` and `win-gemini` commands accept the same options. For browser-assisted chat relay setup, see the [Chrome extension guide](chrome-extension/README.md).
