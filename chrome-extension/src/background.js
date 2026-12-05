// Service worker: keeps a WebSocket open to gemini-cli on 127.0.0.1, answers its DOM requests,
// runs the element picker (started from the popup, the keyboard shortcut, or browser_pick), and relays
// messages to and from the Gemini chat (src/neon.js) so the user does not copy and paste them.
import {
  BRIDGE_PROTOCOL,
  CLOSE_BUSY,
  CLOSE_PROTOCOL_MISMATCH,
  DEFAULT_PORT,
  EXTENSION_HEADER,
  FEATURES,
  MSG,
  PROBE_PATH,
  errorMessage,
} from './shared.js';
import { deliverToChat } from './web-chat.js';

const INSPECTOR_FILE = 'src/inspector.js';
const NEON_FILE = 'src/neon.js';
const GEMINI_ORIGIN = 'https://gemini.google.com';
const KEEPALIVE_MS = 20_000; // Chrome keeps a worker alive while WebSocket traffic flows at least every 30 s.
const RECONNECT_ALARM = 'wg-reconnect'; // wakes a suspended worker to retry while gemini-cli is down
const MAX_RETRY_MS = 10_000;
const MAX_PICK_TIMEOUT_MS = 5 * 60_000;
const EXT_VERSION = chrome.runtime.getManifest().version;

// ---------------------------------------------------------------------------- connection to gemini-cli

const link = {
  socket: null, // WebSocket while CONNECTING/OPEN; cleared on close
  state: 'disconnected', // 'disconnected' | 'connecting' | 'connected'
  detail: 'Not connected yet.',
  server: null, // { name, version } from gemini-cli's welcome message
  port: DEFAULT_PORT,
  keepAlive: null,
  retryTimer: null,
  retryDelay: 1000,
  opening: null, // in-flight openSocket() promise, so concurrent wake-ups open one socket
};

async function getPort() {
  const { port } = await chrome.storage.local.get({ port: DEFAULT_PORT });
  return Number(port) || DEFAULT_PORT;
}

function connect() {
  if (link.socket) return Promise.resolve();
  link.opening ??= openSocket().finally(() => {
    link.opening = null;
  });
  return link.opening;
}

// Ask over plain HTTP whether gemini-cli is listening. Chrome records every refused WebSocket as an
// error on chrome://extensions, but a refused fetch is silent, so only open the socket once this passes.
// Returns null when it is safe to connect, otherwise the reason to show.
async function probe(port) {
  const origin = `chrome-extension://${chrome.runtime.id}`;
  let response;
  try {
    response = await fetch(`http://127.0.0.1:${port}${PROBE_PATH}`, {
      cache: 'no-store',
      headers: { [EXTENSION_HEADER]: origin },
      signal: AbortSignal.timeout(3000),
    });
  } catch {
    return `gemini-cli is not running on port ${port}. Start it in a terminal; this reconnects automatically.`;
  }
  const body = (await response.text().catch(() => '')).trim();
  if (response.status === 403) {
    return `gemini-cli on port ${port} refused this extension (${origin}). Start it with --bridge-allow-origin ${origin}.`;
  }
  if (!response.ok || !body.startsWith('win-gemini-bridge/')) {
    return `Port ${port} is used by another program (HTTP ${response.status}). Use a free port for both gemini-cli --bridge-port and this extension.`;
  }
  if (body !== BRIDGE_PROTOCOL) {
    return `gemini-cli speaks ${body}, this extension speaks ${BRIDGE_PROTOCOL}. Update whichever is older.`;
  }
  return null;
}

async function openSocket() {
  clearTimeout(link.retryTimer);
  const port = await getPort();
  if (link.socket) return;
  link.port = port;
  const problem = await probe(port);
  if (link.socket) return;
  if (problem) {
    setState('disconnected', problem);
    scheduleRetry();
    return;
  }
  let socket;
  try {
    socket = new WebSocket(`ws://127.0.0.1:${port}/`);
  } catch (err) {
    setState('disconnected', `Bad bridge address: ${errorMessage(err)}`);
    return;
  }
  link.socket = socket;
  setState('connecting', `Connecting to gemini-cli on port ${port}…`);

  socket.addEventListener('open', () => {
    if (link.socket !== socket) return;
    send({
      type: 'hello',
      protocol: BRIDGE_PROTOCOL,
      extension_version: EXT_VERSION,
      user_agent: navigator.userAgent,
      features: FEATURES,
    });
    link.keepAlive = setInterval(() => send({ type: 'ping', t: Date.now() }), KEEPALIVE_MS);
  });
  socket.addEventListener('message', (event) => onSocketMessage(socket, event.data));
  socket.addEventListener('close', (event) => onSocketClose(socket, event));
}

function onSocketMessage(socket, raw) {
  if (link.socket !== socket || typeof raw !== 'string') return;
  let msg;
  try {
    msg = JSON.parse(raw);
  } catch {
    return;
  }
  if (msg?.type === 'welcome') {
    if (msg.protocol !== BRIDGE_PROTOCOL) {
      setState(
        'disconnected',
        `gemini-cli speaks ${msg.protocol}, this extension speaks ${BRIDGE_PROTOCOL}. Update whichever is older.`,
      );
      socket.close(CLOSE_PROTOCOL_MISMATCH, 'protocol mismatch');
      return;
    }
    link.server = { name: msg.server, version: msg.version, provider: msg.chat_provider ?? 'gemini' };
    link.retryDelay = 1000;
    setState('connected', `Connected to ${msg.server} ${msg.version} on port ${link.port}.`);
    flushHeldReplies();
  } else if (msg?.type === 'request') {
    handleRequest(msg);
  }
}

function onSocketClose(socket, event) {
  if (link.socket !== socket) return;
  const wasConnected = link.state === 'connected';
  forgetSocket();
  if (event.code === CLOSE_BUSY) {
    // Retrying right away would only bounce again; the 30 s alarm keeps trying.
    setState('disconnected', 'gemini-cli is already connected to another Chrome profile.');
    return;
  }
  if (event.code === CLOSE_PROTOCOL_MISMATCH) {
    if (link.state !== 'disconnected') setState('disconnected', `Protocol mismatch: ${event.reason || 'update the older side'}.`);
    return;
  }
  setState(
    'disconnected',
    wasConnected
      ? 'gemini-cli closed the connection (it may have exited).'
      : `Could not reach gemini-cli on port ${link.port}. Start it in a terminal, or check the port below.`,
  );
  scheduleRetry();
}

function forgetSocket() {
  link.socket = null;
  link.server = null;
  pendingChat = null;
  clearInterval(link.keepAlive);
  if (pick?.origin === 'request') cancelPick('gemini-cli disconnected.');
}

function scheduleRetry() {
  clearTimeout(link.retryTimer);
  link.retryTimer = setTimeout(connect, link.retryDelay);
  link.retryDelay = Math.min(link.retryDelay * 2, MAX_RETRY_MS);
}

async function setPort(value) {
  const port = Number(value);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('The port must be a whole number from 1 to 65535.');
  await chrome.storage.local.set({ port });
  link.retryDelay = 1000;
  const old = link.socket;
  if (old) {
    forgetSocket();
    old.close(1000, 'port changed');
  }
  await connect();
}

function send(payload) {
  const socket = link.socket;
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(payload));
  return true;
}

// ---------------------------------------------------------------------------- status: badge + popup

function statusSnapshot() {
  return {
    state: link.state,
    detail: link.detail,
    port: link.port,
    server: link.server,
    picking: Boolean(pick),
    version: EXT_VERSION,
  };
}

function setState(state, detail) {
  link.state = state;
  link.detail = detail;
  refreshStatus();
}

function refreshStatus() {
  const text = pick ? 'PICK' : link.state === 'connected' ? 'ON' : '';
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color: pick ? '#b45309' : '#15803d' });
  chrome.action.setTitle({ title: `Web AI CLI Bridge: ${link.detail}` });
  // Rejects when no popup is open to receive it; that is fine.
  chrome.runtime.sendMessage({ type: MSG.status, status: statusSnapshot() }).catch(() => {});
}

function flashBadgeError(message) {
  chrome.action.setBadgeText({ text: '!' });
  chrome.action.setBadgeBackgroundColor({ color: '#b91c1c' });
  chrome.action.setTitle({ title: `Web AI CLI Bridge: ${message}` });
  setTimeout(refreshStatus, 4000);
}

// ---------------------------------------------------------------------------- requests from gemini-cli

const METHODS = {
  'tabs.list': () => listTabs(),
  'dom.query': (params) => runInTab(params.tab_id, 'query', params),
  'dom.inspect': (params) => runInTab(params.tab_id, 'inspect', params),
  'dom.pick': (params) => requestPick(params),
  'neon.send': (params) => neonSend(params),
  'chat.send': (params) => webChatSend(params),
  'neon.status': () => neonStatus(),
};

async function handleRequest({ id, method, params }) {
  let reply;
  try {
    const handler = METHODS[method];
    if (!handler) throw new Error(`Unknown bridge method '${method}'.`);
    reply = { type: 'response', id, ok: true, result: await handler(params || {}) };
  } catch (err) {
    reply = { type: 'response', id, ok: false, error: errorMessage(err) };
  }
  send(reply);
}

function tabSummary(tab) {
  return { id: tab.id, window_id: tab.windowId, title: tab.title || '', url: tab.url || tab.pendingUrl || '' };
}

function isScriptableUrl(url) {
  return /^(https?|file):/i.test(url) && !/^https:\/\/(chromewebstore\.google\.com|chrome\.google\.com\/webstore)/i.test(url);
}

async function listTabs() {
  const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const tabs = await chrome.tabs.query({});
  return {
    default_tab_id: focused?.id ?? null,
    tabs: tabs.map((tab) => ({
      ...tabSummary(tab),
      active: tab.active,
      status: tab.status,
      scriptable: isScriptableUrl(tab.url || tab.pendingUrl || ''),
    })),
  };
}

async function resolveTab(tabId) {
  if (tabId !== undefined && tabId !== null) {
    try {
      return await chrome.tabs.get(Number(tabId));
    } catch {
      throw new Error(`No open tab has id ${tabId}. Call browser_tabs to list the open tabs.`);
    }
  }
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new Error('Chrome has no active tab to inspect.');
  return tab;
}

async function runInTab(tabId, command, params) {
  const tab = await resolveTab(tabId);
  const result = await callInspector(tab, command, params);
  return { tab: tabSummary(tab), ...result };
}

// Inject the inspector (idempotent) into the tab's top frame, then call one of its commands.
async function callInspector(tab, command, params = {}) {
  const target = { tabId: tab.id };
  try {
    await chrome.scripting.executeScript({ target, files: [INSPECTOR_FILE] });
  } catch (err) {
    throw new Error(
      `Cannot inspect tab ${tab.id} (${tab.url || 'unknown URL'}): ${errorMessage(err).replace(/\.?$/, '.')} ` +
        "Chrome blocks extensions on chrome:// pages, the Chrome Web Store and other extensions' pages; " +
        'file:// pages need "Allow access to file URLs" on the extension\'s details page.',
    );
  }
  const [injection] = await chrome.scripting.executeScript({
    target,
    func: (cmd, args) => globalThis.__winGeminiInspector.run(cmd, args),
    args: [command, params],
  });
  const reply = injection?.result;
  if (!reply) throw new Error('The page returned no result (it may have navigated away). Try again.');
  if (!reply.ok) throw new Error(reply.error);
  return reply.result;
}

function stopPickerIn(tabId) {
  chrome.scripting
    .executeScript({ target: { tabId }, func: () => globalThis.__winGeminiInspector?.run('stopPicker', {}) })
    .catch(() => {}); // tab closed or navigated: nothing left to stop
}

// ---------------------------------------------------------------------------- the Gemini chat (src/neon.js)

const MAX_SEND_TIMEOUT_MS = 10 * 60_000;
const HELD_REPLY_TTL_MS = 30_000;
const heldReplies = []; // finished replies that arrived while the socket to gemini-cli was still opening
let pendingChat = null;

async function webChatSend(params) {
  const url = new URL(params.url);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || link.server?.provider !== 'web') {
    throw new Error('Select an HTTP or HTTPS chat URL in the CLI.');
  }
  let tab;
  if (params.new_chat) {
    pendingChat = null;
    tab = await chrome.tabs.create({ url: url.href, active: true });
    const deadline = Date.now() + 20000;
    do {
      tab = await chrome.tabs.get(tab.id);
      if (tab.status === 'complete' && tab.url === url.href) break;
      if (Date.now() >= deadline) throw new Error('The chat URL did not load. Use the final signed-in URL.');
      await new Promise(resolve => setTimeout(resolve, 200));
    } while (true);
  } else {
    if (!Number.isInteger(params.tab_id)) throw new Error('Open a relay chat first with [b].');
    tab = await chrome.tabs.get(params.tab_id);
    if (!tab.url || new URL(tab.url).origin !== url.origin || tab.url !== params.chat_path) {
      throw new Error('The selected tab now shows a different chat.');
    }
    await chrome.tabs.update(tab.id, { active: true });
  }
  const delivery = { id: params.delivery_id, tab: tab.id, origin: url.origin };
  if (params.submit) pendingChat = delivery;
  try {
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id }, func: deliverToChat,
      args: [{ url: tab.url, text: params.text, selectors: params.selectors || {}, submit: params.submit,
        new_chat: Boolean(params.new_chat), delivery_id: delivery.id }],
    });
    if (!injection?.result || injection.result.error) throw new Error(injection?.result?.error || 'Check the chat draft and selectors.');
    delivery.documentId = injection.documentId;
    return { ...injection.result, tab: tabSummary(tab) };
  } catch (error) {
    if (pendingChat === delivery) pendingChat = null;
    throw error;
  }
}

function isGeminiUrl(url) {
  return typeof url === 'string' && url.startsWith(`${GEMINI_ORIGIN}/`);
}

function chatPath(url) {
  try {
    return new URL(url).pathname;
  } catch {
    return '';
  }
}

// A blank new chat: /app, or /u/<n>/app for a second signed-in account.
function isNewChatPath(path) {
  return /^(\/u\/\d+)?\/app\/?$/.test(path);
}

// A new chat gets its own path (/app -> /app/<id>) once its first message is sent.
function sameChat(expected, actual) {
  if (expected === actual) return true;
  return isNewChatPath(expected) && actual.startsWith(`${expected.replace(/\/$/, '')}/`);
}

async function geminiTabs() {
  const tabs = await chrome.tabs.query({ url: `${GEMINI_ORIGIN}/*` });
  return tabs.sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0));
}

// Inject the Gemini content script (idempotent; the manifest usually has already) and call one command.
async function callNeon(tab, command, params = {}) {
  const target = { tabId: tab.id };
  try {
    await chrome.scripting.executeScript({ target, files: [NEON_FILE] });
  } catch (err) {
    throw new Error(`Cannot reach the Gemini tab ${tab.id}: ${errorMessage(err)}`);
  }
  const [injection] = await chrome.scripting.executeScript({
    target,
    func: (cmd, args) => globalThis.__winGeminiNeon?.run(cmd, args),
    args: [command, params],
  });
  const reply = injection?.result;
  if (!reply) throw new Error('The Gemini tab returned no result (it may have navigated away). Try again.');
  if (!reply.ok) throw new Error(reply.error);
  return reply.result;
}

async function waitForTabLoaded(tabId, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === 'complete' && isGeminiUrl(tab.url)) return tab;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error('The new Gemini tab did not finish loading in time.');
}

// Where a message from gemini-cli goes: the relay chat it names, a new chat, or else the Gemini tab the
// user looked at last.
async function neonTargetTab({ tab_id: tabId, chat_path: expectedPath, new_chat: newChat }) {
  const tabs = await geminiTabs();
  if (newChat) {
    const blank = tabs.find((tab) => tab.status === 'complete' && isNewChatPath(chatPath(tab.url)));
    if (blank) return blank;
    // Keep the account of the Gemini tab used last (…/u/1/app for a second signed-in account).
    const prefix = tabs.length ? chatPath(tabs[0].url).match(/^\/u\/\d+/)?.[0] || '' : '';
    const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    const created = await chrome.tabs.create({
      url: `${GEMINI_ORIGIN}${prefix}/app`,
      active: true,
      ...(focused ? { windowId: focused.windowId } : {}),
    });
    return waitForTabLoaded(created.id, 30_000);
  }
  if (tabId !== undefined && tabId !== null) {
    const named = tabs.find((tab) => tab.id === Number(tabId));
    if (named && (!expectedPath || sameChat(expectedPath, chatPath(named.url)))) return named;
    // The chat may now be open in another tab; otherwise refuse rather than post into the wrong conversation.
    const moved = expectedPath && tabs.find((tab) => sameChat(expectedPath, chatPath(tab.url)));
    if (moved) return moved;
    throw new Error(
      named
        ? 'The Gemini tab gemini-cli was using now shows a different chat.'
        : 'The Gemini tab gemini-cli was using has been closed or has left Gemini.',
    );
  }
  if (!tabs.length) throw new Error(`No Gemini tab is open. Open ${GEMINI_ORIGIN}/app in Chrome.`);
  const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return focused && isGeminiUrl(focused.url) ? focused : tabs[0];
}

async function neonSend(params) {
  const submit = params.submit !== false;
  const timeoutMs = Math.min(Math.max(Number(params.timeout_ms) || 120_000, 5_000), MAX_SEND_TIMEOUT_MS);
  const tab = await neonTargetTab(params);
  // Chrome may hold back rendering in background tabs, so bring the chat to the front of its window; that
  // does not take focus from the terminal. Text left in the box for the user to finish also focuses Chrome.
  if (params.activate !== false || !submit) await chrome.tabs.update(tab.id, { active: true });
  if (!submit) await chrome.windows.update(tab.windowId, { focused: true });
  const result = await callNeon(tab, 'send', {
    text: String(params.text ?? ''), images: params.images || [], submit, timeout_ms: timeoutMs,
    chat_path: chatPath(tab.url),
  });
  return { tab: tabSummary(await chrome.tabs.get(tab.id)), ...result };
}

async function neonStatus() {
  const tabs = [];
  for (const tab of await geminiTabs()) {
    let page;
    try {
      page = await callNeon(tab, 'status');
    } catch (err) {
      page = { error: errorMessage(err) };
    }
    tabs.push({ ...tabSummary(tab), active: tab.active, ...page });
  }
  return { tabs };
}

function forwardReply(tab, reply) {
  const data = {
    tab: tabSummary(tab),
    turn_id: reply?.turn_id ?? null,
    chat_path: String(reply?.chat_path ?? ''),
    text: String(reply?.text ?? ''),
    code_blocks: Array.isArray(reply?.code_blocks) ? reply.code_blocks : [],
    prompt_is_relay: Boolean(reply?.prompt_is_relay),
    answered_send: Boolean(reply?.answered_send),
    finished_at: Date.now(),
  };
  if (link.state === 'connected' && send({ type: 'event', event: 'neon_reply', data })) return;
  // Hold it only across a reconnect in progress; with gemini-cli not running there is no one to tell.
  if (!link.socket && !link.opening) return;
  heldReplies.push(data);
  heldReplies.splice(0, Math.max(0, heldReplies.length - 5));
}

function flushHeldReplies() {
  while (heldReplies.length) {
    const data = heldReplies.shift();
    if (link.server?.provider === 'gemini' && Date.now() - data.finished_at <= HELD_REPLY_TTL_MS) send({ type: 'event', event: 'neon_reply', data });
  }
}

// Tabs that were open before the extension was installed or reloaded get the content script now.
async function injectNeonIntoOpenTabs() {
  for (const tab of await geminiTabs()) {
    chrome.scripting.executeScript({ target: { tabId: tab.id }, files: [NEON_FILE] }).catch(() => {});
  }
}

// ---------------------------------------------------------------------------- element picker

// At most one pick session. origin 'request' = browser_pick from gemini-cli, 'user' = popup or shortcut.
// The session follows the user across tab switches until they click, press Esc, or it times out.
let pick = null; // { origin, tabId, timer, armError, settle: { resolve, reject } }

async function beginPick({ origin, tabId, timeoutMs }) {
  const tab = await resolveTab(tabId);
  if (tabId !== undefined && tabId !== null) {
    await chrome.tabs.update(tab.id, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
  }
  cancelPick('Replaced by a newer pick request.');

  const session = { origin, tabId: null, timer: null, armError: null, settle: null };
  const done = new Promise((resolve, reject) => {
    session.settle = { resolve, reject };
  });
  done.catch(() => {}); // user sessions never await it
  pick = session;
  if (timeoutMs) {
    session.timer = setTimeout(() => {
      if (pick !== session) return;
      const hint = session.armError ? ` The active tab could not be used: ${session.armError}` : '';
      cancelPick(`No element was picked within ${Math.round(timeoutMs / 1000)} s.${hint}`);
    }, timeoutMs);
  }
  refreshStatus();
  const armed = await armPicker(tab);
  return { session, done, armed };
}

async function armPicker(tab) {
  const session = pick;
  if (!session) return false;
  try {
    await callInspector(tab, 'startPicker', { origin: session.origin });
  } catch (err) {
    if (pick === session) session.armError = errorMessage(err);
    return false;
  }
  if (pick !== session) {
    stopPickerIn(tab.id); // superseded while injecting
    return false;
  }
  session.tabId = tab.id;
  session.armError = null;
  return true;
}

async function beginUserPick() {
  const { session, armed } = await beginPick({ origin: 'user' });
  if (!armed) {
    const reason = session.armError || 'This tab cannot be inspected.';
    cancelPick(reason);
    throw new Error(reason);
  }
}

async function requestPick(params) {
  const timeoutMs = Math.min(Math.max(Number(params.timeout_ms) || 90_000, 5_000), MAX_PICK_TIMEOUT_MS);
  // If the active tab cannot be scripted, keep waiting: the user may switch to the tab they mean.
  const { done } = await beginPick({ origin: 'request', tabId: params.tab_id, timeoutMs });
  return done;
}

function cancelPick(reason) {
  const session = pick;
  if (!session) return;
  pick = null;
  clearTimeout(session.timer);
  if (session.tabId !== null) stopPickerIn(session.tabId);
  session.settle.reject(new Error(reason));
  refreshStatus();
}

function finishPick(tab, element) {
  const session = pick;
  const result = { tab: tabSummary(tab), element };
  if (session) {
    pick = null;
    clearTimeout(session.timer);
    if (session.tabId !== null && session.tabId !== tab.id) stopPickerIn(session.tabId);
  }
  refreshStatus();
  if (session?.origin === 'request') {
    session.settle.resolve(result); // becomes the browser_pick tool result
    rememberPick(result, true);
    return;
  }
  // A user pick (or one that outlived a worker restart): push it to gemini-cli as an event.
  session?.settle.resolve(result);
  deliverUserPick(result);
}

function deliverUserPick(result) {
  const sent = link.state === 'connected' && send({ type: 'event', event: 'element_picked', data: result });
  rememberPick(result, sent);
  return sent;
}

async function rememberPick(result, sent) {
  await chrome.storage.session.set({ lastPicked: { ...result, picked_at: Date.now(), sent } });
}

async function resendLastPick() {
  const { lastPicked } = await chrome.storage.session.get('lastPicked');
  if (!lastPicked) throw new Error('Nothing has been picked yet.');
  if (link.state !== 'connected') throw new Error('gemini-cli is not connected.');
  const { tab, element } = lastPicked;
  if (!deliverUserPick({ tab, element })) throw new Error('Sending failed; gemini-cli may have just disconnected.');
}

// Follow the user to whichever tab they activate, and re-arm after the page navigates.
chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  const session = pick;
  if (!session || session.tabId === tabId) return;
  if (session.tabId !== null) stopPickerIn(session.tabId);
  session.tabId = null;
  try {
    await armPicker(await chrome.tabs.get(tabId));
  } catch {
    // tab closed while switching
  }
});

chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (pick && pick.tabId === tabId && info.status === 'complete') armPicker(tab);
});

chrome.tabs.onRemoved.addListener((tabId) => {
  if (pick && pick.tabId === tabId) pick.tabId = null;
});

// ---------------------------------------------------------------------------- messages, commands, wake-ups

const POPUP_HANDLERS = {
  [MSG.getStatus]: async () => {
    if (!link.socket) connect(); // opening the popup is a good moment to retry
    const shortcut = (await chrome.commands.getAll()).find((c) => c.name === 'pick-element')?.shortcut || '';
    return { status: statusSnapshot(), shortcut };
  },
  [MSG.startPick]: async () => {
    await beginUserPick();
    return {};
  },
  [MSG.sendPicked]: async () => {
    await resendLastPick();
    return {};
  },
  [MSG.reconnect]: async () => {
    link.retryDelay = 1000;
    await connect();
    return {};
  },
  [MSG.setPort]: async (msg) => {
    await setPort(msg.port);
    return {};
  },
};

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id) return undefined;
  if (msg?.type === MSG.picked && sender.tab) {
    finishPick(sender.tab, msg.element);
    return undefined;
  }
  if (msg?.type === MSG.pickCancelled && sender.tab) {
    if (pick && pick.tabId === sender.tab.id) cancelPick('The user cancelled the picker (Esc).');
    return undefined;
  }
  if (msg?.type === MSG.neonReply && sender.tab && isGeminiUrl(sender.tab.url)) {
    if (!link.server || link.server.provider === 'gemini') forwardReply(sender.tab, msg.reply);
    return undefined;
  }
  if (msg?.type === 'wg:chat-reply') {
    if (link.server?.provider === 'web' && pendingChat && sender.frameId === 0 &&
        msg.delivery_id === pendingChat.id && sender.tab?.id === pendingChat.tab &&
        sender.origin === pendingChat.origin && sender.documentId === pendingChat.documentId &&
        msg.chat_path === sender.tab.url) {
      pendingChat = null;
      send({ type: 'event', event: 'chat_reply', data: {
        tab: tabSummary(sender.tab), chat_path: msg.chat_path, delivery_id: msg.delivery_id,
        text: msg.text, code_blocks: msg.code_blocks, finished_at: Date.now(),
      } });
    }
    return undefined;
  }
  if (msg?.type === MSG.wake) {
    if (!link.socket) {
      link.retryDelay = 1000;
      connect();
    }
    return undefined;
  }
  const handler = POPUP_HANDLERS[msg?.type];
  if (!handler) return undefined;
  handler(msg).then(
    (result) => sendResponse({ ok: true, ...result }),
    (err) => sendResponse({ ok: false, error: errorMessage(err) }),
  );
  return true; // keep the channel open for the async reply
});

chrome.commands.onCommand.addListener((command) => {
  if (command === 'pick-element') beginUserPick().catch((err) => flashBadgeError(errorMessage(err)));
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === RECONNECT_ALARM) connect();
});

async function ensureReconnectAlarm() {
  if (!(await chrome.alarms.get(RECONNECT_ALARM))) {
    await chrome.alarms.create(RECONNECT_ALARM, { periodInMinutes: 0.5 });
  }
}

chrome.runtime.onInstalled.addListener(() => {
  ensureReconnectAlarm();
  injectNeonIntoOpenTabs();
});
chrome.runtime.onStartup.addListener(ensureReconnectAlarm);

// Handy from the service worker console, and used by the end-to-end test.
globalThis.winGeminiBridge = { connect, status: statusSnapshot, pick: beginUserPick };

ensureReconnectAlarm();
refreshStatus();
connect();
