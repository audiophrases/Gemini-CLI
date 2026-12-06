import { MSG, errorMessage } from './shared.js';

const $ = (id) => document.getElementById(id);
const TITLES = { connected: 'Connected to web-ai-cli', connecting: 'Connecting…', disconnected: 'Not connected' };

let status = null;
let lastPicked = null;

async function ask(type, extra = {}) {
  const reply = await chrome.runtime.sendMessage({ type, ...extra });
  if (!reply?.ok) throw new Error(reply?.error || 'The extension did not answer.');
  return reply;
}

function showError(err) {
  const box = $('error');
  box.textContent = err ? errorMessage(err) : '';
  box.hidden = !err;
}

function connectedCount() {
  return (status?.terminals || []).filter((terminal) => terminal.state === 'connected').length;
}

function folderName(folder) {
  return folder.split(/[\\/]/).filter(Boolean).at(-1) || folder;
}

function terminalItem(terminal) {
  const item = document.createElement('li');
  item.dataset.state = terminal.problem ? 'problem' : terminal.state;
  const dot = document.createElement('span');
  dot.className = 'dot';
  dot.setAttribute('aria-hidden', 'true');
  const body = document.createElement('div');
  body.className = 'terminal';
  const name = document.createElement('p');
  name.className = 'terminal-name';
  if (terminal.folder) {
    const port = document.createElement('span');
    port.className = 'terminal-port';
    port.textContent = `port ${terminal.port}`;
    name.append(folderName(terminal.folder), ' ', port);
  } else {
    name.textContent = `Port ${terminal.port}`;
  }
  const meta = document.createElement('p');
  meta.className = 'terminal-meta';
  if (terminal.state === 'connected') {
    meta.textContent = [terminal.folder, terminal.chat && `Chat: ${terminal.chat}`].filter(Boolean).join(' · ') || terminal.detail;
    if (terminal.session) item.title = `Session tag: ${terminal.session}`;
  } else {
    meta.textContent = terminal.detail;
  }
  body.append(name, meta);
  item.append(dot, body);
  return item;
}

function renderStatus(next) {
  status = next;
  const count = connectedCount();
  $('status').dataset.state = next.state;
  $('status-title').textContent = next.picking
    ? 'Picking an element…'
    : count > 1 ? `Connected to ${count} terminals` : TITLES[next.state] || next.state;
  $('status-detail').textContent = next.detail;
  $('version').textContent = `v${next.version}`;
  const terminals = next.terminals || [];
  $('terminals').replaceChildren(...terminals.map(terminalItem));
  $('terminals').hidden = !terminals.length;
  if (next.last_port) $('port-last').textContent = `to ${next.last_port}`;
  renderPicked();
}

function renderPicked() {
  const section = $('picked');
  if (!lastPicked?.element) {
    section.hidden = true;
    return;
  }
  const { element, tab, sent } = lastPicked;
  section.hidden = false;
  $('picked-tag').textContent = `<${element.tag}>`;
  $('picked-page').textContent = tab?.title || tab?.url || '';
  $('picked-page').title = tab?.url || '';
  $('picked-selector').textContent = element.selector || '(no selector)';
  $('picked-text').textContent = element.text || '';
  $('picked-text').hidden = !element.text;
  const connected = status?.state === 'connected';
  $('send-picked').disabled = !connected;
  $('send-picked').textContent = sent ? 'Send again' : connectedCount() > 1 ? 'Send to the terminals' : 'Send to web-ai-cli';
  $('picked-sent').textContent = sent ? 'Sent ✓' : connected ? '' : 'Not sent: web-ai-cli is offline';
}

async function loadLastPicked() {
  ({ lastPicked = null } = await chrome.storage.session.get('lastPicked'));
  renderPicked();
}

async function init() {
  try {
    const reply = await ask(MSG.getStatus);
    renderStatus(reply.status);
    $('port').value = reply.status.port;
    if (reply.shortcut) {
      $('shortcut').textContent = reply.shortcut;
      $('shortcut').hidden = false;
    }
  } catch (err) {
    showError(err);
  }
  await loadLastPicked();
}

chrome.runtime.onMessage.addListener((msg) => {
  if (msg?.type === MSG.status) renderStatus(msg.status);
});

chrome.storage.session.onChanged.addListener((changes) => {
  if ('lastPicked' in changes) {
    lastPicked = changes.lastPicked.newValue ?? null;
    renderPicked();
  }
});

$('pick').addEventListener('click', async () => {
  showError(null);
  try {
    await ask(MSG.startPick);
    window.close(); // get out of the way so the page can be hovered
  } catch (err) {
    showError(err);
  }
});

$('copy-selector').addEventListener('click', async () => {
  const selector = lastPicked?.element?.selector;
  if (!selector) return;
  try {
    await navigator.clipboard.writeText(selector);
    $('picked-sent').textContent = 'Selector copied';
  } catch (err) {
    showError(err);
  }
});

$('send-picked').addEventListener('click', async () => {
  showError(null);
  try {
    await ask(MSG.sendPicked);
  } catch (err) {
    showError(err);
  }
});

$('port-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  showError(null);
  try {
    await ask(MSG.setPort, { port: Number($('port').value) });
  } catch (err) {
    showError(err);
  }
});

$('reconnect').addEventListener('click', async () => {
  showError(null);
  try {
    await ask(MSG.reconnect);
  } catch (err) {
    showError(err);
  }
});

init();
