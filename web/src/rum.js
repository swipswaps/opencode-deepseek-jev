import { onCLS, onFCP, onINP, onLCP, onTTFB } from "web-vitals/attribution";

const round = (value, digits = 3) => {
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  const factor = 10 ** digits;
  return Math.round(n * factor) / factor;
};

const state = {
  schema: 2,
  lcp_ms: null,
  fcp_ms: null,
  cls: null,
  inp_ms: null,
  ttfb_ms: null,
  lcp_rating: null,
  cls_rating: null,
  inp_rating: null,
  inp_target: null,
  inp_interaction_type: null,
  inp_input_delay_ms: null,
  inp_processing_ms: null,
  inp_presentation_ms: null,
  inp_load_state: null,
  inp_longest_script_ms: null,
  inp_longest_script_subpart: null,
  nav_type: null,
  loa_f_max_ms: null,
  loa_f_count: 0,
};

let started = false;
let dirty = false;
let currentRoute = "#overview";

function getRoute() {
  return (typeof location !== "undefined" && location.hash) || "#overview";
}

function send() {
  if (!started || !dirty || typeof fetch !== "function") return;
  const payload = {
    ...state,
    route: currentRoute,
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
  currentRoute = getRoute();
  window.__rum = state;

  onLCP((metric) => {
    state.lcp_ms = round(metric.value, 1);
    state.lcp_rating = metric.rating || null;
    state.nav_type = metric.navigationType || state.nav_type;
    dirty = true;
  }, { reportAllChanges: true });
  onFCP((metric) => {
    state.fcp_ms = round(metric.value, 1);
    dirty = true;
  });
  onCLS((metric) => {
    state.cls = round(metric.value, 4);
    state.cls_rating = metric.rating || null;
    dirty = true;
  }, { reportAllChanges: true });
  onTTFB((metric) => {
    state.ttfb_ms = round(metric.value, 1);
    dirty = true;
  });
  onINP((metric) => {
    const attr = metric.attribution || {};
    state.inp_ms = round(metric.value, 1);
    state.inp_rating = metric.rating || null;
    state.inp_target = attr.interactionTarget ? String(attr.interactionTarget).slice(0, 180) : null;
    state.inp_interaction_type = attr.interactionType || null;
    state.inp_input_delay_ms = round(attr.inputDelay, 1);
    state.inp_processing_ms = round(attr.processingDuration, 1);
    state.inp_presentation_ms = round(attr.presentationDelay, 1);
    state.inp_load_state = attr.loadState || null;
    state.inp_longest_script_ms = attr.longestScript
      ? round(attr.longestScript.intersectingDuration, 1) : null;
    state.inp_longest_script_subpart = attr.longestScript?.subpart || null;
    dirty = true;
  }, { reportAllChanges: true });

  try {
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        state.loa_f_count = (state.loa_f_count || 0) + 1;
        state.loa_f_max_ms = Math.max(
          state.loa_f_max_ms || 0,
          Math.round((entry.duration || 0) * 10) / 10,
        );
        dirty = true;
      }
    });
    observer.observe({ type: "long-animation-frame", buffered: true });
  } catch {
  }

  setTimeout(send, 4000);
  setInterval(send, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") send();
  });
  window.addEventListener("pagehide", send);
  window.addEventListener("hashchange", () => {
    send();
    currentRoute = getRoute();
  });
}
