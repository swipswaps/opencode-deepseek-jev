import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import { initRum } from "./rum.js";

createRoot(document.getElementById("root")).render(<App />);
initRum();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {
    /* installability still works when the registration is blocked */
  });
}
