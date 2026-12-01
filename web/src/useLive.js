import { useEffect, useState } from "react";
import { fetchJSON } from "./lib.js";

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
    // If the SSE opens but then stalls (e.g. an oversized snapshot aborts
    // mid-stream), onerror may not fire promptly. Treat a long gap between
    // events as a drop and fall back to polling so the Activity pane can never
    // stay stuck at "loading". DASH_SSE_MS is 30 s in the deployed restart
    // script, so the threshold must be comfortably above that cadence.
    const STALE_MS = 65000;

    const stopPoll = () => {
      if (!poll) return;
      clearInterval(poll);
      poll = null;
    };

    const apply = (payload) => {
      if (closed || !payload) return;
      lastEventAt = Date.now();
      stopPoll();
      setState((s) => {
        // Under CPU pressure the server sheds activity and sends []. Keep the
        // last good list (from the poll fallback) so the pane shows data plus a
        // "paused" chip instead of going empty.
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
      if (poll) return;
      poll = setInterval(fallback, POLL_MS);
      fallback();
    };

    if (typeof EventSource !== "undefined") {
      try {
        es = new EventSource("/api/stream");
        const onflow = (ev) => {
          try {
            apply(JSON.parse(ev.data));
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

    fallback();
    if (!es) startPoll();
    watchdog = setInterval(() => {
      if (!closed && Date.now() - lastEventAt > STALE_MS) startPoll();
    }, 10000);

    return () => {
      closed = true;
      if (es) es.close();
      stopPoll();
      if (watchdog) clearInterval(watchdog);
    };
  }, []);

  return state;
}

export function useRemote(path, interval = 60000, rev = null) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let closed = false;
    let timer = null;
    let load;
    const schedule = (ms) => {
      if (!closed) timer = setTimeout(load, ms);
    };
    load = async () => {
      try {
        const next = await fetchJSON(path);
        if (closed) return;
        setData(next);
        setError(null);
        schedule(interval);
      } catch (e) {
        if (closed) return;
        setError(e.message || "request failed");
        schedule(Math.min(interval, 5000));
      }
    };
    load();
    return () => {
      closed = true;
      if (timer) clearTimeout(timer);
    };
  }, [path, interval, rev]);

  return { data, error };
}
