// Content script for gemini.google.com (isolated world). It lets gemini-cli type messages into the Gemini
// chat, and it reports each finished reply that belongs to a relay conversation, so the user no longer
// carries text between the terminal and Chrome by hand.
//
// Loaded by the manifest on Gemini pages, and injected again on demand by the service worker so tabs that
// were open before an extension reload work too. A classic script (not a module): constants are inlined
// and tests/test_browser_tools.py checks they match src/shared.js and the Python side.
(() => {
  // A tab keeps its isolated world (and this global) across extension reloads: keep a live copy of this
  // version, but replace one an older version left behind, or one whose extension was removed.
  const VERSION = globalThis.chrome?.runtime?.getManifest?.().version;
  const previous = globalThis.__winGeminiNeon;
  if (previous?.alive() && previous.version === VERSION) return;
  previous?.dispose();

  const MSG_REPLY = 'wg:neon-reply';
  const MSG_WAKE = 'wg:wake';
  // gemini-cli's own messages start with one of these, so a reply to them belongs to the relay.
  const RELAY_PROMPT_RE = /WIN-GEMINI-RELAY BOOTSTRAP|\|\s*win-gemini-relay\/v1\]/;
  const RELAY_REPLY_RE = /"tool_calls"|win-gemini-relay\/v1/;
  const STABLE_MS = 3000; // only used if Gemini's own "finished" markers are never seen on this page
  const SCAN_INTERVAL_MS = 1000;

  const handled = new WeakSet(); // model-response elements that were reported, or are history
  const tracked = new Map(); // model-response element -> { text, since, sawGenerating }
  const reportedTurns = new Set(); // turn ids already reported (Gemini may re-render a response)
  let expectReply = false; // set by send(): the next new response answers our message
  let sentPath = null; // location.pathname when send() submitted
  let markersSeen = false; // Gemini's "finished" markers matched at least once here
  let scanQueued = false;

  const alive = () => Boolean(globalThis.chrome?.runtime?.id);

  // ------------------------------------------------------------------ page structure (checked Dec 2026)

  function visible(el) {
    return Boolean(el?.isConnected && el.getClientRects().length);
  }

  function iconsOf(button) {
    return [...button.querySelectorAll('[fonticon], [data-mat-icon-name]')].map(
      (icon) => icon.getAttribute('fonticon') || icon.getAttribute('data-mat-icon-name'),
    );
  }

  function findEditor() {
    const candidates = [
      ...document.querySelectorAll('rich-textarea .ql-editor[contenteditable="true"]'),
      ...document.querySelectorAll('[contenteditable="true"][role="textbox"]'),
    ];
    return candidates.find(visible) || null;
  }

  function editorText(editor) {
    return (editor?.innerText || '').trim();
  }

  function composer(editor) {
    return editor?.closest('input-area-v2') || editor?.closest('input-container, fieldset, form');
  }

  function inputButtons(editor) {
    const area = composer(editor) || document;
    return [...area.querySelectorAll('button')].filter(visible);
  }

  // Icon names first: unlike aria-labels they do not depend on the UI language.
  function isStopButton(button) {
    const icons = iconsOf(button);
    return (
      icons.includes('stop') ||
      icons.includes('stop_circle') ||
      button.classList.contains('stop') ||
      /^stop\b/i.test(button.getAttribute('aria-label') || '')
    );
  }

  function isSendButton(button) {
    if (isStopButton(button)) return false;
    const icons = iconsOf(button);
    return (
      icons.includes('arrow_upward') ||
      icons.includes('send') ||
      button.matches('[data-test-id="send-button"]') ||
      button.classList.contains('send-button') ||
      /^send\b/i.test(button.getAttribute('aria-label') || '')
    );
  }

  function isDisabled(button) {
    return button.disabled || button.getAttribute('aria-disabled') === 'true';
  }

  function responses() {
    return [...document.querySelectorAll('model-response')];
  }

  function markdownOf(response) {
    return (
      response.querySelector('message-content .markdown') ||
      response.querySelector('.markdown') ||
      response.querySelector('message-content')
    );
  }

  function generating(editor = findEditor()) {
    if (inputButtons(editor).some(isStopButton)) return true;
    const all = responses();
    const last = all[all.length - 1];
    return Boolean(last && markdownOf(last)?.getAttribute('aria-busy') === 'true');
  }

  // Gemini adds the action row (copy, redo, …) and marks the footer complete once a reply is done.
  function isFinished(response) {
    if (markdownOf(response)?.getAttribute('aria-busy') === 'true') return false;
    const done = Boolean(response.querySelector('.response-footer.complete, message-actions button'));
    if (done) markersSeen = true;
    return done;
  }

  function turnId(response) {
    return (
      response.closest('.conversation-container[id]')?.id ||
      response.querySelector('message-content[id]')?.id ||
      null
    );
  }

  function promptFor(response) {
    let query = response.closest('.conversation-container')?.querySelector('user-query');
    if (!query) {
      const earlier = [...document.querySelectorAll('user-query')].filter(
        (q) => q.compareDocumentPosition(response) & Node.DOCUMENT_POSITION_FOLLOWING,
      );
      query = earlier[earlier.length - 1];
    }
    if (!query) return '';
    const lines = [...query.querySelectorAll('.query-text-line')].map((line) => line.textContent);
    return lines.length ? lines.join('\n') : query.querySelector('.query-text')?.innerText || query.innerText || '';
  }

  function readResponse(response) {
    const markdown = markdownOf(response) || response;
    const codeBlocks = [...markdown.querySelectorAll('pre')].map((pre) => ({
      lang: (pre.closest('code-block')?.querySelector('.code-block-decoration > span')?.textContent || '').trim().toLowerCase(),
      code: pre.textContent,
    }));
    return { text: markdown.innerText.trim(), code_blocks: codeBlocks };
  }

  // ------------------------------------------------------------------ watching for finished replies

  // A new chat gets its own path (/app -> /app/<id>) once the first message is sent.
  function sameChat(before, now) {
    if (before === now) return true;
    return /^(\/u\/\d+)?\/app\/?$/.test(before) && now.startsWith(`${before.replace(/\/$/, '')}/`);
  }

  function scan() {
    scanQueued = false;
    if (!alive()) {
      dispose();
      return;
    }
    // The user opened another chat while we waited: its history is not the reply we expect.
    if (expectReply && !sameChat(sentPath, location.pathname)) expectReply = false;
    const all = responses();
    const last = all[all.length - 1];
    const busy = generating();
    for (const response of all) {
      if (handled.has(response)) continue;
      let entry = tracked.get(response);
      if (!entry) {
        // Already finished when first seen: history (an older chat loading), not a reply being written now.
        if (isFinished(response) && !expectReply) {
          handled.add(response);
          continue;
        }
        entry = { text: null, since: Date.now(), sawGenerating: false };
        tracked.set(response, entry);
      }
      if (busy && response === last) entry.sawGenerating = true;
      const text = markdownOf(response)?.textContent || '';
      if (text !== entry.text) {
        entry.text = text;
        entry.since = Date.now();
      }
      const settled = isFinished(response) || (!markersSeen && text.trim() && Date.now() - entry.since >= STABLE_MS);
      if (!busy && settled) finish(response, entry);
    }
    for (const response of tracked.keys()) {
      if (!response.isConnected) tracked.delete(response);
    }
  }

  function finish(response, entry) {
    handled.add(response);
    tracked.delete(response);
    const answeredSend = expectReply;
    // Only replies seen being written (or answering our own send) count; this keeps old chats from replaying.
    if (!answeredSend && !entry.sawGenerating) return;
    const turn = turnId(response);
    if (turn) {
      if (reportedTurns.has(turn)) return;
      reportedTurns.add(turn);
    }
    expectReply = false;
    const { text, code_blocks } = readResponse(response);
    const promptIsRelay = RELAY_PROMPT_RE.test(promptFor(response).slice(0, 600));
    const replyIsRelay = RELAY_REPLY_RE.test(text) || code_blocks.some((block) => RELAY_REPLY_RE.test(block.code));
    // An ordinary Gemini conversation is none of gemini-cli's business.
    if (!answeredSend && !promptIsRelay && !replyIsRelay) return;
    notify({
      type: MSG_REPLY,
      reply: {
        turn_id: turn,
        chat_path: location.pathname,
        text,
        code_blocks,
        prompt_is_relay: promptIsRelay,
        answered_send: answeredSend,
      },
    });
  }

  function queueScan() {
    if (scanQueued) return;
    scanQueued = true;
    setTimeout(scan, 150);
  }

  function notify(message) {
    try {
      chrome.runtime.sendMessage(message).catch(() => {});
    } catch {
      dispose(); // the extension was reloaded or removed
    }
  }

  // ------------------------------------------------------------------ sending a message

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // Resolve with the first truthy value of check(); on timeout reject with failMessage, or resolve null.
  async function waitFor(check, timeoutMs, failMessage) {
    const deadline = Date.now() + Math.max(0, timeoutMs);
    for (;;) {
      const value = check();
      if (value) return value;
      if (Date.now() >= deadline) {
        if (failMessage) throw new Error(failMessage);
        return null;
      }
      await sleep(100);
    }
  }

  function placeCaretAtEnd(el) {
    const range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    const selection = getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  // A synthetic paste goes through Gemini's own paste handling, like Ctrl+V: fast even for long text, and
  // it keeps line breaks. If the page ignores it, fall back to the editing command typing would use.
  function insertText(editor, text) {
    const before = editorText(editor);
    editor.focus();
    placeCaretAtEnd(editor);
    const data = new DataTransfer();
    data.setData('text/plain', text);
    const paste = new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true });
    editor.dispatchEvent(paste);
    if (!paste.defaultPrevented && editorText(editor) === before) document.execCommand('insertText', false, text);
  }

  function pressEnter(editor) {
    editor.focus();
    let keydownHandled = false;
    for (const type of ['keydown', 'keypress', 'keyup']) {
      if (type === 'keypress' && keydownHandled) continue;
      const unhandled = editor.dispatchEvent(
        new KeyboardEvent(type, { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }),
      );
      if (type === 'keydown') keydownHandled = !unhandled;
    }
  }

  // Gemini only updates in a hidden tab thanks to src/neon-page.js, which a tab loaded before the extension
  // was installed or reloaded does not have.
  function hiddenHint() {
    if (!document.hidden) return '';
    return document.documentElement.dataset.winGeminiFrames === undefined
      ? ' The Gemini tab is in the background; reload it once (it was opened before the extension was updated) or bring Chrome to the front.'
      : ' The Gemini tab is in the background; bringing Chrome to the front may help.';
  }

  function hasModal() {
    return [...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"], mat-dialog-container')]
      .some(visible);
  }

  function previews(editor) {
    const selector = 'uploader-file-preview, file-preview, [data-test-id*="file-preview"], ' +
      '[data-test-id*="image-preview"], img[src^="blob:"], img[src^="data:image/jpeg"], img[src^="data:image/png"]';
    const nodes = [...(composer(editor)?.querySelectorAll(selector) || [])].filter(visible);
    return nodes.filter((node) => !nodes.some((other) => other !== node && other.contains(node)));
  }

  function imagesReady(editor, images) {
    const items = previews(editor);
    if (items.length !== images.length) return false;
    const thumbnailsLoaded = items.every((node) => {
      const img = node.matches('img') ? node : node.querySelector('img');
      return img?.complete && img.naturalWidth > 0;
    });
    const namesVisible = images.every(({ name }) => items.some((node) =>
      [node.textContent, node.title, node.getAttribute('aria-label')].some((value) => value?.includes(name))));
    const uploading = [...composer(editor).querySelectorAll('[aria-busy="true"], [role="progressbar"], mat-progress-spinner')]
      .some(visible);
    return (thumbnailsLoaded || namesVisible) && !uploading;
  }

  function pasteImages(editor, images) {
    const data = new DataTransfer();
    for (const { name, data: encoded } of images) {
      const bytes = Uint8Array.from(atob(encoded), (ch) => ch.charCodeAt(0));
      data.items.add(new File([bytes], name, { type: 'image/jpeg' }));
    }
    editor.focus();
    editor.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
  }

  const normalize = (value) => value.replace(/\s+/gu, ' ').trim();

  async function send({ text, images = [], submit = true, timeout_ms: timeoutMs = 120_000,
                        chat_path: expectedPath = location.pathname } = {}) {
    if (typeof text !== 'string' || !text.trim()) throw new Error('There is nothing to send.');
    const deadline = Date.now() + timeoutMs;
    const remaining = (max) => Math.min(max, deadline - Date.now());
    let editor = await waitFor(
      findEditor,
      Math.min(20_000, timeoutMs),
      "Gemini's prompt box did not appear. Make sure the tab is signed in and has finished loading.",
    );
    const checkChat = () => {
      if (!sameChat(expectedPath, location.pathname)) throw new Error('The Gemini tab changed chats during delivery.');
    };
    checkChat();
    const draft = editorText(editor);
    if (!submit) {
      // Put it in the box for the user to add a question; keep whatever they already typed.
      insertText(editor, `${draft ? '\n\n' : ''}${text}\n\n`);
      editor.focus();
      return { chat_path: location.pathname, submitted: false };
    }
    if (draft) {
      throw new Error("Gemini's prompt box already has unsent text. Send or clear it, then try again.");
    }
    await waitFor(
      () => !generating(),
      deadline - Date.now(),
      `Gemini is still writing its previous answer.${hiddenHint()}`,
    );

    // Gemini can replace the editor as it finishes its answer. Reacquire it before touching the draft.
    checkChat();
    editor = findEditor();
    if (!editor || editorText(editor) || hasModal() || previews(editor).length) {
      throw new Error("Check Gemini's prompt box for a dialog, draft, or existing attachment.");
    }
    if (images.length) {
      pasteImages(editor, images);
      await waitFor(() => imagesReady(findEditor(), images), remaining(20_000),
        'Gemini did not confirm all image previews. Check the attachments in the draft.');
      checkChat();
      editor = findEditor();
      if (!editor || editorText(editor) || hasModal()) throw new Error("Gemini's draft changed during image upload.");
    }
    scan(); // settle anything that just finished, then treat the rest of the page as history
    for (const response of responses()) {
      if (!tracked.has(response)) handled.add(response);
    }
    const queriesBefore = new Set(document.querySelectorAll('user-query'));
    const expected = normalize(text);
    insertText(editor, text);
    const ownsDraft = () => {
      checkChat();
      const live = findEditor();
      return live && !hasModal() && normalize(editorText(live)) === expected &&
        (!images.length || imagesReady(live, images)) && live;
    };
    await waitFor(ownsDraft, remaining(4000), 'Gemini did not accept the complete draft.');

    const sendButton = () => inputButtons(findEditor()).find((b) => isSendButton(b) && !isDisabled(b));
    const button = await waitFor(sendButton, remaining(images.length ? 15_000 : 5000), null);
    const live = ownsDraft();
    if (!live || Date.now() >= deadline || (!button && (images.length || inputButtons(live).some(isSendButton)))) {
      throw new Error('The draft changed or Gemini has not enabled Send. Check the draft before sending.');
    }
    const submittedDraft = editorText(live);
    const newQueries = () => [...document.querySelectorAll('user-query')].filter((q) => !queriesBefore.has(q));
    const accepted = () => {
      checkChat();
      const queries = newQueries();
      const current = findEditor();
      return generating() || queries.some((q) => normalize(q.innerText).includes(expected)) ||
        (queries.length && current && !editorText(current));
    };
    expectReply = true;
    sentPath = location.pathname;
    try {
      if (button) button.click();
      else pressEnter(live);
      if (button && !await waitFor(accepted, remaining(3000))) {
        // A click can be ignored while the input controls settle. Retry only the submission,
        // and only if the exact draft is still present in the same idle composer.
        const retryEditor = ownsDraft();
        if (retryEditor === live && editorText(live) === submittedDraft && !newQueries().length &&
            Date.now() < deadline && sendButton() && !accepted()) pressEnter(live);
      }
      await waitFor(
        accepted,
        remaining(15_000),
        `Could not confirm submission. Check the latest turn and draft before sending again.${hiddenHint()}`,
      );
    } catch (err) {
      expectReply = false;
      throw err;
    }
    return { chat_path: location.pathname, submitted: true, image_count: images.length };
  }

  function status() {
    const editor = findEditor();
    return {
      ready: Boolean(editor),
      generating: editor ? generating(editor) : false,
      draft_chars: editor ? editorText(editor).length : 0,
      chat_path: location.pathname,
      responses: responses().length,
    };
  }

  async function run(command, args) {
    try {
      if (command === 'send') return { ok: true, result: await send(args) };
      if (command === 'status') return { ok: true, result: status() };
      return { ok: false, error: `Unknown Gemini page command '${command}'.` };
    } catch (err) {
      return { ok: false, error: err?.message || String(err) };
    }
  }

  // ------------------------------------------------------------------ lifecycle

  // Coming back to the Gemini tab is a good moment for the worker to reconnect to gemini-cli right away.
  function wake() {
    if (document.visibilityState === 'visible') notify({ type: MSG_WAKE });
  }

  const observer = new MutationObserver(queueScan);
  const timer = setInterval(scan, SCAN_INTERVAL_MS);

  function dispose() {
    observer.disconnect();
    clearInterval(timer);
    document.removeEventListener('visibilitychange', wake);
    window.removeEventListener('focus', wake);
    if (globalThis.__winGeminiNeon === api) delete globalThis.__winGeminiNeon;
  }

  const api = { alive, dispose, run, version: VERSION };
  globalThis.__winGeminiNeon = api;
  observer.observe(document.documentElement, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: ['aria-busy', 'class'],
  });
  document.addEventListener('visibilitychange', wake);
  window.addEventListener('focus', wake);
  scan();
  wake();
})();
