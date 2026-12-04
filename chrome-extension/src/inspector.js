// Injected on demand by the Win-Gemini Bridge service worker into a tab's top frame (isolated world).
// Defines globalThis.__winGeminiInspector.run(command, params) once per page and extension version;
// re-injection is a no-op. Everything returned is structured-cloneable and has secrets (passwords,
// hidden fields, tokens, script bodies) redacted before it leaves the page.
(() => {
  // A tab keeps its isolated world (and this global) across extension reloads, so an update must
  // replace the copy an older version left behind instead of reusing its old code.
  const VERSION = chrome.runtime.getManifest().version;
  const previous = globalThis.__winGeminiInspector;
  if (previous?.version === VERSION) return;
  previous?.run('stopPicker', {});

  // Must match MSG.picked / MSG.pickCancelled in shared.js (content scripts cannot import modules).
  const MSG_PICKED = 'wg:picked';
  const MSG_PICK_CANCELLED = 'wg:pick-cancelled';

  const REDACTED = '<redacted>';
  const SECRET_FIELD_RE = /passw|passcode|pwd|secret|token|csrf|xsrf|api[-_]?key|session|otp|cvv|cvc|card[-_]?n|ssn/i;
  const SECRET_AUTOCOMPLETE_RE = /password|one-time-code|cc-number|cc-csc|cc-exp/i;
  const SECRET_ATTR_RE = /token|csrf|xsrf|secret|nonce|api[-_]?key|passw/i;
  const KEY_ATTRS = ['href', 'src', 'name', 'type', 'placeholder', 'aria-label', 'title', 'alt', 'for', 'action',
    'method', 'contenteditable', 'data-testid', 'data-test-id', 'data-qa', 'data-cy'];
  const STABLE_ATTRS = ['data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-cy', 'name', 'aria-label',
    'placeholder'];
  // Hashed or state classes make brittle selectors (Angular, CSS modules, emotion, styled-components).
  const UNSTABLE_CLASS_RE =
    /^(ng-|_ng|cdk-)|\d{4,}|_[A-Za-z0-9]{5,}$|^css-[a-z0-9]+$|^sc-|^(is|has)-|^(active|hover|focus|focused|selected|open|show|visible|hidden|disabled)$/;
  const DEFAULT_STYLES = ['display', 'position', 'visibility', 'opacity', 'z-index', 'width', 'height', 'margin',
    'padding', 'color', 'background-color', 'font-family', 'font-size', 'font-weight', 'line-height', 'border',
    'border-radius', 'overflow', 'cursor', 'pointer-events'];
  const VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source',
    'track', 'wbr']);
  const INPUT_ROLES = { button: 'button', submit: 'button', reset: 'button', image: 'button', checkbox: 'checkbox',
    radio: 'radio', range: 'slider', search: 'searchbox', number: 'spinbutton' };
  const TAG_ROLES = { button: 'button', nav: 'navigation', main: 'main', header: 'banner', footer: 'contentinfo',
    aside: 'complementary', form: 'form', dialog: 'dialog', img: 'img', ul: 'list', ol: 'list', li: 'listitem',
    table: 'table', textarea: 'textbox', select: 'combobox', option: 'option', progress: 'progressbar',
    article: 'article', h1: 'heading', h2: 'heading', h3: 'heading', h4: 'heading', h5: 'heading', h6: 'heading' };
  const MAX_ATTR_CHARS = 300;
  const SUMMARY_TEXT_CHARS = 160;
  const DETAIL_TEXT_CHARS = 2000;
  const MAX_QUERY_RESULTS = 50;
  const HTML_NS = 'http://www.w3.org/1999/xhtml';

  // -------------------------------------------------------------------------- small helpers

  const squash = (s) => String(s).replace(/\s+/g, ' ').trim();
  const clip = (s, n) => (s.length > n ? `${s.slice(0, n)}… (+${s.length - n} chars)` : s);
  const clamp = (n, lo, hi) => Math.min(Math.max(Number.isFinite(n) ? n : lo, lo), hi);
  const escapeText = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const escapeAttr = (s) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;');
  const idOf = (el) => el.getAttribute('id') || '';
  const cssString = (s) => `"${s.replace(/["\\]/g, '\\$&').replace(/\n/g, '\\a ')}"`;

  function label(el) {
    let s = el.localName;
    if (idOf(el)) s += `#${idOf(el)}`;
    const classes = [...el.classList].slice(0, 3);
    if (classes.length) s += `.${classes.join('.')}`;
    return s;
  }

  // -------------------------------------------------------------------------- redaction

  function isSensitiveField(el) {
    const tag = el.localName;
    if (tag !== 'input' && tag !== 'textarea') return false;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (type === 'password' || type === 'hidden') return true;
    const autocomplete = el.getAttribute('autocomplete') || '';
    return SECRET_AUTOCOMPLETE_RE.test(autocomplete) || SECRET_FIELD_RE.test(`${el.getAttribute('name') || ''} ${idOf(el)}`);
  }

  function attrValue(el, name, value) {
    if (SECRET_ATTR_RE.test(name)) return REDACTED;
    if (name === 'value' && isSensitiveField(el)) return REDACTED;
    return clip(value, MAX_ATTR_CHARS);
  }

  function formValue(el) {
    const tag = el.localName;
    if (tag === 'input') {
      if (el.type === 'checkbox' || el.type === 'radio') return el.checked ? 'checked' : 'unchecked';
      if (el.type === 'file') return `${el.files?.length || 0} file(s) selected`;
      return isSensitiveField(el) ? REDACTED : clip(el.value, 500);
    }
    if (tag === 'textarea') return isSensitiveField(el) ? REDACTED : clip(el.value, 500);
    if (tag === 'select') return [...el.selectedOptions].map((o) => squash(o.text)).join(', ');
    return undefined;
  }

  function textOf(el) {
    const tag = el.localName;
    if (tag === 'script' || tag === 'style') return `(${el.textContent.length} chars of ${tag} omitted)`;
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return '';
    return squash((el instanceof HTMLElement ? el.innerText : el.textContent) || '');
  }

  // Serialize outer HTML within a character budget, never emitting script/style bodies, SVG internals,
  // comments, secret attributes or sensitive field values.
  function sanitizedHTML(root, budget) {
    let out = '';
    let truncated = false;
    const emit = (s) => {
      if (truncated) return false;
      if (out.length + s.length > budget) {
        out += s.slice(0, Math.max(0, budget - out.length));
        truncated = true;
        return false;
      }
      out += s;
      return true;
    };
    const walk = (node, inPre) => {
      if (truncated) return;
      if (node.nodeType === Node.TEXT_NODE) {
        const text = inPre ? node.data : node.data.replace(/\s+/g, ' ');
        if (inPre || text.trim()) emit(escapeText(text));
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      const tag = node.localName;
      let open = `<${tag}`;
      for (const a of node.attributes) open += ` ${a.name}="${escapeAttr(attrValue(node, a.name, a.value))}"`;
      if (!emit(`${open}>`) || VOID_TAGS.has(tag)) return;
      if (tag === 'script' || tag === 'style') emit(`/* ${node.textContent.length} chars omitted */`);
      else if (tag === 'svg') emit('…');
      else if (tag === 'textarea' && isSensitiveField(node)) emit(REDACTED);
      else {
        const pre = inPre || tag === 'pre' || tag === 'textarea';
        const children = tag === 'template' ? node.content.childNodes : node.childNodes;
        for (const child of children) {
          walk(child, pre);
          if (truncated) return;
        }
      }
      emit(`</${tag}>`);
    };
    walk(root, false);
    return { html: out, truncated };
  }

  // -------------------------------------------------------------------------- selectors and paths

  function matchesOnly(scope, selector, el) {
    try {
      return scope.querySelector(selector) === el && scope.querySelectorAll(selector).length === 1;
    } catch {
      return false;
    }
  }

  function nthOfType(node) {
    const parent = node.parentNode;
    if (!parent) return '';
    let count = 0;
    let index = 0;
    for (const sibling of parent.children) {
      if (sibling.localName === node.localName) {
        count += 1;
        if (sibling === node) index = count;
      }
    }
    return count > 1 ? `:nth-of-type(${index})` : '';
  }

  function stableAttr(node) {
    for (const name of STABLE_ATTRS) {
      const value = node.getAttribute(name);
      if (value && value.length <= 60) return `[${name}=${cssString(value)}]`;
    }
    return '';
  }

  function niceClasses(node) {
    const out = [];
    for (const c of node.classList) {
      if (c.length > 40 || !/^[A-Za-z_][\w-]*$/.test(c) || UNSTABLE_CLASS_RE.test(c)) continue;
      out.push(c);
      if (out.length === 2) break;
    }
    return out;
  }

  // Shortest-effort unique CSS selector, relative to the element's document or shadow root.
  // Prefers ids, test ids / names / labels and readable classes; falls back to :nth-of-type steps.
  function uniqueSelector(el) {
    const scope = el.getRootNode();
    const parts = [];
    for (let node = el; node instanceof Element; node = node.parentElement) {
      const id = idOf(node);
      if (id) {
        const idSel = `#${CSS.escape(id)}`;
        if (matchesOnly(scope, idSel, node)) {
          parts.unshift(idSel);
          return parts.join(' > ');
        }
      }
      const tag = CSS.escape(node.localName);
      const positional = tag + nthOfType(node);
      const candidates = [];
      const attr = stableAttr(node);
      if (attr) candidates.push(tag + attr);
      const classes = niceClasses(node);
      if (classes.length) candidates.push(tag + classes.map((c) => `.${CSS.escape(c)}`).join(''));
      candidates.push(positional);
      for (const candidate of candidates) {
        const selector = [candidate, ...parts].join(' > ');
        if (matchesOnly(scope, selector, el)) return selector;
      }
      parts.unshift(positional);
    }
    return parts.join(' > ');
  }

  function xpathOf(el) {
    const steps = [];
    for (let node = el; node instanceof Element; node = node.parentElement) {
      if (node.namespaceURI !== HTML_NS) return null; // SVG/MathML steps need namespace-aware XPath
      const parent = node.parentNode;
      const same = parent ? [...parent.children].filter((c) => c.localName === node.localName) : [node];
      steps.unshift(same.length > 1 ? `${node.localName}[${same.indexOf(node) + 1}]` : node.localName);
    }
    return `/${steps.join('/')}`;
  }

  function shadowHosts(el) {
    const hosts = [];
    for (let root = el.getRootNode(); root instanceof ShadowRoot; root = root.host.getRootNode()) {
      hosts.unshift(uniqueSelector(root.host));
    }
    return hosts;
  }

  function ancestorLabels(el) {
    const chain = [];
    let node = el.parentElement;
    for (; node && chain.length < 8; node = node.parentElement) chain.unshift(label(node));
    if (node) chain.unshift('…');
    return chain;
  }

  // -------------------------------------------------------------------------- element descriptions

  function roleOf(el) {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit.trim().split(/\s+/)[0];
    const tag = el.localName;
    if (tag === 'a') return el.hasAttribute('href') ? 'link' : null;
    if (tag === 'input') return el.type === 'hidden' ? null : INPUT_ROLES[el.type] || 'textbox';
    return TAG_ROLES[tag] || null;
  }

  function accessibleName(el) {
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const doc = el.ownerDocument;
      const text = squash(labelledBy.split(/\s+/).map((id) => doc.getElementById(id)?.textContent || '').join(' '));
      if (text) return text;
    }
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return squash(aria);
    if (el.labels && el.labels.length) {
      const text = squash([...el.labels].map((l) => l.textContent).join(' '));
      if (text) return text;
    }
    for (const attr of ['alt', 'title', 'placeholder']) {
      const value = el.getAttribute(attr);
      if (value && value.trim()) return squash(value);
    }
    return '';
  }

  function isVisible(el, rect) {
    if (rect.width === 0 && rect.height === 0) return false;
    if (typeof el.checkVisibility === 'function') {
      return el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    }
    const cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && Number(cs.opacity) !== 0;
  }

  function describe(el, { index = null, detailed = false, styles = null, maxHtml = 3000 } = {}) {
    const rect = el.getBoundingClientRect();
    const out = {
      tag: el.localName,
      selector: uniqueSelector(el),
      text: clip(textOf(el), detailed ? DETAIL_TEXT_CHARS : SUMMARY_TEXT_CHARS),
      rect: { x: Math.round(rect.left), y: Math.round(rect.top), width: Math.round(rect.width), height: Math.round(rect.height) },
      visible: isVisible(el, rect),
      in_viewport: rect.bottom > 0 && rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth,
    };
    if (index !== null) out.index = index;
    const role = roleOf(el);
    if (role) out.role = role;
    const name = accessibleName(el);
    if (name) out.name = clip(name, 160);
    const value = formValue(el);
    if (value !== undefined) out.value = value;

    if (!detailed) {
      const attrs = {};
      for (const attr of KEY_ATTRS) {
        const v = el.getAttribute(attr);
        if (v) attrs[attr] = attrValue(el, attr, v);
      }
      if (Object.keys(attrs).length) out.attrs = attrs;
      return out;
    }

    out.attributes = Object.fromEntries([...el.attributes].map((a) => [a.name, attrValue(el, a.name, a.value)]));
    const computed = getComputedStyle(el);
    out.styles = {};
    for (const prop of Array.isArray(styles) && styles.length ? styles : DEFAULT_STYLES) {
      const v = computed.getPropertyValue(String(prop));
      if (v) out.styles[prop] = v;
    }
    const xpath = el.getRootNode() instanceof ShadowRoot ? null : xpathOf(el);
    if (xpath) out.xpath = xpath;
    out.ancestors = ancestorLabels(el);
    const children = [...el.children];
    out.children = { count: children.length, first: children.slice(0, 12).map(label) };
    if (el.getRootNode() instanceof ShadowRoot) {
      out.in_shadow_dom = true;
      out.shadow_hosts = shadowHosts(el);
    }
    const notes = [];
    if (el.shadowRoot) notes.push('has an open shadow root; its contents are not part of outer_html');
    if (el.localName === 'iframe' || el.localName === 'frame') notes.push('frame contents are not inspected');
    if (notes.length) out.note = notes.join('; ');
    const { html, truncated } = sanitizedHTML(el, clamp(maxHtml, 200, 20000));
    out.outer_html = html;
    out.outer_html_truncated = truncated;
    return out;
  }

  function selectAll(selector) {
    if (typeof selector !== 'string' || !selector.trim()) throw new Error('A CSS selector is required.');
    try {
      return [...document.querySelectorAll(selector)];
    } catch {
      throw new Error(`Invalid CSS selector: ${selector}`);
    }
  }

  function pageInfo() {
    return { url: location.href, title: document.title };
  }

  // -------------------------------------------------------------------------- picker overlay

  const PICKER_CSS = `
    .box { position: fixed; display: none; box-sizing: border-box; pointer-events: none;
      border: 2px solid #06b6d4; background: rgba(6, 182, 212, 0.14); border-radius: 3px; }
    .tip { position: fixed; display: none; pointer-events: none; max-width: 70vw; overflow: hidden;
      text-overflow: ellipsis; white-space: nowrap; padding: 3px 7px; border-radius: 4px;
      font: 12px/1.5 ui-monospace, Consolas, monospace; color: #e2e8f0; background: #0f172a; }
    .banner { position: fixed; left: 50%; top: 10px; transform: translateX(-50%); pointer-events: none;
      padding: 7px 14px; border-radius: 8px; font: 13px/1.4 system-ui, sans-serif; color: #f8fafc;
      background: #0f172a; box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35); white-space: nowrap; }
    .banner.bottom { top: auto; bottom: 10px; }
    .banner b { color: #22d3ee; font-weight: 600; }
    .toast { position: fixed; right: 14px; bottom: 14px; padding: 8px 14px; border-radius: 8px;
      font: 13px/1.4 system-ui, sans-serif; color: #f8fafc; background: #0f172a;
      box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35); }
  `;
  const HOST_CSS = 'all: initial; position: fixed; top: 0; left: 0; width: 0; height: 0; z-index: 2147483647; pointer-events: none;';

  const picker = { active: false, origin: 'user', ui: null, current: null, trail: [], cursorSheet: null, focusedAt: 0 };

  function makeHost() {
    const host = document.createElement('win-gemini-picker');
    host.style.cssText = HOST_CSS;
    const shadow = host.attachShadow({ mode: 'closed' });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(PICKER_CSS); // constructable sheets are not blocked by page CSP
    shadow.adoptedStyleSheets = [sheet];
    document.documentElement.append(host);
    return { host, shadow };
  }

  function buildPickerUi() {
    const { host, shadow } = makeHost();
    const box = document.createElement('div');
    box.className = 'box';
    const tip = document.createElement('div');
    tip.className = 'tip';
    const banner = document.createElement('div');
    banner.className = 'banner';
    shadow.append(box, tip, banner);
    return { host, box, tip, banner };
  }

  function setBanner(origin) {
    const { banner } = picker.ui;
    banner.replaceChildren();
    const lead = document.createElement('b');
    lead.textContent = origin === 'request' ? 'gemini-cli is waiting for you to pick an element' : 'Pick an element for gemini-cli';
    banner.append(lead, ' · click to choose · ↑ ↓ parent / child · Enter confirms · Esc cancels');
  }

  function toast(message) {
    const { host, shadow } = makeHost();
    const node = document.createElement('div');
    node.className = 'toast';
    node.textContent = message;
    shadow.append(node);
    setTimeout(() => host.remove(), 1800);
  }

  function draw() {
    if (!picker.ui) return;
    const { box, tip } = picker.ui;
    const el = picker.current;
    if (!el || !el.isConnected) {
      box.style.display = 'none';
      tip.style.display = 'none';
      return;
    }
    const r = el.getBoundingClientRect();
    Object.assign(box.style, { display: 'block', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
    tip.textContent = `${label(el)}  ${Math.round(r.width)}×${Math.round(r.height)}`;
    tip.style.display = 'block';
    const tipHeight = tip.offsetHeight || 22;
    const top = r.top >= tipHeight + 4 ? r.top - tipHeight - 4 : Math.min(r.bottom + 4, innerHeight - tipHeight);
    tip.style.top = `${Math.max(0, top)}px`;
    tip.style.left = `${Math.max(0, Math.min(r.left, innerWidth - tip.offsetWidth - 4))}px`;
  }

  function eventTarget(event) {
    for (const node of event.composedPath()) {
      if (node === picker.ui?.host) return null;
      if (node instanceof Element) return node;
    }
    return null;
  }

  function swallow(event) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function onPointerMove(event) {
    if (!event.isTrusted) return;
    picker.ui.banner.classList.toggle('bottom', event.clientY < 70);
    const el = eventTarget(event);
    if (el && el !== picker.current) {
      picker.current = el;
      picker.trail = [];
      draw();
    }
  }

  function onClick(event) {
    swallow(event);
    if (!event.isTrusted) return; // pages cannot pick on the user's behalf
    // A click that merely focused the Chrome window (user came back from the terminal) is not a pick.
    if (performance.now() - picker.focusedAt < 350) return;
    const el = picker.current || eventTarget(event);
    if (el) choose(el);
  }

  function onKeyDown(event) {
    if (!event.isTrusted) return;
    if (event.key === 'Escape') {
      swallow(event);
      stopPicker();
      notify({ type: MSG_PICK_CANCELLED });
    } else if (event.key === 'ArrowUp' && picker.current?.parentElement) {
      swallow(event);
      picker.trail.push(picker.current);
      picker.current = picker.current.parentElement;
      draw();
    } else if (event.key === 'ArrowDown' && picker.trail.length) {
      swallow(event);
      picker.current = picker.trail.pop();
      draw();
    } else if (event.key === 'Enter' && picker.current) {
      swallow(event);
      choose(picker.current);
    }
  }

  function onWindowFocus(event) {
    if (event.target === window) picker.focusedAt = performance.now();
  }

  const BLOCKED = ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'dblclick', 'auxclick', 'contextmenu'];

  function startPicker({ origin = 'user' } = {}) {
    picker.origin = origin;
    if (picker.active) {
      setBanner(origin);
      return { started: true, already_active: true, ...pageInfo() };
    }
    picker.active = true;
    picker.current = null;
    picker.trail = [];
    picker.ui = buildPickerUi();
    setBanner(origin);
    window.addEventListener('pointermove', onPointerMove, true);
    window.addEventListener('click', onClick, true);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('focus', onWindowFocus, true);
    for (const type of BLOCKED) window.addEventListener(type, swallow, true);
    window.addEventListener('scroll', draw, { capture: true, passive: true });
    window.addEventListener('resize', draw, { passive: true });
    try {
      picker.cursorSheet = new CSSStyleSheet();
      picker.cursorSheet.replaceSync('*, *::before, *::after { cursor: crosshair !important; }');
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, picker.cursorSheet];
    } catch {
      picker.cursorSheet = null; // cosmetic only
    }
    return { started: true, ...pageInfo() };
  }

  function stopPicker() {
    if (!picker.active) return { stopped: false };
    picker.active = false;
    window.removeEventListener('pointermove', onPointerMove, true);
    window.removeEventListener('click', onClick, true);
    window.removeEventListener('keydown', onKeyDown, true);
    window.removeEventListener('focus', onWindowFocus, true);
    for (const type of BLOCKED) window.removeEventListener(type, swallow, true);
    window.removeEventListener('scroll', draw, true);
    window.removeEventListener('resize', draw);
    if (picker.cursorSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter((s) => s !== picker.cursorSheet);
      picker.cursorSheet = null;
    }
    picker.ui?.host.remove();
    picker.ui = null;
    picker.current = null;
    picker.trail = [];
    return { stopped: true };
  }

  function choose(el) {
    stopPicker(); // first, so the crosshair cursor sheet does not leak into computed styles
    let element;
    try {
      element = describe(el, { detailed: true });
    } catch (err) {
      element = { tag: el.localName, selector: '', note: `could not describe element: ${(err && err.message) || err}` };
    }
    toast(`Picked ${label(el)}`);
    notify({ type: MSG_PICKED, element });
  }

  function notify(message) {
    try {
      chrome.runtime.sendMessage(message).catch(() => {});
    } catch {
      // The extension was reloaded; this page's copy of the inspector is orphaned.
    }
  }

  // -------------------------------------------------------------------------- commands

  const COMMANDS = {
    query({ selector, limit = 20, visible_only = false }) {
      const all = selectAll(selector);
      let matches = all.map((el, index) => ({ el, index }));
      if (visible_only) matches = matches.filter(({ el }) => isVisible(el, el.getBoundingClientRect()));
      const max = clamp(Number(limit), 1, MAX_QUERY_RESULTS);
      return {
        ...pageInfo(),
        selector,
        total: all.length,
        matched: matches.length,
        elements: matches.slice(0, max).map(({ el, index }) => describe(el, { index })),
      };
    },

    inspect({ selector, index = 0, styles = null, max_html_chars = 3000 }) {
      const all = selectAll(selector);
      if (!all.length) throw new Error(`No element matches ${selector}`);
      const i = Number(index) || 0;
      if (i < 0 || i >= all.length) throw new Error(`index ${i} is out of range: ${all.length} element(s) match ${selector}`);
      return {
        ...pageInfo(),
        selector,
        total: all.length,
        element: describe(all[i], { index: i, detailed: true, styles, maxHtml: Number(max_html_chars) }),
      };
    },

    startPicker,
    stopPicker,
  };

  globalThis.__winGeminiInspector = {
    version: VERSION,
    run(command, params) {
      try {
        const fn = COMMANDS[command];
        if (!fn) throw new Error(`Unknown inspector command '${command}'.`);
        return { ok: true, result: fn(params || {}) };
      } catch (err) {
        return { ok: false, error: (err && err.message) || String(err) };
      }
    },
  };
})();
