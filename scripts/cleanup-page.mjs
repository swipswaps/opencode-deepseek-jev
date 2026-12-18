// cleanup-page.mjs — read-only Docker cleanup panel for :5099.
// Reads data/observability/docker-cleanup.json (written by
// scripts/docker-cleanup-inventory.sh) and writes a snapshot-then-prune plan
// file. It never deletes anything itself.
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const JSON_PATH = fileURLToPath(new URL("../data/observability/docker-cleanup.json", import.meta.url));
const PLAN_DIR = fileURLToPath(new URL("../data/observability", import.meta.url));

export function apiCleanup() {
  try { return JSON.parse(readFileSync(JSON_PATH, "utf8")); }
  catch (e) { return { available: false, error: String(e && e.message ? e.message : e) }; }
}

function pruneFor(cat, until) {
  switch (cat) {
    case "dangling": return "docker image prune -f";
    case "unused": return "docker image prune -a -f";
    case "buildcache": return "docker builder prune -f --filter until=" + until;
    case "stopped": return "docker container prune -f";
    case "volumes": return "docker volume prune -f";
    default: return null;
  }
}

const IMG_RE = /^[0-9a-f]{12,64}$/;

export function apiCleanupPlan(doc) {
  const cats = Array.isArray(doc && doc.categories) ? doc.categories.filter((c) => pruneFor(c, "24h")) : [];
  const imgs = Array.isArray(doc && doc.images) ? doc.images.filter((i) => IMG_RE.test(String(i))) : [];
  if (!cats.length && !imgs.length) return { ok: false, error: "nothing selected" };
  const until = /^[0-9]+[hdm]$/.test((doc && doc.buildcacheUntil) || "") ? doc.buildcacheUntil : "24h";
  const ts = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14);
  const file = PLAN_DIR + "/cleanup-plan-" + ts + ".sh";
  const lines = [
    "#!/usr/bin/env bash",
    "set -u",
    'HERE=$(cd "$(dirname "$0")" && pwd)',
    'REPO=$(cd "$HERE/../.." && pwd)',
    'echo "== snapshot first (recovery manifest) =="',
    'bash "$REPO/scripts/docker-cleanup-runner.sh" --snapshot',
  ];
  if (imgs.length) {
    lines.push('echo "== remove ' + imgs.length + ' selected image(s) =="');
    for (const id of imgs) lines.push('docker rmi "' + id + '" || true');
  }
  for (const c of cats) {
    const cmd = pruneFor(c, until);
    lines.push('echo "== ' + c + ': ' + cmd + ' =="');
    lines.push(cmd);
  }
  lines.push('echo "== after =="');
  lines.push("docker system df");
  lines.push("");
  try {
    mkdirSync(PLAN_DIR, { recursive: true });
    writeFileSync(file, lines.join("\n"), { mode: 0o755 });
  } catch (e) {
    return { ok: false, error: String(e && e.message ? e.message : e) };
  }
  const rel = "data/observability/" + file.split("/").pop();
  return { ok: true, path: rel, command: "bash " + rel, images: imgs.length, categories: cats, snapshot: true };
}

const CSS = `
body{margin:0;background:var(--bg,#0d1117);color:var(--fg,#e6edf3);font:13px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1200px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:8px 0}h2{font-size:14px;margin:22px 0 8px}
.muted{color:var(--muted,#8b949e)}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}
.stat{background:var(--surface,#161b22);border:1px solid var(--border,#30363d);border-radius:10px;padding:10px 14px;min-width:150px}
.stat b{display:block;font-size:19px}
.tree{list-style:none;padding:0;margin:0}
.tree li{border-left:2px solid var(--border,#30363d);padding:6px 10px;margin:6px 0;background:var(--surface,#161b22);border-radius:6px}
.toggle{display:inline-flex;gap:8px;align-items:center;margin:4px 12px 4px 0;background:var(--surface,#161b22);border:1px solid var(--border,#30363d);border-radius:999px;padding:6px 12px;cursor:pointer;user-select:none}
.toggle.risk-high{border-color:#ff7b72}
.gantt{width:100%;border-collapse:collapse;min-width:760px}
.gantt th,.gantt td{padding:4px 6px;border-bottom:1px solid var(--border,#30363d);text-align:left;white-space:nowrap}
.track{position:relative;height:14px;background:#21262d;border-radius:3px;min-width:220px;width:100%}
.bar{position:absolute;top:0;height:14px;border-radius:3px}
.bar.keep{background:#2ea04355}.bar.prune{background:#ff7b7277;outline:1px solid #ff7b72}
.risk-low{color:#2ea043}.risk-medium{color:#d29922}.risk-high{color:#ff7b72}
button{border-radius:999px;padding:8px 16px;border:1px solid var(--border,#30363d);background:var(--accent,#2ea043);color:#0d1117;font-weight:600;cursor:pointer}
button.ghost{background:transparent;color:var(--fg,#e6edf3)}
pre{background:var(--surface,#161b22);border:1px solid var(--border,#30363d);border-radius:8px;padding:10px;overflow:auto;white-space:pre-wrap}
code{background:#21262d;padding:1px 5px;border-radius:4px}
.cloud{line-height:2.2;background:var(--surface,#161b22);border:1px solid var(--border,#30363d);border-radius:10px;padding:14px;text-align:center}
.cloud span{margin:2px 8px;display:inline-block}
details{background:var(--surface,#161b22);border:1px solid var(--border,#30363d);border-radius:8px;padding:8px 10px;margin:6px 0}
`;

const BODY = [
  '<h1>Docker cleanup — decision tree, selectable Gantt, snapshot + plan</h1>',
  '<div id="status" class="muted">loading…</div>',
  '<div id="stats" class="stats"></div>',
  '<h2>Word cloud — images · projects · recurring rules/prompts</h2><div id="cloud" class="cloud"></div>',
  '<h2>Decision tree</h2><ul id="tree" class="tree"></ul>',
  '<h2>Category toggles</h2><div id="toggles"></div>',
  '<h2>Gantt — image age (created → now); select rows to remove</h2>',
  '<p class="muted">Each bar is an image, length = age. Red = prune candidate; green = in use (cannot remove). Docker image sizes are in the label.</p>',
  '<div style="overflow:auto"><table class="gantt" id="gantt"><thead><tr><th></th><th>image</th><th>size</th><th>age</th><th>decision</th><th>recovery</th><th>created → now</th></tr></thead><tbody></tbody></table></div>',
  '<h2>Stopped containers</h2><div id="stopped" class="muted"></div>',
  '<h2>Dangling volumes</h2><div id="vols" class="muted"></div>',
  '<h2>Repo hygiene — banned constructs with known fixes</h2><p class="muted">Local source exists for 32 projects (Dockerfiles/compose), so dangling images and build cache are rebuildable. These are the recurring code traps found across the repos:</p><div id="hygiene" class="muted"></div>',
  '<h2>Snapshot + plan</h2>',
  '<p class="muted">Nothing is deleted here. This writes a plan that snapshots first (recovery manifest), then removes only what you selected. Run it on the host with the single command shown.</p>',
  '<button id="plan">Snapshot &amp; generate plan</button> <button id="none" class="ghost">clear selection</button>',
  '<pre id="out">(select rows/categories, then generate)</pre>',
].join("");

const JS = `
var DATA=null, SEL={}, CATS={};
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function fmtAge(h){if(h==null)return '?';if(h>=48)return Math.round(h/24)+'d';return Math.round(h)+'h';}
function stat(label,val,sub){return '<div class="stat"><span class="muted">'+esc(label)+'</span><b>'+esc(val)+'</b><span class="muted">'+esc(sub||'')+'</span></div>';}
function renderCloud(d){
  var w=(d.wordcloud||[]); var el=document.getElementById('cloud'); if(!el)return;
  if(!w.length){el.textContent='(none)';return;}
  var max=1; w.forEach(function(x){if(x.weight>max)max=x.weight;});
  el.innerHTML=w.map(function(x){
    var sz=11+Math.round(20*Math.sqrt(x.weight/max));
    var col=x.text.indexOf('rule:')===0?'#ff7b72':(x.text.indexOf('proj:')===0?'#2ea043':'#e6edf3');
    return '<span style="font-size:'+sz+'px;color:'+col+'" title="weight '+esc(x.weight)+'">'+esc(x.text.replace(/^(rule|proj):/,''))+'</span>';
  }).join('');
}
function renderHygiene(d){
  var f=(d.findings||[]).slice(0,30); var tot=d.hygiene_totals||{};
  var h='<p>totals: '+Object.keys(tot).map(function(k){return esc(k)+'='+esc(tot[k]);}).join(' · ')+'</p>';
  if(!f.length){h+='<p>(none)</p>';}
  h+=f.map(function(r){
    var counts=Object.keys(r.counts).map(function(k){return esc(k)+'='+esc(r.counts[k]);}).join(' ');
    var ex=(r.examples||[]).slice(0,3).map(function(e){var p=e.file.split('/Documents/')[1]||e.file;return '<div class="muted">'+esc(p)+':'+esc(e.line)+' <code>'+esc(e.text)+'</code></div>';}).join('');
    return '<details><summary><code>'+esc(r.repo)+'</code> '+counts+'</summary>'+ex+'</details>';
  }).join('');
  var el=document.getElementById('hygiene'); if(el)el.innerHTML=h;
}
function render(d){
  var st=document.getElementById('status');
  if(!d||d.available===false){st.textContent='inventory not available yet. Run: bash scripts/docker-cleanup-inventory.sh';return;}
  DATA=d; st.textContent='host '+d.host+' · generated '+d.generated;
  renderCloud(d); renderHygiene(d);
  var s=d.summary||{};
  document.getElementById('stats').innerHTML =
    stat('images reclaimable',(s.images||{}).reclaimable||'0',(s.images||{}).total+' total / '+(s.images||{}).active+' active')+
    stat('build cache',(s.buildcache||{}).reclaimable||'0',(s.buildcache||{}).total+' entries')+
    stat('dangling images',s.dangling_images||0,'safe to prune')+
    stat('unused tagged images',s.unused_images||0,'re-pullable')+
    stat('stopped containers',s.stopped_containers||0,'exited/created/dead')+
    stat('dangling volumes',s.dangling_volumes||0,'DATA LOSS risk');
  var tree=(d.decisionTree||[]).map(function(t){
    var risk='risk-'+esc(t.risk||'low');
    return '<li><b>'+esc(t.id)+'</b> — '+esc(t.condition)+'<br><span class="muted">action:</span> <code>'+esc(t.action)+'</code> '+
      '<span class="muted">reclaim '+esc(t.reclaim||'')+' · risk <span class="'+risk+'">'+esc(t.risk||'')+'</span> · recoverable: '+esc(t.recoverable||'')+'</span></li>';
  }).join('');
  document.getElementById('tree').innerHTML=tree||'<li class="muted">none</li>';

  var cats=[['dangling','dangling images','low'],['unused','unused tagged images','medium'],['buildcache','build cache','low'],['stopped','stopped containers','low'],['volumes','dangling volumes','high']];
  document.getElementById('toggles').innerHTML=cats.map(function(c){
    return '<label class="toggle '+(c[2]==='high'?'risk-high':'')+'"><input type="checkbox" data-cat="'+c[0]+'"> '+esc(c[1])+' <span class="muted">('+c[2]+' risk)</span></label>';
  }).join('');

  var imgs=(d.images||[]).slice().sort(function(a,b){return (b.size_bytes||0)-(a.size_bytes||0);});
  var maxAge=1; imgs.forEach(function(i){if((i.age_hours||0)>maxAge)maxAge=i.age_hours;});
  var rows=imgs.slice(0,200).map(function(i){
    var cls=i.in_use?'keep':'prune';
    var w=Math.max(2,Math.round(((i.age_hours||0)/maxAge)*100));
    var cb=i.in_use?'<input type="checkbox" disabled title="in use">':'<input type="checkbox" data-img="'+esc(i.id)+'" data-class="'+(i.dangling?'dangling':'unused')+'">';
    var rec=i.recovery?(i.recovery.project?('rebuild '+String(i.recovery.project).slice(0,8)):(i.recovery.via||'rebuild')):'—';
    return '<tr><td>'+cb+'</td><td><code>'+esc(i.ref)+'</code> <span class="muted">'+esc(i.id)+'</span></td><td>'+esc(i.size)+'</td><td>'+fmtAge(i.age_hours)+'</td><td>'+esc(i.decision)+'</td><td>'+esc(rec)+'</td><td><div class="track"><div class="bar '+cls+'" style="left:0;width:'+w+'%"></div></div></td></tr>';
  }).join('');
  document.querySelector('#gantt tbody').innerHTML=rows||'<tr><td colspan="6" class="muted">no images</td></tr>';

  var stopped=(d.stopped||[]).map(function(c){return '<div><code>'+esc(c.name)+'</code> <span class="muted">'+esc(c.status)+' · '+esc(c.image)+'</span></div>';}).join('');
  document.getElementById('stopped').innerHTML=stopped||'(none)';
  var vols=(d.danglingVolumes||[]).map(function(v){return '<code>'+esc(v)+'</code>';}).join(' ');
  document.getElementById('vols').innerHTML=vols||'(none)';

  document.querySelectorAll('[data-img]').forEach(function(el){el.addEventListener('change',function(){SEL[el.getAttribute('data-img')]=el.checked;});});
  document.querySelectorAll('[data-cat]').forEach(function(el){el.addEventListener('change',function(){
    CATS[el.getAttribute('data-cat')]=el.checked;
    var c=el.getAttribute('data-cat');
    if(c==='dangling'||c==='unused'){document.querySelectorAll('[data-class="'+c+'"]').forEach(function(x){x.checked=el.checked;SEL[x.getAttribute('data-img')]=el.checked;});}
  });});
  document.getElementById('none').onclick=function(){SEL={};CATS={};document.querySelectorAll('#gantt input[type=checkbox]').forEach(function(x){x.checked=false;});document.querySelectorAll('[data-cat]').forEach(function(x){x.checked=false;});document.getElementById('out').textContent='(cleared)';};
  document.getElementById('plan').onclick=function(){
    var images=Object.keys(SEL).filter(function(k){return SEL[k];});
    var categories=Object.keys(CATS).filter(function(k){return CATS[k];});
    var out=document.getElementById('out'); out.textContent='generating…';
    fetch('/api/cleanup/plan',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({images:images,categories:categories})})
      .then(function(r){return r.json();}).then(function(j){
        if(!j.ok){out.textContent='error: '+(j.error||'unknown');return;}
        out.textContent='plan written: '+j.path+'\\n\\nrun on the host from the repo root:\\n  '+j.command+'\\n\\n(snapshot included; images='+j.images+' categories='+(j.categories||[]).join(',')+')';
      }).catch(function(e){out.textContent='request failed: '+e;});
  };
}
fetch('/api/cleanup',{credentials:'same-origin'}).then(function(r){return r.json();}).then(render).catch(function(e){document.getElementById('status').textContent='load failed: '+e;});
`;

export function cleanupHtml(navHtml) {
  return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>cleanup · opencode observability</title><style>' +
    CSS + '</style></head><body>' + navHtml + '<main id="main">' + BODY + '</main><script>' + JS + '</script></body></html>';
}
