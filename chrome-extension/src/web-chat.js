// Chrome serializes this function into the chosen tab's isolated world. Keep its helpers local.
export async function deliverToChat({ url, text, selectors, submit, new_chat: newChat, delivery_id: deliveryId }) {
  try {
    const start = location.href;
    if (start !== url) throw new Error('The selected tab changed URL before delivery.');
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
    const editorSelector = selectors.composer || 'textarea, [contenteditable="true"], [contenteditable="plaintext-only"]';
    const replySelector = selectors.reply || '[data-message-author-role="assistant"], [data-role="assistant"], [data-testid="assistant-message"]';
    const busySelector = selectors.busy || 'button[aria-label^="stop" i], [data-testid="stop-button"], [aria-busy="true"]';
    const userSelector = selectors.user || '[data-message-author-role="user"], [data-role="user"], [data-testid="user-message"]';
    const sendSelector = selectors.send || 'button[type="submit"], button[aria-label^="send" i], button[data-testid="send-button"]';
    const normalize = s => s.replace(/\s+/gu, ' ').trim();
    const textOf = el => el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement ? el.value : el.innerText;
    const busy = () => all(busySelector).length > 0;
    // Validate all selectors before modifying a draft.
    for (const selector of [editorSelector, replySelector, sendSelector, busySelector, userSelector]) document.querySelector(selector);
    async function waitFor(check, ms) {
      const deadline = Date.now() + ms;
      do { const value = check(); if (value) return value; await sleep(100); } while (Date.now() < deadline);
      return null;
    }
    const getEditor = () => {
      const editors = all(editorSelector).filter(el => !el.disabled && !el.readOnly &&
        (el.isContentEditable || el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement));
      if (editors.length > 1) throw new Error('Multiple editors matched. Set --composer-selector.');
      return editors[0];
    };
    const editor = await waitFor(getEditor, 8000);
    if (!editor || location.href !== start) throw new Error('Chat editor unavailable. Check the URL and --composer-selector.');
    const before = textOf(editor);
    if (submit && (before.trim() || busy() || [...(editor.closest('form')?.querySelectorAll('input[type=file]') || [])].some(el => el.files.length))) {
      throw new Error('The chat is generating or already has a draft. Check it before continuing.');
    }
    const oldReplies = all(replySelector).length, oldUsers = all(userSelector).length;
    const value = before ? before + '\n\n' + text : text;
    editor.focus();
    if (editor.isContentEditable) {
      const range = document.createRange();
      range.selectNodeContents(editor); range.collapse(false);
      const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
      document.execCommand('insertText', false, (before ? '\n\n' : '') + text);
    } else {
      const proto = editor instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(editor, value);
      editor.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const ownsDraft = () => location.href === start && getEditor() === editor && normalize(textOf(editor)) === normalize(value);
    if (!ownsDraft()) throw new Error('The editor did not accept the complete draft.');
    if (!submit) return { submitted: false, chat_path: start };
    const button = await waitFor(() => {
      const buttons = all(sendSelector, selectors.send ? document : editor.closest('form') || document);
      if (buttons.length > 1) throw new Error('Multiple send buttons matched. Set --send-selector.');
      return buttons.find(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
    }, 4000);
    if (!button || !ownsDraft() || busy()) throw new Error('Could not confirm the send button and draft. Check --send-selector.');
    const expected = normalize(text);
    const recentUsers = () => all(userSelector).slice(oldUsers);
    const matchesPrompt = user => normalize(user.innerText) === expected;
    let conversationUrl = start;
    const sameTurn = () => {
      const users = recentUsers();
      if (users.length > 1 || (users.length && !matchesPrompt(users[0]))) return false;
      if (location.href === conversationUrl) return true;
      // Some apps assign the conversation URL only after the first prompt appears.
      if (!newChat || conversationUrl !== start || location.origin !== new URL(start).origin || users.length !== 1) return false;
      conversationUrl = location.href;
      return true;
    };
    const newReply = () => {
      const replies = all(replySelector);
      return replies.length === oldReplies + 1 ? replies.at(-1) : null;
    };
    // Only watch the reply to this submission. History and unrelated conversations stay in the tab.
    globalThis.__webAIChatDelivery = deliveryId;
    button.click();
    const accepted = await waitFor(() => sameTurn() && (recentUsers().some(matchesPrompt) || busy() || newReply()), 8000);
    if (!accepted) throw new Error('Submission was not confirmed. Inspect the chat before pasting again.');
    const watch = async () => {
      const deadline = Date.now() + 10 * 60_000;
      let previous = '', since = Date.now();
      while (Date.now() < deadline && globalThis.__webAIChatDelivery === deliveryId && sameTurn()) {
        const el = newReply();
        const answer = el?.innerText.trim() || '';
        if (answer !== previous || busy()) { previous = answer; since = Date.now(); }
        if (answer && Date.now() - since >= 3000) {
          const code_blocks = [...el.querySelectorAll('pre')].map(pre => ({ code: pre.textContent }));
          await chrome.runtime.sendMessage({ type: 'wg:chat-reply', delivery_id: deliveryId,
            chat_path: location.href, text: answer, code_blocks });
          return;
        }
        await sleep(300);
      }
    };
    watch().catch(() => {}); // The extension or tab may have closed during generation.
    return { submitted: true, chat_path: location.href };
  } catch (error) {
    return { error: error.message || String(error) };
  }
}
