# Web AI CLI

Web AI CLI gives a web chat access to local Windows tools through a reviewed tool-call relay. Its source-control UI works directly with a Git checkout and can run alongside the relay or on its own.

## Open source control

Run `install.bat` once, then launch the UI from a repository.

```powershell
web-ai-cli --ui
```

Use `web-ai-cli --ui --cwd D:/projects/my-repo` to open another checkout. From an interactive relay session, press **W**. The UI opens in your browser and uses a loopback server on your machine. Closing the terminal session stops its server. Use `--no-open` to print the URL or `--ui-port` to choose a port.

Select a changed file to review its unified or split diff. The **+** and **−** controls stage or unstage that file. Enter a message and choose **Commit staged changes**. **Commit history** shows the last 30 commits and their patches.

Drop files onto the workspace or use **Upload files** to add them to the repository root, up to 16 MiB per file. Existing names are preserved. **Push** previews the remote branch before sending committed work. Ahead and behind counts use the locally known upstream reference.

The existing `gemini-cli` and `win-gemini` commands also accept `--ui`. For browser-assisted chat relay setup, see the [Chrome extension guide](chrome-extension/README.md).
