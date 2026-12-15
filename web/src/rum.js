const state = {
  lcp_ms: null,
  fcp_ms: null,
  cls: 0,
  inp_ms: null,
  ttfb_ms: null,
  loa_f_max_ms: null,
  loa_f_count: 0,
};

let started = false;
let dirty = false;

const finite = (v) => Number.isFinite(Number(v)) && Number(v) >= 0;

function setNumber(key, value) {
  if (!finite(value)) return;
  state[key] = Math.round(Number(value) * 1000) / 1000;
  dirty = true;
}

function send() {
  if (!started || !dirty || typeof fetch !== "function") return;
  const payload = {
    ...state,
    route: (typeof location !== "undefined" && location.hash) || "#overview",
    ts: new Date().toISOString(),
  };
  dirty = false;
  fetch("/api/rum", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
    keepalive: true,
    credentials: "same-origin",
  }).catch(() => { dirty = true; });
}

export function initRum() {
  if (started || typeof window === "undefined") return;
  started = true;
  window.__rum = state;

  const nav = performance.getEntriesByType("navigation")[0];
  if (nav) setNumber("ttfb_ms", nav.responseStart);
  for (const paint of performance.getEntriesByType("paint")) {
    if (paint.name === "first-contentful-paint") setNumber("fcp_ms", paint.startTime);
  }

  const observe = (type, handle) => {
    try {
      const observer = new PerformanceObserver((list) => handle(list.getEntries()));
      observer.observe({ type, buffered: true });
      return observer;
    } catch {
      return null;
    }
  };

  observe("paint", (entries) => {
    for (const entry of entries) {
      if (entry.name === "first-contentful-paint") setNumber("fcp_ms", entry.startTime);
    }
  });
  observe("largest-contentful-paint", (entries) => {
    for (const entry of entries) setNumber("lcp_ms", entry.startTime);
  });
  observe("layout-shift", (entries) => {
    for (const entry of entries) {
      if (entry.hadRecentInput) continue;
      state.cls = Math.min(100, Math.round(((state.cls || 0) + entry.value) * 10000) / 10000);
      dirty = true;
    }
  });
  observe("event", (entries) => {
    for (const entry of entries) {
      if (!entry.interactionId || !finite(entry.duration)) continue;
      state.inp_ms = Math.max(state.inp_ms || 0, Math.round(entry.duration * 1000) / 1000);
      dirty = true;
    }
  });
  observe("long-animation-frame", (entries) => {
    for (const entry of entries) {
      state.loa_f_count = (state.loa_f_count || 0) + 1;
      state.loa_f_max_ms = Math.max(state.loa_f_max_ms || 0, Math.round(entry.duration * 1000) / 1000);
      dirty = true;
    }
  });

  setTimeout(send, 4000);
  setInterval(send, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") send();
  });
  window.addEventListener("pagehide", send);
}
