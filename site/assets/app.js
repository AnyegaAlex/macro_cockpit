"use strict";
const el = (id) => document.getElementById(id);
const fmt = (n, digits=2) => Number.isFinite(Number(n)) ? Number(n).toFixed(digits) : "—";
const safe = (value) => String(value ?? "—").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const labels = {GROWTH:"Growth",INFLATION:"Inflation",LIQUIDITY:"Liquidity",RISK:"Risk",USD:"US dollar",CURVE:"Yield curve",LABOR:"Labor",HOUSING:"Housing"};
const colours = {GROWTH:"#315f7c",INFLATION:"#b56a43",LIQUIDITY:"#54836f",RISK:"#a44b45",USD:"#8874a2",CURVE:"#ad873d",LABOR:"#5f8090",HOUSING:"#82926a"};
async function getJson(path){const response=await fetch(path,{cache:"no-store"});if(!response.ok)throw new Error(path+" returned "+response.status);return response.json();}

function renderComposites(items){
  const root=el("composite-cards");
  if(!items||!items.length){root.innerHTML='<div class="loading-card">No valid composites were produced for this snapshot.</div>';return;}
  root.innerHTML=items.map(function(item){
    const name=labels[item.name]||item.name, v=Number(item.value);
    const klass=v>0.15?"positive":v<-.15?"negative":"";
    const value=Number.isFinite(v)?(v>0?"+":"")+fmt(v)+"σ":"—";
    const percentile=item.percentile==null?"Percentile unavailable":"Historical percentile "+safe(item.percentile)+"th";
    return '<article class="metric-card '+klass+'"><div class="metric-title">'+safe(name.toUpperCase())+'</div><div class="metric-value">'+value+'</div><div class="metric-meta">'+percentile+'</div><div class="metric-percentile">'+safe((item.parts||[]).length)+' inputs</div></article>';
  }).join("");
}

function renderChart(payload){
  const host=el("history-chart"), legend=el("chart-legend"), rows=payload&&payload.series||[];
  if(!rows.length){host.innerHTML='<div class="empty">No composite history is available yet.</div>';return;}
  const keys=Object.keys(rows[0]).filter(function(k){return k!=="date"&&rows.some(function(r){return r[k]!=null&&Number.isFinite(Number(r[k]));});});
  if(!keys.length){host.innerHTML='<div class="empty">No chartable composite history.</div>';return;}
  legend.innerHTML=keys.map(function(k){return '<span class="legend-item"><i class="legend-line" style="--legend:'+(colours[k]||"#687982")+'"></i>'+safe(labels[k]||k)+'</span>';}).join("");
  const w=1000,h=250,left=36,right=18,top=14,bottom=22;
  const values=rows.flatMap(function(r){return keys.map(function(k){return r[k]==null?NaN:Number(r[k]);}).filter(Number.isFinite);});
  let min=Math.min(-1,...values),max=Math.max(1,...values);if(max-min<.2){max+=.1;min-=.1;}
  const x=function(i){return left+(i/Math.max(1,rows.length-1))*(w-left-right);};
  const y=function(v){return top+((max-v)/(max-min))*(h-top-bottom);};
  const grid=[min,(min+max)/2,max];let svg='<svg viewBox="0 0 '+w+' '+h+'" role="img" aria-label="Historical macro composite chart">';
  grid.forEach(function(v){svg+='<line x1="'+left+'" x2="'+(w-right)+'" y1="'+y(v)+'" y2="'+y(v)+'" stroke="#e7ecef" stroke-width="1"/><text x="4" y="'+(y(v)+3)+'" font-size="10" fill="#84929a">'+v.toFixed(1)+'</text>';});
  if(min<0&&max>0)svg+='<line x1="'+left+'" x2="'+(w-right)+'" y1="'+y(0)+'" y2="'+y(0)+'" stroke="#aab6bd" stroke-dasharray="4 4"/>';
  keys.forEach(function(k){
    let points=[];
    function flush(){
      if(points.length>1)svg+='<polyline fill="none" stroke="'+(colours[k]||"#687982")+'" stroke-width="2.3" stroke-linejoin="round" stroke-linecap="round" points="'+points.join(" ")+'"/>';
      points=[];
    }
    rows.forEach(function(r,i){
      if(r[k]!=null&&Number.isFinite(Number(r[k])))points.push(x(i)+","+y(Number(r[k])));
      else flush();
    });
    flush();
  });
  svg+="</svg>";host.innerHTML=svg;
  el("history-basis").textContent=payload.history_basis||"Latest available vintage for each observation date.";
}

function renderChanges(items){
  const body=el("changes-body");
  if(!items||!items.length){body.innerHTML='<tr><td colspan="5" class="empty">No fresh indicator changes available.</td></tr>';return;}
  body.innerHTML=items.slice(0,18).map(function(r){
    const v=Number(r.change_value),cls=v>0?"positive-text":v<0?"negative-text":"";
    return '<tr><td>'+safe(r.label)+'</td><td>'+safe(r.level)+'</td><td class="'+cls+'">'+safe(r.change_str)+'</td><td>'+safe(r.z_str)+'</td><td>'+safe(r.last_obs)+'</td></tr>';
  }).join("");
}

function renderAlerts(items){
  const root=el("alerts-list");
  if(!items||!items.length){root.innerHTML='<div class="empty">No active rule-based alerts in this snapshot.</div>';return;}
  root.innerHTML=items.map(function(a){return '<div class="alert-row"><div class="alert-top"><span class="alert-title">'+safe(a.title)+'</span><span class="alert-tier">'+safe(a.tier)+'</span></div><p>'+safe(a.description)+' · '+safe(a.message)+'</p></div>';}).join("");
}

function renderSources(payload){
  const root=el("source-grid"),providers=payload&&payload.providers||{},names={fred:"FRED / ALFRED",yahoo:"Yahoo Finance",bis:"BIS",imf:"IMF",cftc:"CFTC",oecd:"OECD"};
  const items=Object.entries(providers);el("provider-count").textContent=items.length;
  if(!items.length){root.innerHTML='<div class="loading-card">No provider coverage reported.</div>';return;}
  root.innerHTML=items.map(function(pair){
    const id=pair[0],v=pair[1],hasStale=v.stale>0;
    const sourceState=v.source_status||"active",runState=v.last_run_status;
    let status="Not yet run";
    if(sourceState==="paused")status="Paused";
    else if(sourceState==="degraded")status="Degraded";
    else if(runState==="failed")status="Last run failed";
    else if(v.series>0)status=hasStale?"Review freshness":"Available";
    else if(runState==="succeeded")status="No stored observations";
    else if(runState==="running")status="Running";
    const name=v.name||names[id]||id.toUpperCase();
    const lastRun=v.last_run_finished_at||v.last_run_started_at;
    const runMeta=lastRun?("Last run "+lastRun.slice(0,16).replace("T"," ")+" · "+safe(v.rows_inserted||0)+" inserted"):"No ingestion run recorded";
    return '<article class="source-card"><div class="source-card-top"><strong>'+safe(name)+'</strong><span class="source-status">'+safe(status)+'</span></div><div class="source-count">'+safe(v.series)+' <small>series</small></div><div class="source-breakdown"><span class="fresh">'+safe(v.fresh)+' fresh</span><span>'+safe(v.aging)+' aging</span><span class="stale">'+safe(v.stale)+' stale</span></div><div class="source-last-run">'+safe(runMeta)+'</div></article>';
  }).join("");
}

let reportItems=[];
let reportPage=0;
const REPORTS_PER_PAGE=8;

function archiveHref(path, prefix){
  const value=String(path||"");
  const parts=value.split("/");
  if(!value.startsWith(prefix+"/")||parts.includes(".."))return "./";
  return "./"+value;
}

function renderReportPage(){
  const root=el("report-history");
  const pagination=el("report-pagination");
  const totalPages=Math.max(1,Math.ceil(reportItems.length/REPORTS_PER_PAGE));
  reportPage=Math.min(reportPage,totalPages-1);
  if(!reportItems.length){
    root.innerHTML='<div class="empty">No archived reports yet.</div>';
    pagination.hidden=true;
    return;
  }
  pagination.hidden=false;
  const start=reportPage*REPORTS_PER_PAGE;
  const pageItems=reportItems.slice(start,start+REPORTS_PER_PAGE);
  root.innerHTML=pageItems.map(function(item){
    const href=archiveHref(item.path,"reports");
    const snapshot=item.snapshot_path?archiveHref(item.snapshot_path,"data"):"";
    const modified=(item.as_of||item.modified_at||"").slice(0,16).replace("T"," ");
    const downloads=snapshot?'<a href="'+safe(snapshot)+'" download>JSON ↓</a>':'';
    return '<div class="report-item"><div><strong>'+safe(item.name)+'</strong><small>'+safe(modified)+' · '+Math.round((item.size_bytes||0)/1024)+' KB</small></div><span class="report-links"><a href="'+safe(href)+'">Open ↗</a>'+downloads+'</span></div>';
  }).join("");
  el("reports-page").textContent="Showing "+(start+1)+"-"+Math.min(start+REPORTS_PER_PAGE,reportItems.length)+" of "+reportItems.length;
  el("reports-newer").disabled=reportPage===0;
  el("reports-older").disabled=reportPage>=totalPages-1;
}

function renderReports(items){
  reportItems=Array.isArray(items)?items:[];
  reportPage=0;
  renderReportPage();
}

async function load(){
  try{
    const data=await Promise.all([
      getJson("./data/macro_state.json"),getJson("./data/composites_history.json"),
      getJson("./data/provider_health.json"),getJson("./data/manifest.json"),
      getJson("./reports/index.json")
    ]);
    const state=data[0],history=data[1],health=data[2],manifest=data[3],reports=data[4];
    el("run-status").textContent="Snapshot published";
    el("as-of").textContent=state.as_of||"—";
    el("generated-at").textContent=state.generated_at?"Generated "+state.generated_at.slice(0,16).replace("T"," ")+" UTC":"";
    el("series-count").textContent=state.series_count??"—";
    el("provider-count").textContent=state.source_count??"—";
    el("vintage-methods").textContent=Object.entries(state.vintage_methods||{}).map(function(p){return p[0].replace("_"," ")+" "+p[1];}).join(" · ")||"—";
    const regime=state.regime||{};
    el("regime-name").textContent=regime.name||regime.label||"Not classified";
    el("regime-description").textContent=regime.description||"A regime is shown only when required growth and inflation composites are available.";
    renderComposites(state.composites);renderChart(history);renderChanges(state.changes);renderAlerts(state.alerts);renderSources(health);renderReports(reports);
    if(manifest.raw_series_export_available)el("raw-series-downloads").hidden=false;
    if(manifest.report)el("latest-report").href="./"+manifest.report.replace(/^\.\//,"");
    el("footer-version").textContent="As of "+(manifest.as_of||"—")+" · "+(manifest.history_basis||"");
  }catch(error){
    el("run-status").textContent="Snapshot unavailable";
    el("composite-cards").innerHTML='<div class="loading-card">The dashboard could not load its published data. '+safe(error.message)+'</div>';
    el("history-chart").innerHTML='<div class="empty">No published history is currently available.</div>';
  }
}
document.addEventListener("DOMContentLoaded",function(){
  el("reports-newer").addEventListener("click",function(){reportPage=Math.max(0,reportPage-1);renderReportPage();});
  el("reports-older").addEventListener("click",function(){reportPage+=1;renderReportPage();});
  load();
});
