import { useEffect, useState } from "react";

let d3Promise = null;

export function loadD3() {
  if (typeof window === "undefined") return Promise.reject(new Error("no window"));
  if (window.d3) return Promise.resolve(window.d3);
  if (!d3Promise) {
    d3Promise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/vendor/d3.min.js";
      script.async = true;
      script.onload = () => {
        if (window.d3) resolve(window.d3);
        else {
          d3Promise = null;
          reject(new Error("d3 missing after load"));
        }
      };
      script.onerror = () => {
        d3Promise = null;
        reject(new Error("d3 failed to load"));
      };
      document.head.appendChild(script);
    });
  }
  return d3Promise;
}

export function useD3() {
  const [state, setState] = useState(() => ({
    d3: typeof window !== "undefined" ? window.d3 || null : null,
    error: null,
  }));
  useEffect(() => {
    if (state.d3 || typeof window === "undefined") return;
    let alive = true;
    loadD3()
      .then((lib) => { if (alive) setState({ d3: lib, error: null }); })
      .catch((e) => { if (alive) setState({ d3: null, error: e.message || "d3 failed" }); });
    return () => { alive = false; };
  }, [state.d3]);
  return state;
}
