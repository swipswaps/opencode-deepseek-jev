import { loadD3 } from "./d3Loader.js";

let plotPromise = null;

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error(`failed to load ${src}`));
    document.head.appendChild(script);
  });
}

export function loadPlot() {
  if (typeof window === "undefined") return Promise.reject(new Error("no window"));
  if (window.Plot) return Promise.resolve(window.Plot);
  if (!plotPromise) {
    plotPromise = loadD3()
      .then(() => loadScript("/vendor/plot.umd.min.js"))
      .then(() => {
        if (!window.Plot) throw new Error("Plot missing after load");
        return window.Plot;
      })
      .catch((err) => {
        plotPromise = null;
        throw err;
      });
  }
  return plotPromise;
}
