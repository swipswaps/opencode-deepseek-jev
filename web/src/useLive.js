import { useCallback, useEffect, useRef, useState } from "react";
import { fetchJSON, fetchJSONWithMeta } from "./lib.js";

const isHidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

const initial = {
  cost: null,
  activity: null,
  todos: [],
  shed: false,
  connected: false,
  polling: false,
  lineageRev: null,
  last: null,
  error: null,
};

export function useLive() {
  const [state, setState] = useState(initial);

  useEffect(() => {
    let closed = false;
    let es = null;
    let poll = null;
    let watchdog = null;
    let lastEventAt = Date.now();
    const POLL_MS = 15000;
    const STALE_MS = 65000;

    const stopPoll = () => {
      if (!poll) return;
      clearInterval(poll);
      poll = null;
    };

    const apply = (payload) => {
      if (closed || !payload) return;
      lastEventAt = Date.now();
      if (!payload.shed) stopPoll();
      setState((s) => {
        const nextActivity = Array.isArray(payload.activity) ? payload.activity : null;
        const keepActivity = nextActivity && (nextActivity.length || !payload.shed)
          ? nextActivity
          : s.activity;
        return {
          ...s,
          cost: payload.cost ?? s.cost,
          activity: keepActivity,
          todos: Array.isArray(payload.todos) ? payload.todos : s.todos,
          shed: Boolean(payload.shed),
          lineageRev: payload.lineageRev ?? s.lineageRev,
          connected: true,
          polling: false,
          last: Date.now(),
          error: null,
        };
      });
    };

    const fallback = async () => {
      if (closed || isHidden()) return;
      try {
        const [cost, activity, todos] = await Promise.all([
          fetchJSON("/api/cost").catch(() => null),
          fetchJSON("/api/activity").catch(() => null),
          fetchJSON("/api/todos").catch(() => null),
        ]);
        if (closed) return;
        setState((s) => ({
          ...s,
          cost: cost || s.cost,
          activity: Array.isArray(activity) ? activity : s.activity,
          todos: Array.isArray(todos) ? todos : s.todos,
          polling: true,
          last: Date.now(),
        }));
      } catch {
      }
    };
    const startPoll = () => {
      if (poll || closed) return;
      poll = setInterval(fallback, POLL_MS);
      fallback();
    };

    if (typeof EventSource !== "undefined") {
      try {
        es = new EventSource("/api/stream");
        const onflow = (ev) => {
          try {
            const payload = JSON.parse(ev.data);
            apply(payload);
            if (payload && payload.shed) startPoll();
          } catch {
          }
        };
        es.addEventListener("snapshot", onflow);
        es.addEventListener("delta", onflow);
        es.onopen = () => {
          stopPoll();
          setState((s) => ({ ...s, connected: true, error: null }));
        };
        es.onerror = () => {
          setState((s) => ({ ...s, connected: false, error: "stream disconnected" }));
          startPoll();
        };
      } catch {
        es = null;
      }
    }

    if (!es) startPoll();
    const onVisibility = () => {
      if (closed) return;
      if (!isHidden() && poll) fallback();
    };
    document.addEventListener("visibilitychange", onVisibility);
    watchdog = setInterval(() => {
      if (!closed && Date.now() - lastEventAt > STALE_MS) startPoll();
    }, 10000);

    return () => {
      closed = true;
      document.removeEventListener("visibilitychange", onVisibility);
      if (es) es.close();
      stopPoll();
      if (watchdog) clearInterval(watchdog);
    };
  }, []);

  return state;
}

export function useRemote(path, interval = 60000, rev = null) {
  const [state, setState] = useState({ data: null, error: null, updated: 0 });
  const loadRef = useRef(null);
  const lastLoadAt = useRef(0);
  const firstRev = useRef(true);

  useEffect(() => {
    let closed = false;
    let timer = null;
    let controller = null;
    let inFlight = false;
    let etag = "";
    const clear = () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    };
    const load = async () => {
      if (closed || isHidden()) return;
      clear();
      if (controller) controller.abort();
      const ac = new AbortController();
      controller = ac;
      inFlight = true;
      lastLoadAt.current = Date.now();
      try {
        const meta = await fetchJSONWithMeta(path, 18000, {
          signal: ac.signal,
          ifNoneMatch: etag || undefined,
        });
        if (closed || ac.signal.aborted) return;
        inFlight = false;
        if (meta.notModified) {
          if (meta.etag) etag = meta.etag;
          setState((s) => ({ ...s, error: null, updated: Date.now() }));
          schedule(interval);
          return;
        }
        etag = meta.etag || "";
        setState({ data: meta.data, error: null, updated: Date.now() });
        schedule(interval);
      } catch (e) {
        if (closed || ac.signal.aborted || (e && e.name === "AbortError")) return;
        inFlight = false;
        setState((s) => ({ ...s, error: e.message || "request failed" }));
        schedule(Math.min(interval, 5000));
      } finally {
        if (controller === ac) inFlight = false;
      }
    };
    const schedule = (ms) => {
      clear();
      if (closed || isHidden()) return;
      timer = setTimeout(load, ms);
    };
    const onVisibility = () => {
      if (closed) return;
      if (isHidden()) {
        clear();
        if (controller) controller.abort();
        return;
      }
      if (!timer && !inFlight) load();
    };
    loadRef.current = load;
    document.addEventListener("visibilitychange", onVisibility);
    if (!isHidden()) load();
    return () => {
      closed = true;
      loadRef.current = null;
      document.removeEventListener("visibilitychange", onVisibility);
      clear();
      if (controller) controller.abort();
    };
  }, [path, interval]);

  useEffect(() => {
    if (firstRev.current) {
      firstRev.current = false;
      return;
    }
    if (rev == null) return;
    if (Date.now() - lastLoadAt.current < 2000) return;
    if (loadRef.current) loadRef.current();
  }, [rev]);

  const reload = useCallback(() => {
    if (loadRef.current) loadRef.current();
  }, []);

  return { ...state, reload };
}
