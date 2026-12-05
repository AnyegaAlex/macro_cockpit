"use strict";
const el = (id) => document.getElementById(id);
const fmt = (n, digits=2) => Number.isFinite(Number(n)) ? Number(n).toFixed(digits) : "—";
const safe = (value) => String(value ?? "—").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const safeHttpHref = (value) => {
  const url = String(value || "");
  return /^https?:\/\//i.test(url) ? safe(url) : "";
};
const friendlyRightsStatus = (value) => String(value || "not reviewed")
  .replace(/^blocked_pending_/, "Review pending: ")
  .replace(/_/g, " ");
const labels = {GROWTH:"Growth",INFLATION:"Inflation",LIQUIDITY:"Liquidity",RISK:"Risk",USD:"US dollar",CURVE:"Yield curve",LABOR:"Labor",HOUSING:"Housing"};
const colours = {GROWTH:"#315f7c",INFLATION:"#b56a43",LIQUIDITY:"#54836f",RISK:"#a44b45",USD:"#8874a2",CURVE:"#ad873d",LABOR:"#5f8090",HOUSING:"#82926a"};
const BUSY_IDS = ["composite-cards","history-chart","changes-body","alerts-list","source-grid","report-history"];
async function getJson(path){const response=await fetch(path,{cache:"no-store"});if(!response.ok)throw new Error(path+" returned "+response.status);return response.json();}

function setDashboardBusy(busy){
  BUSY_IDS.forEach(function(id){el(id).setAttribute("aria-busy",String(busy));});
}

function setTime(id, value, prefix=""){
  const node=el(id), raw=String(value||"");
  if(!raw){node.removeAttribute("datetime");node.textContent="—";return;}
  node.setAttribute("datetime",raw);
  node.textContent=prefix+raw.slice(0,16).replace("T"," ")+(raw.includes("T")?" UTC":"");
}

function renderComposites(items){
  const root=el("composite-cards");
  if(!items||!items.length){root.innerHTML='<div class="empty">No valid composites were produced for this snapshot.</div>';return;}
  root.innerHTML=items.map(function(item){
    const name=labels[item.name]||item.name, v=Number(item.value);
    const klass=v>0.15?"positive":v<-.15?"negative":"";
    const value=Number.isFinite(v)?(v>0?"+":"")+fmt(v)+"σ":"—";
    const percentile=item.percentile==null?"Percentile unavailable":"Historical percentile "+safe(item.percentile)+"th";
    return '<article class="metric-card '+klass+'"><div class="metric-title">'+safe(name.toUpperCase())+'</div><div class="metric-value">'+value+'</div><div class="metric-meta">'+percentile+'</div><div class="metric-percentile">'+safe((item.parts||[]).length)+' inputs</div></article>';
  }).join("");
}

function renderChartTable(rows, keys){
  const head=el("history-table-head"), body=el("history-table-body");
  head.innerHTML='<tr><th scope="col">Observation date</th>'+keys.map(function(k){return '<th scope="col">'+safe(labels[k]||k)+' (σ)</th>';}).join("")+'</tr>';
  if(!rows.length){body.innerHTML='<tr><td colspan="'+(keys.length+1)+'" class="empty">No historical composite observations are available.</td></tr>';return;}
  body.innerHTML=rows.map(function(row){
    const date=String(row.date||"");
    const cells=keys.map(function(k){return '<td>'+((row[k]==null||!Number.isFinite(Number(row[k])))?"—":fmt(Number(row[k]))+"σ")+'</td>';}).join("");
    return '<tr><th scope="row">'+(date?'<time datetime="'+safe(date)+'">'+safe(date)+'</time>':"—")+'</th>'+cells+'</tr>';
  }).join("");
}

function renderChart(payload){
  const host=el("history-chart"), legend=el("chart-legend"), rows=payload&&payload.series||[];
  if(!rows.length){host.innerHTML='<div class="empty">No composite history is available yet.</div>';legend.textContent="";renderChartTable([],[]);el("history-chart-description").textContent="No historical composite observations are available.";el("history-basis").textContent=payload&&payload.history_basis||"History basis unavailable.";return;}
  const keys=Object.keys(rows[0]).filter(function(k){return k!=="date"&&rows.some(function(r){return r[k]!=null&&Number.isFinite(Number(r[k]));});});
  if(!keys.length){host.innerHTML='<div class="empty">No chartable composite history.</div>';legend.textContent="";renderChartTable([],[]);el("history-chart-description").textContent="No chartable composite history is available.";return;}
  legend.innerHTML=keys.map(function(k){return '<span class="legend-item"><i class="legend-line" aria-hidden="true" style="--legend:'+(colours[k]||"#687982")+'"></i>'+safe(labels[k]||k)+'</span>';}).join("");
  const dates=rows.map(function(r){return String(r.date||"");}).filter(Boolean);
  const start=dates[0]||"Earlier observations", end=dates[dates.length-1]||"Latest";
  el("chart-start-label").textContent=start;el("chart-end-label").textContent=end;
  const w=1000,h=250,left=48,right=18,top=14,bottom=22;
  const values=rows.flatMap(function(r){return keys.map(function(k){return r[k]==null?NaN:Number(r[k]);}).filter(Number.isFinite);});
  let min=Math.min(-1,...values),max=Math.max(1,...values);if(max-min<.2){max+=.1;min-=.1;}
  const x=function(i){return left+(i/Math.max(1,rows.length-1))*(w-left-right);};
  const y=function(v){return top+((max-v)/(max-min))*(h-top-bottom);};
  const grid=[min,(min+max)/2,max];
  let svg='<svg viewBox="0 0 '+w+' '+h+'" role="img" aria-labelledby="history-chart-svg-title history-chart-svg-description"><title id="history-chart-svg-title">Historical macro composite chart</title><desc id="history-chart-svg-description">Standardised composite readings from '+safe(start)+' through '+safe(end)+'. Values are expressed in standard deviations. Exact values are available in the chart data table.</desc>';
  grid.forEach(function(v){svg+='<line x1="'+left+'" x2="'+(w-right)+'" y1="'+y(v)+'" y2="'+y(v)+'" stroke="#e7ecef" stroke-width="1"/><text x="4" y="'+(y(v)+3)+'" font-size="10" fill="#84929a">'+v.toFixed(1)+'σ</text>';});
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
  renderChartTable(rows,keys);
  el("history-chart-description").textContent="The chart displays "+keys.map(function(k){return labels[k]||k;}).join(", ")+" from "+start+" to "+end+". Values are standard deviations. Open the chart data table for exact observations.";
  el("history-basis").textContent=payload.history_basis||"Latest available vintage for each observation date.";
}

function renderChanges(items){
  const body=el("changes-body");
  if(!items||!items.length){body.innerHTML='<tr><td colspan="5" class="empty">No fresh indicator changes are available in this snapshot.</td></tr>';return;}
  body.innerHTML=items.slice(0,18).map(function(r){
    const v=Number(r.change_value),cls=v>0?"positive-text":v<0?"negative-text":"";
    const observation=String(r.last_obs||"");
    return '<tr><td>'+safe(r.label)+'</td><td>'+safe(r.level)+'</td><td class="'+cls+'">'+safe(r.change_str)+'</td><td>'+safe(r.z_str)+'</td><td>'+(observation?'<time datetime="'+safe(observation)+'">'+safe(observation)+'</time>':"—")+'</td></tr>';
  }).join("");
}

function renderAlerts(items){
  const root=el("alerts-list");
  if(!items||!items.length){root.innerHTML='<div class="empty">No active rule-based alerts in this snapshot.</div>';return;}
  root.innerHTML=items.map(function(a){
    const affected=(a.fired||[]).map(function(item){return item.series_id;}).filter(Boolean);
    const affectedText=affected.length?'<p class="alert-affected">Affected series: '+safe([...new Set(affected)].join(", "))+'</p>':"";
    return '<article class="alert-row"><div class="alert-top"><span class="alert-title">'+safe(a.title)+'</span><span class="alert-tier">'+safe(a.tier)+'</span></div><p>'+safe(a.description)+' · '+safe(a.message)+'</p>'+affectedText+'</article>';
  }).join("");
}

function renderSources(payload){
  const root=el("source-grid"),providers=payload&&payload.providers||{},names={fred:"FRED / ALFRED",yahoo:"Yahoo Finance",bis:"BIS",imf:"IMF",cftc:"CFTC",oecd:"OECD"};
  const rights=payload&&payload.rights||{},rightsProviders=rights.providers||{},rightsSeries=rights.series||[];
  const items=Object.entries(providers);el("provider-count").textContent=items.length;
  if(!items.length){root.innerHTML='<div class="empty">No provider coverage was reported.</div>';return;}
  root.innerHTML=items.map(function(pair){
    const id=pair[0],v=pair[1],hasStale=Number(v.stale||0)>0;
    const sourceState=v.source_status||"active",runState=v.last_run_status;
    let status="Not yet run",tone="neutral";
    if(sourceState==="paused"){status="Paused";tone="neutral";}
    else if(sourceState==="degraded"){status="Degraded";tone="error";}
    else if(runState==="failed"){status="Last run failed";tone="error";}
    else if(Number(v.series||0)>0){status=hasStale?"Review freshness":"Available";tone=hasStale?"warning":"success";}
    else if(runState==="succeeded"){status="No stored observations";tone="warning";}
    else if(runState==="running"){status="Running";tone="warning";}
    const name=v.name||names[id]||id.toUpperCase();
    const lastRun=v.last_run_finished_at||v.last_run_started_at;
    const runTime=lastRun?String(lastRun).slice(0,16).replace("T"," "):"";
    const runMeta=lastRun?('Last run <time datetime="'+safe(lastRun)+'">'+safe(runTime)+' UTC</time> · '+safe(v.rows_inserted||0)+' inserted') : "No ingestion run recorded";
    const policy=rightsProviders[id]||{};
    const citations=rightsSeries.filter(function(item){return item.source_id===id;});
    const rightsLabel=policy.release_cleared===true?"Cleared for publication":"Not cleared for publication";
    const licenseName=safe(policy.license_name||"Licence not identified");
    const rightsTone=policy.release_cleared===true?"success":"warning";
    const termsLinks=(policy.terms_urls||[policy.terms_url]).filter(Boolean).map(function(url,index){
      const href=safeHttpHref(url);
      return href?'<a href="'+href+'" target="_blank" rel="noopener noreferrer">Official terms '+(index+1)+'</a>':"";
    }).filter(Boolean).join(" · ");
    const requiredNotice=policy.required_notice?'<p class="source-required-notice">'+safe(policy.required_notice)+'</p>':"";
    const citationRows=citations.map(function(item){
      const seriesName=safe(item.series_name||item.series_id);
      const seriesId=safe(item.series_id);
      const sourceHref=safeHttpHref(item.series_reference_url||item.source_url);
      const sourceLink=sourceHref?'<a href="'+sourceHref+'" target="_blank" rel="noopener noreferrer">Series source</a>':"";
      const restrictionParts=[item.additional_rightsholder,item.copyright_classification,item.additional_restrictions].filter(Boolean);
      const restrictions=restrictionParts.length?'<p class="series-rights-note">Series-level rights: '+safe(restrictionParts.join("; "))+'</p>':"";
      return '<li><strong>'+seriesName+'</strong> <code>'+seriesId+'</code><p>'+safe(item.citation_text||"Citation not available")+'</p><small>Citation: '+safe(friendlyRightsStatus(item.citation_status))+' · Rights: '+safe(friendlyRightsStatus(item.operational_release_gate))+'</small>'+restrictions+(sourceLink?'<p>'+sourceLink+'</p>':"")+'</li>';
    }).join("");
    const conditions=[
      ["Automated access",policy.automated_access_status],
      ["Storage / archiving",policy.storage_archiving_status],
      ["Software / AI development",policy.ai_or_software_development_status],
    ].filter(function(item){return item[1];});
    const conditionRows=conditions.map(function(item){return '<p><b>'+safe(item[0])+':</b> '+safe(friendlyRightsStatus(item[1]))+'</p>';}).join("");
    const providerRestrictions=policy.additional_provider_restrictions?'<details class="source-provider-conditions"><summary>Provider-specific conditions</summary><p>'+safe(policy.additional_provider_restrictions)+'</p></details>':"";
    const requiredDisclosures=(policy.transformation_disclosure_required||policy.downstream_terms_notice_required)?'<p class="source-required-notice">'+(policy.transformation_disclosure_required?'Provider requires disclosure of transformations. ':'')+(policy.downstream_terms_notice_required?'Provider requires downstream users to receive its terms.':'')+'</p>':"";
    const rightsDetails=rights.registry_version?'<div class="source-rights"><div><strong>Publication rights</strong> <span class="source-rights-status status--'+rightsTone+'">'+rightsLabel+'</span></div><p><b>Licence / terms:</b> '+licenseName+'</p><p><b>Commercial use:</b> '+safe(friendlyRightsStatus(policy.commercial_use_status||"Not reviewed"))+'</p><p><b>Redistribution:</b> '+safe(friendlyRightsStatus(policy.redistribution_status||"Not reviewed"))+'</p><p><b>Attribution:</b> '+safe(friendlyRightsStatus(policy.citation_requirement||"Not reviewed"))+'</p>'+conditionRows+(termsLinks?'<p>'+termsLinks+'</p>':"")+requiredNotice+requiredDisclosures+providerRestrictions+'<details class="source-citations"><summary>Series citations and rights ('+citations.length+')</summary>'+(citationRows?'<ul>'+citationRows+'</ul>':'<p>No series from this provider are present in the current snapshot.</p>')+'</details></div>':'<div class="source-rights"><strong>Rights metadata unavailable</strong></div>';
    return '<article class="source-card"><div class="source-card-top"><strong>'+safe(name)+'</strong><span class="source-status status--'+tone+'">'+safe(status)+'</span></div><div class="source-count">'+safe(v.series)+' <small>series</small></div><div class="source-breakdown"><span class="fresh">'+safe(v.fresh)+' fresh</span><span>'+safe(v.aging)+' aging</span><span class="stale">'+safe(v.stale)+' stale</span></div><div class="source-last-run">'+runMeta+'</div>'+rightsDetails+'</article>';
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
  const root=el("report-history"),pagination=el("report-pagination");
  const totalPages=Math.max(1,Math.ceil(reportItems.length/REPORTS_PER_PAGE));
  reportPage=Math.min(reportPage,totalPages-1);
  if(!reportItems.length){root.innerHTML='<div class="empty">No archived reports yet.</div>';pagination.hidden=true;return;}
  pagination.hidden=false;
  const start=reportPage*REPORTS_PER_PAGE;
  const pageItems=reportItems.slice(start,start+REPORTS_PER_PAGE);
  root.innerHTML=pageItems.map(function(item){
    const href=archiveHref(item.path,"reports");
    const snapshot=item.snapshot_path?archiveHref(item.snapshot_path,"data"):"";
    const modified=String(item.as_of||item.modified_at||"");
    const displayDate=modified.slice(0,16).replace("T"," ")+(modified.includes("T")?" UTC":"");
    const downloads=snapshot?'<a href="'+safe(snapshot)+'" download aria-label="Download data snapshot for '+safe(item.name)+'">JSON <span aria-hidden="true">↓</span></a>':'';
    const size=Math.round((Number(item.size_bytes)||0)/1024);
    return '<div class="report-item"><div><strong>'+safe(item.name)+'</strong><small>'+(modified?'<time datetime="'+safe(modified)+'">'+safe(displayDate)+'</time>':'Date unavailable')+' · '+size+' KB</small></div><span class="report-links"><a href="'+safe(href)+'" aria-label="Open report: '+safe(item.name)+'">Open report</a>'+downloads+'</span></div>';
  }).join("");
  el("reports-page").textContent="Showing "+(start+1)+"-"+Math.min(start+REPORTS_PER_PAGE,reportItems.length)+" of "+reportItems.length+" reports";
  el("reports-newer").disabled=reportPage===0;
  el("reports-older").disabled=reportPage>=totalPages-1;
}

function renderReports(items){reportItems=Array.isArray(items)?items:[];reportPage=0;renderReportPage();}

function showUnavailable(){
  setTime("as-of","");el("generated-at").textContent="Snapshot time unavailable";
  el("series-count").textContent="—";el("provider-count").textContent="—";el("vintage-methods").textContent="—";
  el("regime-name").textContent="Not available";
  el("regime-description").textContent="The published macro state could not be loaded.";
  el("composite-cards").innerHTML='<div class="empty">Composite readings are unavailable because the published snapshot could not be loaded.</div>';
  el("history-chart").innerHTML='<div class="empty">Historical composites are unavailable because the published snapshot could not be loaded.</div>';
  el("history-basis").textContent="History basis unavailable.";
  el("history-chart-description").textContent="Historical composite chart unavailable.";
  el("history-table-head").innerHTML='<tr><th scope="col">Observation date</th></tr>';
  el("history-table-body").innerHTML='<tr><td class="empty">Historical data is unavailable.</td></tr>';
  el("chart-legend").textContent="";
  el("changes-body").innerHTML='<tr><td colspan="5" class="empty">Indicator changes are unavailable because the published snapshot could not be loaded.</td></tr>';
  el("alerts-list").innerHTML='<div class="empty">Alert status is unavailable because the published snapshot could not be loaded.</div>';
  el("source-grid").innerHTML='<div class="empty">Provider status is unavailable because the published snapshot could not be loaded.</div>';
  el("report-history").innerHTML='<div class="empty">The report archive could not be loaded. The latest report link may still be available.</div>';
  el("report-pagination").hidden=true;
  el("footer-version").textContent="Snapshot metadata unavailable";
  el("run-status").textContent="Snapshot unavailable. Published data could not be loaded.";
}

async function load(){
  setDashboardBusy(true);
  try{
    const data=await Promise.all([
      getJson("./data/macro_state.json"),getJson("./data/composites_history.json"),
      getJson("./data/provider_health.json"),getJson("./data/manifest.json"),
      getJson("./reports/index.json")
    ]);
    const state=data[0],history=data[1],health=data[2],manifest=data[3],reports=data[4];
    el("run-status").textContent="Snapshot published";
    setTime("as-of",state.as_of||"");
    setTime("generated-at",state.generated_at||"","Generated ");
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
    showUnavailable();
  }finally{
    setDashboardBusy(false);
  }
}

function setupCurrentSection(){
  if(!("IntersectionObserver" in window))return;
  const links=Array.from(document.querySelectorAll('.topbar nav a[href^="#"]'));
  const observer=new IntersectionObserver(function(entries){
    const visible=entries.filter(function(entry){return entry.isIntersecting;}).sort(function(a,b){return b.intersectionRatio-a.intersectionRatio;});
    if(!visible.length)return;
    links.forEach(function(link){
      if(link.getAttribute("href")==="#"+visible[0].target.id)link.setAttribute("aria-current","location");
      else link.removeAttribute("aria-current");
    });
  },{rootMargin:"-18% 0px -72% 0px",threshold:[0,.25,.5]});
  ["overview","history","indicators","sources","reports"].forEach(function(id){const target=el(id);if(target)observer.observe(target);});
}

document.addEventListener("DOMContentLoaded",function(){
  el("reports-newer").addEventListener("click",function(){reportPage=Math.max(0,reportPage-1);renderReportPage();});
  el("reports-older").addEventListener("click",function(){reportPage+=1;renderReportPage();});
  setupCurrentSection();
  load();
});
