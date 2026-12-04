// Runs in gemini.google.com's own JavaScript world at document_start (see manifest.json).
//
// Chrome pauses requestAnimationFrame in hidden tabs: a background tab, a minimized window, or one fully
// covered by the terminal. Gemini only finishes updating its page on animation frames (the reply's action
// row, the stop button turning back into send), so without this an autopilot turn stalls until the user
// looks at Chrome. Each frame request therefore also gets a timer; whichever comes first runs the callback.
// In a visible tab the frame wins and the timer is cancelled, so nothing changes there.
(() => {
  if (window.__winGeminiFrames) return;
  window.__winGeminiFrames = true;
  // The isolated-world content script (src/neon.js) cannot see this window's properties, but shares the DOM.
  document.documentElement.dataset.winGeminiFrames = '1';

  const FALLBACK_MS = 200;
  const nativeRequest = window.requestAnimationFrame.bind(window);
  const nativeCancel = window.cancelAnimationFrame.bind(window);
  const pending = new Map(); // our id -> { frame, timer }
  let nextId = 1;

  window.requestAnimationFrame = function requestAnimationFrame(callback) {
    const id = nextId++;
    const run = (time) => {
      const entry = pending.get(id);
      if (!entry) return;
      pending.delete(id);
      nativeCancel(entry.frame);
      clearTimeout(entry.timer);
      callback(time);
    };
    pending.set(id, {
      frame: nativeRequest(run),
      timer: setTimeout(() => run(performance.now()), FALLBACK_MS),
    });
    return id;
  };

  window.cancelAnimationFrame = function cancelAnimationFrame(id) {
    const entry = pending.get(id);
    if (!entry) return;
    pending.delete(id);
    nativeCancel(entry.frame);
    clearTimeout(entry.timer);
  };
})();
