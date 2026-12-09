# Copyright (c) Opendatalab. All rights reserved.
"""内置解析服务监控页（/monitor）。

单文件 HTML（内联 CSS/JS，无静态资源与打包配置），风格参考 Strata 的
serve/web/monitor.html：状态卡片 + 任务列表 + 详情面板，前端 2 秒轮询既有
V1 接口与 /monitor/state。页面本身公开；数据接口沿用 api-key 鉴权，401 时
前端弹出 API key 输入并存入 sessionStorage。

`/monitor/state` 是 `mineru.monitor.collect_snapshot` 折算出的共享快照（与
`mineru-kit monitor` / `./setup.sh monitor` 同源），因此除了模型/队列/限额，页面还能直接
展示服务可达性与 GPU；缺字段时降级为占位符，不影响其余卡片。
"""

from __future__ import annotations

MONITOR_HTML = """<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>MinerU Parse Monitor</title>
<style>
:root,[data-theme=dark]{--bg:#0f1115;--surface:#171a21;--surface-2:#1f242e;--line:#2a3140;--ink:#e8ebf1;--muted:#8b94a7;--accent:#4f8cff;--accent-ink:#fff;--warn:#f5a623;--ok:#3ecf8e;--danger:#ff6b6b;--tint:#2a1a1e}
[data-theme=light]{--bg:#f5f6f8;--surface:#fff;--surface-2:#eef0f4;--line:#d9dde5;--ink:#1c2130;--muted:#5d6678;--accent:#2f6fed;--accent-ink:#fff;--warn:#b26a00;--ok:#188a55;--danger:#c23b3b;--tint:#fbeaea}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,"Segoe UI","PingFang SC",sans-serif}
button,input,select{font:inherit}button{cursor:pointer;color:inherit;background:var(--surface-2);border:1px solid var(--line);border-radius:9px;padding:8px 13px}button:hover{border-color:var(--accent)}button:disabled{opacity:.4;cursor:default}
header{height:64px;padding:0 28px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);background:var(--surface)}.brand{font-size:21px;font-weight:700}.brand span{font-size:13px;font-weight:400;margin-left:12px;color:var(--muted)}
main{max-width:1400px;margin:auto;padding:24px 28px}.top{display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}h1{margin:0;font-size:26px}h2{font-size:16px;margin:0}.sub{margin:4px 0 0;color:var(--muted)}.small{font-size:12.5px;color:var(--muted)}.controls{display:flex;gap:8px;flex-wrap:wrap}.primary{background:var(--accent);color:var(--accent-ink);border-color:transparent}
.notice{margin-top:14px;padding:10px 14px;background:var(--tint);color:var(--danger);border-radius:9px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:22px 0}.card{padding:16px 18px;border:1px solid var(--line);border-radius:13px;background:var(--surface)}
.label{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px}.value{font-size:26px;font-weight:500;margin-top:3px}
.dot{display:inline-block;width:9px;height:9px;border-radius:100%;background:var(--muted);margin-right:9px}.loaded .dot{background:var(--ok)}.busy .dot{background:var(--warn)}
.panel{border:1px solid var(--line);border-radius:14px;background:var(--surface);overflow:hidden}.panel-bar{padding:14px 18px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.filters{display:flex;gap:8px}
input,select{color:inherit;border:1px solid var(--line);background:var(--bg);padding:7px 10px;border-radius:8px}#search{width:200px}
.workspace{display:grid;grid-template-columns:minmax(320px,36%) minmax(0,1fr);min-height:440px}.jobs{border-right:1px solid var(--line);overflow-y:auto;max-height:640px}
.job{display:block;width:100%;text-align:left;border:0;border-bottom:1px solid var(--line);border-radius:0;background:transparent;padding:12px 16px}.job:hover{background:var(--surface-2)}.job.selected{background:var(--surface-2)}
.job .row{display:flex;justify-content:space-between;gap:10px}.job .id{font-family:ui-monospace,monospace;font-size:13px;margin-top:3px;overflow-wrap:anywhere}
.tag{font-size:11.5px;padding:2px 9px;border-radius:99px;background:var(--surface-2);border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.tag.running{color:var(--warn);border-color:var(--warn)}.tag.queued{color:var(--accent);border-color:var(--accent)}.tag.completed{color:var(--ok);border-color:var(--ok)}.tag.partial{color:var(--warn);border-color:var(--warn)}.tag.failed,.tag.canceled{color:var(--danger);border-color:var(--danger)}
.detail{padding:18px 20px;min-width:0}.empty{padding:60px 20px;text-align:center;color:var(--muted)}.empty strong{display:block;margin-bottom:6px;color:var(--ink)}
.facts{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0}.fact{padding:10px 12px;border:1px solid var(--line);border-radius:10px}.fact span{display:block;font-size:11.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}.fact b{font-weight:500;font-size:14.5px;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;margin-top:12px}th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:13.5px}th{color:var(--muted);font-weight:500;text-transform:uppercase;font-size:11.5px;letter-spacing:.6px}td.name{overflow-wrap:anywhere}
footer{display:flex;justify-content:space-between;gap:12px;margin:18px 4px 8px;color:var(--muted);font-size:13px}footer a{color:inherit}
@media(max-width:950px){.cards{grid-template-columns:repeat(2,1fr)}.workspace{grid-template-columns:1fr}.jobs{border-right:0;border-bottom:1px solid var(--line);max-height:280px}.facts{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<header><div class="brand">MinerU <span>Parse Monitor</span></div><div class="controls"><button id="key">API key</button><button id="theme">Light / dark</button></div></header>
<main>
<div class="top"><div><h1>Parse Monitor</h1><p class="sub">Model status, queue and every job, in one place.</p></div><div class="controls"><button id="unload" class="primary" disabled>Unload models</button></div></div>
<div id="error" class="notice" role="status" hidden></div>
<form id="auth" class="panel" style="margin-top:14px;padding:14px 16px" hidden><label for="api-key">API key</label> <input id="api-key" type="password" autocomplete="off" placeholder="Only needed if the server has a key"> <button class="primary">Connect</button></form>
<div class="cards">
<div class="card"><div class="label">Models</div><div id="model-state" class="value"><span class="dot"></span><span id="model-status">Connecting…</span></div><div id="model-note" class="small">Waiting for server</div></div>
<div class="card"><div class="label">Running now</div><div id="running" class="value">—</div><div id="queue-note" class="small">— queued</div></div>
<div class="card"><div class="label">Files processed</div><div id="files" class="value">—</div><div id="usage-note" class="small">pages · jobs created</div></div>
<div class="card"><div class="label">Last job</div><div id="last-job" class="value">—</div><div id="last-note" class="small">Wall-clock since start</div></div>
</div>
<div class="cards">
<div class="card"><div class="label">Web UI</div><div id="svc-webui" class="value"><span class="dot"></span><span>—</span></div><div class="small" id="note-webui">:8400</div></div>
<div class="card"><div class="label">VLM server</div><div id="svc-vlm" class="value"><span class="dot"></span><span>—</span></div><div class="small" id="note-vlm">:8402</div></div>
<div class="card"><div class="label">Router</div><div id="svc-router" class="value"><span class="dot"></span><span>—</span></div><div class="small" id="note-router">:8403</div></div>
<div class="card"><div class="label">GPU util</div><div id="gpu-line" class="value">—</div><div class="small" id="gpu-note">Visible devices</div></div>
</div>
<section class="panel"><div class="panel-bar"><h2>Jobs</h2><div class="filters"><input id="search" aria-label="Filter jobs" placeholder="Search job id or file"><select id="filter" aria-label="Job status"><option value="all">All statuses</option><option value="active">Active</option><option value="completed">Completed</option><option value="error">Errors</option></select></div></div>
<div class="workspace"><div id="jobs" class="jobs" aria-label="Job list"></div><div class="detail">
<div id="no-selection" class="empty"><strong>Inspect a job</strong>Select a job to see its files, progress and timing.</div>
<div id="selection" hidden><div style="display:flex;justify-content:space-between;gap:10px;align-items:center"><div id="detail-title" style="font-family:ui-monospace,monospace;overflow-wrap:anywhere"></div><span id="detail-status" class="tag"></span></div><div id="detail-time" class="small"></div>
<div class="facts"><div class="fact"><span>Tier</span><b id="d-tier">—</b></div><div class="fact"><span>Model</span><b id="d-model">—</b></div><div class="fact"><span>Queued ahead</span><b id="d-ahead">—</b></div><div class="fact"><span>Files done</span><b id="d-pages">—</b></div><div class="fact"><span>Created</span><b id="d-created">—</b></div><div class="fact"><span>Started</span><b id="d-started">—</b></div><div class="fact"><span>Finished</span><b id="d-finished">—</b></div><div class="fact"><span>Outputs</span><b id="d-outputs">—</b></div></div>
<table><thead><tr><th>File</th><th>Status</th><th>Pages</th><th>Stage</th></tr></thead><tbody id="d-files"></tbody></table></div>
</div></div></section>
<footer><span>Job state is persisted in the server's SQLite queue. Parsed content stays on this machine.</span><span>Document extraction powered by MinerU &middot; <a href="https://github.com/opendatalab/MinerU/blob/master/LICENSE.md" target="_blank" rel="license noopener">License</a></span><span id="updated">Connecting…</span></footer>
</main>
<script>
"use strict";
const $=id=>document.getElementById(id);
let apiKey=sessionStorage.getItem("mineru.monitor.key")||"";let selected=null,detail=null,jobs=[],state=null,stamp="",operating=false,actionError="";
document.documentElement.dataset.theme=localStorage.getItem("mineru.monitor.theme")||"dark";
const active=s=>s==="queued"||s==="running";
const fmt=t=>t?new Date(t).toLocaleTimeString():"—";
const dur=(a,b)=>{if(!a||!b)return "—";const s=(Date.parse(b)-Date.parse(a))/1000;return s>=60?`${Math.floor(s/60)}m ${Math.round(s%60)}s`:`${s.toFixed(1)}s`};
async function api(path,body){const r=await fetch(path,{cache:"no-store",headers:{...(apiKey?{Authorization:`Bearer ${apiKey}`}:{}),...(body!==undefined?{"Content-Type":"application/json"}:{})},...(body!==undefined?{method:"POST",body:JSON.stringify(body)}:{})});
const v=await r.json().catch(()=>({}));if(!r.ok){if(r.status===401)$("auth").hidden=false;throw new Error(v.error&&v.error.message||`HTTP ${r.status}`)}return v}
function notice(m){$("error").hidden=!m;$("error").textContent=m||""}
function text(id,v){const el=$(id);if(el.textContent!==String(v))el.textContent=v}
function list(){const q=$("search").value.toLowerCase(),f=$("filter").value;
const visible=jobs.filter(j=>`${j.job_id} ${(j.files||[]).map(x=>x.name).join(" ")}`.toLowerCase().includes(q)&&(f==="all"||(f==="active"?active(j.status):(f==="completed"?["completed","partial"].includes(j.status):["failed","canceled"].includes(j.status)))));
const next=JSON.stringify([visible,selected]);if(next===stamp)return;stamp=next;
$("jobs").replaceChildren();
if(!visible.length){const d=document.createElement("div");d.className="empty";d.textContent=jobs.length?"No matching jobs.":"No jobs yet. Parse requests will appear here automatically.";$("jobs").append(d)}
for(const j of visible){const b=document.createElement("button");b.className=`job${selected===j.job_id?" selected":""}`;b.setAttribute("aria-pressed",String(selected===j.job_id));
const row=document.createElement("div");row.className="row";const t=document.createElement("span");t.textContent=new Date(j.created_at).toLocaleTimeString();
const tag=document.createElement("span");tag.className=`tag ${j.status}`;tag.textContent=j.status;row.append(t,tag);
const id=document.createElement("div");id.className="id";id.textContent=j.job_id;
const meta=document.createElement("div");meta.className="small";meta.textContent=`${j.file_count} file(s)`;
b.append(row,id,meta);b.onclick=()=>{selected=j.job_id;detail=null;list()};$("jobs").append(b)}}
function showDetail(){if(!detail)return;const d=detail;
text("detail-title",d.job_id);const tag=$("detail-status");tag.className=`tag ${d.status}`;tag.textContent=d.status;
text("detail-time",`${d.created_at} → ${d.finished_at||(d.started_at?"running":"queued")}`);
text("d-tier",d.tier);text("d-model",d.model_status??"—");text("d-ahead",d.queued_ahead??"—");
const done=(d.files||[]).filter(f=>f.status==="completed").length;text("d-pages",`${done}/${(d.files||[]).length}`);
text("d-created",fmt(d.created_at));text("d-started",fmt(d.started_at));text("d-finished",fmt(d.finished_at));text("d-outputs",(d.output_formats||[]).join(", "));
const tb=$("d-files");tb.replaceChildren();
for(const f of d.files||[]){const tr=document.createElement("tr");const p=f.progress;
for(const cell of [f.name,f.status,p&&p.total_pages?`${p.current_page}/${p.total_pages}`:"—",(p&&p.stage)||(f.page_range||"")]){const td=document.createElement("td");if(cell===f.name)td.className="name";td.textContent=String(cell);tr.append(td)}tb.append(tr)}}
function runtime(st){const by={};for(const item of st.services||[]){by[item.name]=item}
for(const name of ["webui","vlm","router"]){const box=$("svc-"+name);const row=by[name];if(!box)continue;
box.className=`value ${row&&row.ok?"loaded":row?"busy":""}`;box.innerHTML='<span class="dot"></span><span></span>';box.lastElementChild.textContent=row?(row.ok?"Up":"Down"):"—";
const note=$("note-"+name);if(note&&row)note.textContent=`:${row.port} ${row.detail||""}`}
const devices=(st.gpu||{}).devices||[];const line=$("gpu-line");if(line)line.textContent=devices.length?devices.map(item=>item.util_percent==null?"-":`${item.util_percent}%`).join(" "):"—";
const pinned=(st.gpu||{}).pinned;if(pinned)$("gpu-note").textContent=String(pinned).slice(0,48)}
async function refresh(){try{
const [st,usage,page]=await Promise.all([api("/monitor/state"),api("/v1/usage"),api("/v1/parse/jobs?limit=100&order=desc")]);
state=st;
runtime(st);
if(selected&&!page.data.some(j=>j.job_id===selected)){selected=null;detail=null;$("selection").hidden=true;$("no-selection").hidden=false}
if(selected){const d=await api(`/v1/parse/jobs/${selected}`);detail=d;showDetail()}
jobs=page.data;
const running=st.queue.running,pending=st.queue.pending;
const label=st.model_status==="loading"?"Loading…":running?"In use":st.model_status==="loaded"?"Loaded":"Unloaded";
text("model-status",label);$("model-state").className=`value ${running||st.model_status==="loading"?"busy":st.model_status==="loaded"?"loaded":""}`;
text("model-note",(st.model_idle_ttl_s>0?`Idle unload after ${st.model_idle_ttl_s}s`:st.model_status==="loaded"?"Resident until shutdown":"Loads on demand with the next job")+(st.models&&st.models.source?` · via ${st.models.source}`:"")+(st.models&&st.models.tiers?` · OCR ${st.models.tiers.ocr_tier_decision} · MFR ${st.models.tiers.formula_variant_decision}`:"")+(st.vlm?` · VLM ${st.vlm.status}`:""));
text("running",String(running));text("queue-note",`${pending} queued · max ${st.limits.max_concurrent_jobs} concurrent`);
text("files",String(usage.current.files_processed));text("usage-note",`${usage.current.pages_processed} pages · ${usage.current.jobs_created} jobs`);
const last=jobs.find(j=>!active(j.status));
text("last-job",last?dur(last.started_at,last.finished_at):"—");text("last-note",last?`${last.status} · ${last.job_id}`:"No finished job yet");
$("unload").disabled=operating||running>0||pending>0||st.model_status!=="loaded";
list();text("updated",`Live · updated ${new Date().toLocaleTimeString()}`);if(!operating)notice(actionError)}
catch(e){notice(e.message);text("updated","Disconnected · retrying");$("unload").disabled=true}}
$("unload").onclick=async()=>{actionError="";operating=true;$("unload").disabled=true;text("model-status","Unloading…");
try{await api("/monitor/unload",{});notice("")}catch(e){actionError=e.message;notice(actionError)}finally{operating=false;await refresh()}};
$("key").onclick=()=>{$("auth").hidden=!$("auth").hidden;if(!$("auth").hidden)$("api-key").focus()};
$("auth").onsubmit=async ev=>{ev.preventDefault();apiKey=$("api-key").value.trim();sessionStorage.setItem("mineru.monitor.key",apiKey);$("auth").hidden=true;await refresh()};
$("theme").onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=t;localStorage.setItem("mineru.monitor.theme",t)};
$("search").oninput=list;$("filter").onchange=list;
async function poll(){await refresh();setTimeout(poll,2000)}poll();
</script>
</body>
</html>
"""

__all__ = ["MONITOR_HTML"]
