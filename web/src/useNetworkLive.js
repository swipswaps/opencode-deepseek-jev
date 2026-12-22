import { useSyncExternalStore } from "react";
import { fetchJSON } from "./lib.js";

const pageHidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

export const liveKey = (iface) => String(iface).replace(/[^A-Za-z0-9_]/g, "_");

const emptyState = { live: null, error: null, history: [], attempted: false };
let state = emptyState;
const listeners = new Set();
let alive = false;
let timer = null;
let busy = false;

function emit(next) {
  state = next;
  for (const fn of listeners) fn();
}

function clearTimer() {
  if (timer) {
    clearTimeout(timer);
    timer = null;
  }
}

function schedule(ms) {
  clearTimer();
  if (!alive || pageHidden()) return;
  timer = setTimeout(tick, ms);
}

function makeRow(d) {
  const row = { ts_ms: d.ts_ms || Date.now(), ts: d.ts || "" };
  for (const [iface, info] of Object.entries(d.ifaces || {})) {
    const k = liveKey(iface);
    if (typeof info.signal_dbm === "number" && Number.isFinite(info.signal_dbm)) row["sig_" + k] = info.signal_dbm;
    if (typeof info.rtt_ms === "number" && Number.isFinite(info.rtt_ms)) row["rtt_" + k] = info.rtt_ms;
    if (info.rx_bps != null || info.tx_bps != null) {
      const mbps = ((Number(info.rx_bps || 0) + Number(info.tx_bps || 0)) * 8) / 1e6;
      if (Number.isFinite(mbps)) row["rate_" + k] = Math.round(mbps * 1000) / 1000;
    }
  }
  return row;
}

async function tick() {
  if (!alive || pageHidden() || busy) return;
  clearTimer();
  busy = true;
  let nextMs = 1000;
  try {
    const d = await fetchJSON("/api/network/live", 2500);
    if (!alive) return;
    let history = state.history;
    if (d && d.available) {
      const row = makeRow(d);
      if (history.length && history[history.length - 1].ts_ms === row.ts_ms) {
        history = [...history.slice(0, -1), row];
      } else {
        history = [...history, row].slice(-120);
      }
      nextMs = Math.max(500, Math.min(5000, Number(d.interval_ms) || 1000));
      emit({ live: d, error: null, history, attempted: true });
    } else {
      emit({ live: d, error: (d && d.error) || "live sampler unavailable", history, attempted: true });
    }
  } catch (e) {
    if (alive) {
      emit({ ...state, error: e.message || "live endpoint unavailable", attempted: true });
      nextMs = 2000;
    }
  } finally {
    busy = false;
    if (alive) schedule(nextMs);
  }
}

function onVisibility() {
  if (pageHidden()) clearTimer();
  else if (!busy && !timer) tick();
}

function start() {
  if (alive) return;
  alive = true;
  document.addEventListener("visibilitychange", onVisibility);
  if (!pageHidden()) tick();
}

function stop() {
  alive = false;
  clearTimer();
  document.removeEventListener("visibilitychange", onVisibility);
  state = emptyState;
  busy = false;
}

function subscribe(cb) {
  start();
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
    if (!listeners.size) stop();
  };
}

function getSnapshot() {
  return state;
}

export function useNetworkLive() {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

export function refreshNetworkLive() {
  if (!alive) return;
  clearTimer();
  if (!busy) tick();
}
