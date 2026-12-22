// test-network-hero.mjs - pure-logic tests for the /app Network hero diagnosis.
// The hero itself needs a browser; these helpers decide the chips and verdict,
// so they are tested here without one. Run: node scripts/test-network-hero.mjs

import { heroVerdict, linkSymptoms, messageRows, summarizeLinks } from "../web/src/networkDiagnosis.js";

let fails = 0;
function check(name, cond) {
  console.log((cond ? "PASS " : "FAIL ") + name);
  if (!cond) fails++;
}

const healthy = {
  iface: "wlp5s0", carrier: 1, operstate: "up", nm_state: "100 (connected)",
  addr: "192.168.4.21/22", gateway: "192.168.4.1", signal_dbm: -48,
  retry_ratio: 0.0, error_total: 0, tx_failed: 0, power_save: "off",
};
check("healthy link has no symptoms", linkSymptoms(healthy).map(([l]) => l).join() === "ok");

const weak = { ...healthy, signal_dbm: -80, retry_ratio: 0.42, error_total: 7, tx_failed: 2, tx_dropped: 500, beacon_loss: 90, power_save: "on" };
const weakLevels = linkSymptoms(weak).map(([l]) => l);
check("weak link flags bottlenecks", weakLevels.includes("bottleneck"));
check("weak link flags warnings", weakLevels.includes("warning"));
check("weak link flags policy info", weakLevels.includes("info"));

const down = { iface: "wlp0s16f0u2", carrier: 0, operstate: "down", nm_state: "30 (disconnected)", usb_authorized: 0 };
const downSymptoms = linkSymptoms(down);
check("unauthorized USB radio is a blocker", downSymptoms.some(([l]) => l === "blocker"));
check("USB authorization symptom is named", downSymptoms.some(([, text]) => /USB/.test(text)));
check("standby radio down is informational",
  linkSymptoms({ ...down, usb_authorized: 1 })[0][0] === "info");
check("primary radio down is a blocker",
  linkSymptoms({ ...down, usb_authorized: 1, primary: true })[0][0] === "blocker");
check("connected without IPv4 is a blocker",
  linkSymptoms({ ...healthy, primary: true, addr: null }).some(([l, text]) => l === "blocker" && /IPv4/.test(text)));
check("standby without IPv4 is a warning",
  linkSymptoms({ ...healthy, addr: null }).some(([l, text]) => l === "warning" && /IPv4/.test(text)));

const summary = summarizeLinks([healthy, weak, down]);
check("summary counts blockers", summary.counts.blocker >= 1);
check("summary counts up radios", summary.upLinks === 2);
check("summary tolerates junk", summarizeLinks(null).upLinks === 0 && summarizeLinks([null, 5]).counts.blocker === 0);

const rows = messageRows({
  ws24: {
    kernel: { available: true, items: [{ severity: "error", message: "x" }] },
    supplicant: { available: false, unavailable: "supplicant", items: [] },
  },
});
check("message rows include unavailable journals", rows.length === 2 && rows[1].unavailable === "supplicant");
check("message rows skip empty groups", messageRows({ ws24: { kernel: { available: true, items: [] } } }).length === 0);

check("verdict prefers blockers", heroVerdict({ counts: { blocker: 1, bottleneck: 3 } }).color === "error");
check("verdict watches proof failure", heroVerdict({ counts: {}, proofState: "failed" }).label === "watch");
check("verdict watches agent failure", heroVerdict({ counts: {}, agentRc: 2 }).label === "watch");
check("verdict healthy", heroVerdict({ counts: {}, agentRc: 0 }).label === "healthy");

console.log("test-network-hero: " + (fails ? "FAIL " + fails : "PASS"));
process.exit(fails ? 1 : 0);
