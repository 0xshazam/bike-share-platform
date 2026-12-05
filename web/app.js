/* Same-origin browser client. All mission data comes from the Python JSON API. */
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (v, digits=0) => v === null || v === undefined ? "—" : Number(v).toLocaleString("en-US", {maximumFractionDigits:digits});
const compact = (v) => Number(v).toLocaleString("en-US", {notation:"compact",maximumFractionDigits:1});
const dateOnly = (v) => v ? String(v).slice(0,10) : "waiting for data";
const age = (v) => {
  if (!v) return "Not collected yet";
  const seconds = Math.max(0, Math.floor((Date.now()-Date.parse(v))/1000));
  if (seconds < 60) return seconds + "s ago";
  if (seconds < 3600) return Math.floor(seconds/60) + "m ago";
  return Math.floor(seconds/3600) + "h ago";
};
const colors = {EMPTY:"#d89a46",FULL:"#4b8da9",OK:"#279b89",STALE:"#a5b5bc",OFFLINE:"#637883",UNKNOWN:"#cdd7db",UNAVAILABLE:"#a489af"};
const stateClass = {EMPTY:"warn",FULL:"blue",OK:"good",STALE:"neutral",OFFLINE:"neutral",UNKNOWN:"neutral",UNAVAILABLE:"warn"};
const stateBadge = (s) => '<span class="badge '+(stateClass[s] || "neutral")+'">'+esc(s)+'</span>';
let actionToken = "", currentView = "overview", latestStatus = null, viewRequest = null, statusBusy = false, searchTimer;
let liveState="", liveSearch="", livePage=0;
const nyNow = () => new Date(new Date().toLocaleString("en-US",{timeZone:"America/New_York"}));
let selectedDay=nyNow().getDay(), selectedHour=nyNow().getHours();
let lastFinished = null, toastTimer;

const views = {
 overview:["THE OPERATIONS PICTURE","A clearer view of every ride.","Live stations, historical demand, and the data behind your decisions.","Overview"],
 live:["MISSION 01 · LIVE OPERATIONS","Which stations need attention?","Fresh observations, available bikes and docks, and observed time in state.","Live station board"],
 demand:["MISSION 02 · HISTORICAL PATTERNS","Understand when people ride.","Explore departures, busy routes, and rain comparisons in the loaded sample.","Demand & weather"],
 loss:["MISSION 03 · HEURISTIC ESTIMATE","Where availability limits demand.","Estimate unmet departures during trusted observed empty intervals today.","Lost-trip estimate"],
 usage:["MISSION 04 · LOADED HISTORY","See the shape of ridership.","Trip totals, electric-bike share, and rider mix for the data we have loaded.","Usage over time"],
 architecture:["THE PLATFORM, EXPLAINED","One platform. A clear data path.","How the browser, Python backend, and PostgreSQL work together.","How it works"],
 monitoring:["PLATFORM ENGINEERING","Know when the pipeline needs you.","Application availability, data freshness, worker failures, and quality signals.","Platform health"]
};

function toast(message) {
  $("toast").textContent=message; $("toast").hidden=false;
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>$("toast").hidden=true,6500);
}
async function api(path, options={}) {
  const response=await fetch(path,{...options,cache:"no-store"});
  const data=await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed");
  return data;
}
async function action(name) {
  if (!actionToken) return toast("The application is connecting. Please wait.");
  try {
    const data=await api("/api/actions",{method:"POST",headers:{"Content-Type":"application/json","X-Action-Token":actionToken},body:JSON.stringify({action:name})});
    toast(data.message); await refreshStatus(); setTimeout(()=>loadView(),1300);
  } catch (error) { toast(error.message); }
}
function kpi(label,value,note,accent=false) {
 return '<article class="kpi '+(accent?"accent":"")+'"><div class="kpi-label">'+esc(label)+'</div><div class="kpi-value">'+value+'</div><div class="kpi-note">'+esc(note)+'</div></article>';
}
function coverage(h) {
 if (!h || !h.accepted) return '<div class="notice"><strong>History is preparing</strong><span>Live results are available independently.</span></div>';
 const label=h.complete?"Archive loaded":"Sample dataset";
 return '<div class="notice"><strong>'+label+'</strong><span>'+fmt(h.parts_loaded)+' / '+fmt(h.parts_available)+' CSV parts · '+esc(dateOnly(h.period.starts))+' to '+esc(dateOnly(h.period.ends))+' · interpret historical KPIs within this coverage.</span></div>';
}
function empty(message) { return '<div class="empty-panel"><h2>No results yet</h2><p>'+esc(message)+'</p></div>'; }
function panel(title,description,body,extra="") {
 return '<section class="panel"><div class="panel-head"><div><h2>'+title+'</h2><p>'+description+'</p></div>'+extra+'</div>'+body+'</section>';
}
function table(headers, rows, label="No rows for this selection.") {
 return '<div class="table-wrap"><table><thead><tr>'+headers.map(h=>'<th>'+h+'</th>').join("")+'</tr></thead><tbody>'+
   (rows.length?rows.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join("")+'</tr>').join(""):'<tr><td colspan="'+headers.length+'" class="muted">'+esc(label)+'</td></tr>')+'</tbody></table></div>';
}
function rankList(items,labelKey,valueKey,suffix="") {
 const max=Math.max(1,...items.map(x=>Number(x[valueKey])||0));
 return '<div class="rank-list">'+items.map(x=>'<div class="rank-row"><div class="rank-label"><span title="'+esc(x[labelKey])+'">'+esc(x[labelKey])+'</span><strong>'+fmt(x[valueKey],1)+esc(suffix)+'</strong></div><div class="track"><span style="width:'+(Number(x[valueKey])/max*100)+'%"></span></div></div>').join("")+'</div>';
}
function barChart(values,labels,caption) {
 const max=Math.max(1,...values.map(Number)); const n=values.length;
 const step=650/Math.max(n,1), width=Math.min(40,step*.65);
 let svg='<svg viewBox="0 0 720 210" role="img" aria-label="'+esc(caption)+'">';
 for(let i=0;i<=3;i++) {
   const y=20+i*50;
   svg+='<line x1="49" x2="706" y1="'+y+'" y2="'+y+'" stroke="#e8eef0"/><text x="39" y="'+(y+4)+'" text-anchor="end">'+compact(max*(3-i)/3)+'</text>';
 }
 values.forEach((v,i)=>{
   const h=Number(v)/max*150,x=53+i*step+(step-width)/2;
   svg+='<rect x="'+x+'" y="'+(170-h)+'" width="'+width+'" height="'+Math.max(0,h)+'" rx="3" fill="'+(n<12?"#1c9388":"#63b5aa")+'"><title>'+esc(labels[i])+': '+fmt(v)+'</title></rect>';
   if(n<=12 || i%3===0) svg+='<text x="'+(x+width/2)+'" y="195" text-anchor="middle">'+esc(labels[i])+'</text>';
 });
 return '<div class="chart-wrap">'+svg+'</svg></div>';
}
function overview(d) {
 const counts=Object.fromEntries(d.states.map(s=>[s.state,Number(s.count)]));
 const total=Number(d.live.stations), attention=(counts.EMPTY||0)+(counts.FULL||0);
 const h=d.history, rejected=d.quarantine.reduce((s,r)=>s+Number(r.count),0);
 const distribution='<div class="stack-bar" aria-label="Station state distribution">'+Object.entries(counts).map(([s,n])=>'<span title="'+esc(s)+': '+n+'" style="width:'+(n/Math.max(1,total)*100)+'%;background:'+colors[s]+'"></span>').join("")+'</div><div class="legend-grid">'+Object.entries(counts).map(([s,n])=>'<div class="legend-item"><span><i class="dot" style="background:'+colors[s]+'"></i>'+esc(s)+'</span><strong>'+fmt(n)+'</strong></div>').join("")+'</div>';
 const status=d.sources.find(x=>x.feed_name==="station_status");
 const sources='<div class="source-row"><div class="source-icon">◎</div><div><strong>Live station API</strong><small>Last collected '+age(status?.last_collected)+'</small></div><span class="badge '+(status && Date.now()-Date.parse(status.last_collected)<180000?"good":"warn")+'">'+(status && Date.now()-Date.parse(status.last_collected)<180000?"Fresh":"Delayed")+'</span></div>'+
 '<div class="source-row"><div class="source-icon">▤</div><div><strong>Trip history · GCS</strong><small>'+fmt(h.parts_loaded)+' of '+fmt(h.parts_available)+' CSV parts loaded</small></div><span class="badge '+(h.complete?"good":"warn")+'">'+(h.complete?"Loaded":"Sample")+'</span></div>'+
 '<div class="source-row"><div class="source-icon">☁</div><div><strong>Hourly weather</strong><small>'+fmt(d.weather.hours)+' UTC-hour / product rows</small></div><span class="badge '+(d.weather.hours?"good":"neutral")+'">'+(d.weather.hours?"Loaded":"Waiting")+'</span></div>';
 const missions=[
 ["01","Live station board","Which stations are empty or full, and for how long have we observed them?","Live","good","live"],
 ["02","Demand & weather","When do riders leave, which routes are busy, and how do rainy hours compare?","Sample","warn","demand"],
 ["03","Lost-trip estimate","Rank estimated unmet departures using observed empty time and historical demand.","Estimate","blue","loss"],
 ["04","Usage over time","Explore loaded trips, electric-bike share, and member versus casual ridership.","Partial","warn","usage"]];
 return coverage(h)+'<div class="kpi-grid">'+kpi("Stations monitored",fmt(total),"NYC stations in the latest model",true)+kpi("Empty or full",fmt(attention),"Attention required · stale stations excluded")+kpi("Accepted historical trips",fmt(h.accepted),"From the loaded sample")+kpi("Live observations",fmt(d.observations),"Collected station states retained")+'</div>'+
 '<div class="two-col">'+panel("The station picture","Current operating states across the live board.",distribution,'<a class="button link" href="#live">View stations</a>')+
 panel("Three sources. One model.","Original inputs retained; results served from PostgreSQL.",sources)+'</div>'+
 '<div class="section-heading"><h2>Your operational missions</h2><p>Working results, with their scope made clear.</p></div>'+
 '<div class="mission-grid">'+missions.map(m=>'<article class="mission-card"><div class="mission-top"><span class="mission-number">MISSION '+m[0]+'</span><span class="badge '+m[4]+'">'+m[3]+'</span></div><h2>'+m[1]+'</h2><p>'+m[2]+'</p><a class="button link" href="#'+m[5]+'">Explore mission</a></article>').join("")+'</div>'+
 '<div class="quality-strip"><strong>'+fmt(rejected)+' trips quarantined</strong><span>'+d.quarantine.map(q=>esc(q.quarantine_reason.replaceAll("_"," "))+': '+fmt(q.count)).join(" · ")+' · rejected records remain available for review.</span></div>';
}
function live(d) {
 const options=["","EMPTY","FULL","OK","STALE","OFFLINE","UNKNOWN","UNAVAILABLE"];
 const toolbar='<div class="toolbar"><input id="live-search" type="search" value="'+esc(liveSearch)+'" placeholder="Find a station by name or code" aria-label="Search stations"><label>State <select id="live-state">'+options.map(s=>'<option value="'+s+'" '+(s===liveState?"selected":"")+'>'+(s||"All states")+'</option>').join("")+'</select></label></div>';
 const records=d.rows.map(r=>[
 '<span class="station-name">'+esc(r.station_name)+'<small class="station-code">'+esc(r.station_code)+'</small></span>',
 stateBadge(r.state),fmt(r.num_bikes_available),fmt(r.num_docks_available),
 r.minutes_in_state===null?'—':fmt(r.minutes_in_state,1)+' min',
 esc(age(r.fetched_at_utc)),esc(age(r.last_reported_utc))]);
 return '<div class="notice"><strong>Automatically updated</strong><span>Durations are observed lower bounds. Collection gaps over 3 minutes break continuity.</span></div>'+
 panel("Live station board","Fetched time and station report time are shown separately.",toolbar+table(["Station","State","Bikes","Free docks","Observed duration","Collected","Station reported"],records)+
 '<div class="table-footer"><span>'+fmt(d.total)+' matching stations · page '+(livePage+1)+'</span><div><button class="button secondary" id="prev-page" '+(livePage===0?"disabled":"")+'>Previous</button><button class="button secondary" id="next-page" '+((livePage+1)*50>=d.total?"disabled":"")+'>Next</button></div></div>');
}
function dayControls() {
 const days=["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"];
 return '<div class="toolbar"><label>Weekday <select id="demand-day">'+days.map((n,i)=>'<option value="'+i+'" '+(i===selectedDay?"selected":"")+'>'+n+'</option>').join("")+'</select></label><label>Hour <select id="demand-hour">'+Array.from({length:24},(_,i)=>'<option value="'+i+'" '+(i===selectedHour?"selected":"")+'>'+String(i).padStart(2,"0")+':00</option>').join("")+'</select></label><span class="muted">New York local time</span></div>';
}
function demand(d) {
 const byHour=Object.fromEntries(d.hourly.map(x=>[x.hour_of_day,x.count]));
 const rain=[false,true].map(r=>{
   const row=d.rain.find(x=>x.is_rain===r);
   return '<div class="rain-card"><h3>'+(r?"Rainy hours":"Dry hours")+'</h3><strong>'+fmt(row?.avg_trips_per_hour,1)+'</strong><p>trips / covered hour<br>'+fmt(row?.observed_hours ?? 0)+' matching weekday/hour observations</p></div>';
 }).join("");
 return coverage(d.history)+dayControls()+'<div class="two-col">'+
 panel("Recorded departures by hour","Total trips for the selected weekday in the loaded sample.",barChart(Array.from({length:24},(_,i)=>byHour[i]||0),Array.from({length:24},(_,i)=>String(i).padStart(2,"0")),"Recorded departures by hour"))+
 panel("Stations with the strongest baseline","Average departures at the selected weekday and hour. Includes zero-departure dates.",d.stations.length?rankList(d.stations,"station_name","avg_departures_per_hour"," / h"):'<p class="muted">No baseline is available for this selection.</p>')+'</div>'+
 '<div class="two-col">'+panel("Busiest recorded routes","Trips between station pairs in the loaded sample.",table(["Route","Trips","Avg. duration"],d.routes.map(r=>[esc(r.start_station_name)+'<br><span class="muted">to '+esc(r.end_station_name)+'</span>',fmt(r.total_trips),fmt(r.avg_duration_min,1)+' min'])))+
 panel("Rain comparison","Compare the same weekday and hour, with zero-trip weather-covered hours included.",'<div class="rain-grid">'+rain+'</div><div class="callout">This is an association, not a causal estimate. Weather represents one NYC coordinate; sample sizes and incomplete history matter.</div>')+'</div>';
}
function loss(d) {
 const s=d.summary;
 return coverage(d.history)+'<div class="notice"><strong>Heuristic, not measured lost rides</strong><span>April demand applied to today has a seasonal mismatch.</span></div>'+
 '<div class="kpi-grid">'+kpi("Estimated unmet departures",fmt(s.estimated,1),"Only intervals with an available baseline",true)+kpi("Observed empty minutes",fmt(s.empty_minutes,1),"Across usable intervals today")+kpi("Stations in observed intervals",fmt(s.stations),"Consecutive observations within 3 minutes")+kpi("Hours without a baseline",fmt(s.missing_baseline_hours),"Unknown demand stays unknown")+'</div>'+
 panel("Stations with the highest estimated loss","Ranked by historical expected departures during observed empty intervals.",table(["Station","Observed empty time","Estimated unmet departures","Hours without baseline"],d.rows.map(r=>['<span class="station-name">'+esc(r.station_name)+'<small class="station-code">'+esc(r.station_code)+'</small></span>',fmt(r.empty_minutes,1)+' min',fmt(r.estimated,1),fmt(r.missing_baseline_hours)]),"Waiting for consecutive usable observations and historical demand."))+
 '<div class="callout"><strong>Method:</strong> hourly departure baseline × observed empty minutes ÷ 60. Intervals are split at hour boundaries. No interval is invented after the final observation; stale reports and large gaps are excluded.</div>';
}
function usage(d) {
 const h=d.history,months=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
 const members=h.monthly.reduce((n,r)=>n+Number(r.member_trips),0),casual=h.monthly.reduce((n,r)=>n+Number(r.casual_trips),0);
 const p=h.accepted?members/h.accepted*100:0;
 const donut='<svg viewBox="0 0 150 150" role="img" aria-label="Member share '+fmt(p,1)+' percent"><circle cx="75" cy="75" r="57" fill="none" stroke="#d6e8e4" stroke-width="17"/><circle cx="75" cy="75" r="57" fill="none" stroke="#208f83" stroke-width="17" stroke-dasharray="'+(p/100*358.14)+' 358.14" transform="rotate(-90 75 75)"/><text x="75" y="73" text-anchor="middle" fill="#18343e" font-size="23" font-weight="600">'+fmt(p,1)+'%</text><text x="75" y="93" text-anchor="middle" fill="#6b838c" font-size="11">members</text></svg>';
 return coverage(h)+'<div class="kpi-grid">'+kpi("Loaded trips",fmt(h.accepted),"Accepted historical rides",true)+kpi("Electric-bike share",h.ebike_share===null?"—":fmt(h.ebike_share,1)+"%","Share of accepted loaded trips")+kpi("Months represented",fmt(h.monthly.length),"More complete months are needed for trends")+kpi("CSV parts loaded",fmt(h.parts_loaded)+" / "+fmt(h.parts_available),"Coverage is shown, not assumed")+'</div>'+
 '<div class="two-col">'+panel("Recorded trips by month","A partial month is a loaded total, not a full-month ridership estimate.",barChart(h.monthly.map(r=>r.total_trips),h.monthly.map(r=>months[r.month-1]+" "+r.year),"Loaded trips by month"))+
 panel("Who is riding?","Membership mix in the accepted loaded sample.",'<div class="metric-row"><div class="donut">'+donut+'</div><div class="mix-legend"><div>Members<strong>'+fmt(members)+'</strong></div><div>Casual riders<strong>'+fmt(casual)+'</strong></div></div></div>')+'</div>'+
 panel("Loaded monthly results","Monthly evolution and today-versus-usual are not yet established from this sample.",table(["Month","Trips","E-bike share","Classic bikes","Members","Casual"],h.monthly.map(r=>[months[r.month-1]+" "+r.year,fmt(r.total_trips),fmt(r.ebike_share_pct,1)+"%",fmt(r.classic_trips),fmt(r.member_trips),fmt(r.casual_trips)])));
}
function monitoring(d) {
 const db=d.database,c=d.counters;
 const statusClass={healthy:"good",paused:"neutral",initializing:"blue",warning:"warn",critical:"bad"};
 const duration=(s)=>s===null || s===undefined?"—":s<60?fmt(s)+" s":fmt(s/60,1)+" min";
 const signals=[["Original live archive",d.ages.archive,"180 s"],["Bronze live response",d.ages.bronze,"180 s"],["Silver live observations",d.ages.live,"180 s"],["Processed forecast",d.ages.forecast,"120 min"]];
 const alerts=d.alerts.map(a=>['<span class="badge '+({critical:"bad",warning:"warn",info:"blue"}[a.severity])+'">'+esc(a.severity)+'</span>','<strong>'+esc(a.title)+'</strong><br><span class="muted">'+esc(a.detail)+'</span>']);
 return '<div class="notice"><strong>Operational status</strong><span class="badge '+statusClass[d.status]+'">'+esc(d.status.toUpperCase())+'</span></div>'+
 '<div class="kpi-grid">'+kpi("PostgreSQL probe",db.up?"UP":"DOWN",db.schema_ready?"Schema is ready":"Schema is not ready",db.up)+kpi("Live model age",duration(d.ages.live),"Target: at most 3 minutes")+kpi("File-to-model lag",duration(d.loader_lag_seconds),"Target: at most 2 minutes")+kpi("Quarantine share",d.quarantine_percent===null?"—":fmt(d.quarantine_percent,2)+"%","Review above 1% of processed trips")+'</div>'+
 '<div class="two-col">'+panel("Freshness, not just uptime","A working webpage does not guarantee fresh source data.",table(["Signal","Age","Target"],signals.map(a=>[a[0],duration(a[1]),a[2]])))+panel("Current alerts","Evaluated automatically from timestamps and process state.",d.alerts.length?table(["Severity","What needs attention"],alerts):'<div class="callout"><strong>No active alerts.</strong><br>Database access, collection and freshness are within the configured thresholds.</div>')+'</div>'+
 '<div class="two-col">'+panel("Worker events","Counters reset when the app container restarts.",table(["Event","Count"],[["Completed batch jobs",fmt(c.jobs_completed||0)],["Failed batch jobs",fmt(c.jobs_failed||0)],["Live refresh failures",fmt(c.live_refresh_failures||0)],["Collector starts",fmt(c.collector_starts||0)]])+'<p class="fine-print">App uptime: '+duration(d.uptime_seconds)+'. Intentional pauses are distinguished from an unexpectedly stopped collector.</p>')+
 panel("Delivery and observability","Small, explainable tools for the platform.",'<p class="architecture-copy">CI tests against PostgreSQL and builds the image. The Docker Hub release workflow runs those checks before publishing a commit-tagged image to <strong>iamyasser/bike-share-platform</strong>.</p><a class="code-line" href="/metrics" target="_blank" rel="noopener">GET /metrics — Prometheus text format</a><p class="fine-print">Liveness: /api/health · database readiness: /api/ready. A Prometheus/Grafana server is not bundled.</p>')+'</div>'+
 '<div class="callout">Quarantine includes analytical exclusions: a high share is a review signal, not proof of corrupted data. Alerts stay in this dashboard. External notifications and remote deployment are not configured.</div>';
}

function architecture() {
 return panel("From browser interaction to a database answer","One local address, two Docker services, three data layers.",
 '<div class="architecture-flow"><div class="flow-card"><b>Browser</b><p>HTML builds the page. CSS styles it. JavaScript requests JSON and updates the visible numbers automatically.</p></div><div class="flow-card"><b>Python backend</b><p>Serves the frontend, validates controls, runs background jobs, and executes fixed read-only queries for mission results.</p></div><div class="flow-card"><b>PostgreSQL</b><p>Bronze stores source records. Silver cleans and links them. Gold views expose operational answers.</p></div><div class="flow-card"><b>Data sources</b><p>GBFS live station feeds, GCS historical trips, and Open-Meteo weather. Original files remain in data/raw/.</p></div></div>'+
 '<p class="architecture-copy">For example, the live board calls the API below. The backend queries <strong>gold.mart_live_board</strong>, serializes the result to JSON, and the browser renders the table. Database credentials stay on the server.</p><a class="code-line" href="/api/live" target="_blank" rel="noopener">GET /api/live</a>'+
 '<div class="callout"><strong>Automatic updates:</strong> the browser checks pipeline status every 5 seconds and visible mission data every 15 seconds. The collector respects the source TTL; live database refresh runs about every 60 seconds. Auto-updating the page does not guarantee that a station has sent a fresh report.</div>')+
 '<div class="section-heading"><h2>What each mission demonstrates</h2></div>'+
 '<div class="two-col">'+panel("Infrastructure · Yasser","Explain execution, persistence, credentials and recovery.",'<p class="architecture-copy">Docker Compose starts PostgreSQL and the app. The app initializes the schema and starts live and batch workers. The data bind mount preserves original files; the pgdata volume preserves database records. Transactions, a file ledger and checkpoints make replay safe. The GCS key is mounted read-only.</p>')+
 panel("Data model · Yassine","Explain grains, joins, time handling and analytical assumptions.",'<p class="architecture-copy">Station short_name links live UUIDs to trip station codes. UTC timestamps preserve instants; NYC local hours support analysis. Quarantine retains rejected records. Historical demand and lost-trip estimates must be interpreted within the displayed coverage.</p>')+'</div>';
}

function render(html) {
 const active=document.activeElement, focus=active?.id, selection=active?.selectionStart;
 $("content").innerHTML=html; $("content").setAttribute("aria-busy","false");
 if(focus && $(focus)) { $(focus).focus({preventScroll:true}); if(typeof selection==="number" && $(focus).setSelectionRange) $(focus).setSelectionRange(selection,selection); }
}
async function loadView(replace=false) {
 if(currentView==="architecture") {render(architecture());$("data-error").hidden=true;return;}
 if(viewRequest && !replace) return;
 if(viewRequest) viewRequest.abort();
 const request=new AbortController();
 viewRequest=request;
 const requested=currentView;
 const endpoints={overview:"/api/overview",live:"/api/live?state="+encodeURIComponent(liveState)+"&q="+encodeURIComponent(liveSearch)+"&page="+livePage,demand:"/api/demand?day="+selectedDay+"&hour="+selectedHour,loss:"/api/loss",usage:"/api/usage",monitoring:"/api/monitoring"};
 $("content").setAttribute("aria-busy","true");
 try {
   const data=await api(endpoints[currentView],{signal:request.signal});
   if(requested!==currentView)return;
   render(({overview,live,demand,loss,usage,monitoring}[currentView])(data));
   $("data-error").hidden=true;
 } catch(error) {
   if(error.name==="AbortError")return;
   $("data-error").textContent=error.message; $("data-error").hidden=false;
   $("content").setAttribute("aria-busy","false");
 } finally {
   if(viewRequest===request) viewRequest=null;
 }
}
function navigate() {
 const candidate=location.hash.slice(1) || "overview";
 currentView=views[candidate]?candidate:"overview";
 const v=views[currentView];
 $("eyebrow").textContent=v[0];$("page-title").textContent=v[1];$("page-subtitle").textContent=v[2];$("breadcrumb").textContent="Workspace / "+v[3];
 document.querySelectorAll("nav a").forEach(a=>{const active=a.dataset.view===currentView;a.classList.toggle("active",active);if(active)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current");});
 $("content").innerHTML='<div class="loading-panel"><span class="spinner"></span><p>Loading this mission from PostgreSQL…</p></div>';
 loadView(true);
}
function renderStatus(s) {
 actionToken=s.action_token; latestStatus=s;
 $("connection").textContent="App connected";$("connection").classList.add("online");
 const indicator=$("live-indicator");
 indicator.textContent=s.collector_running?"Live · auto updates":s.collector_enabled?"Collector starting":"Live paused";
 indicator.className="badge "+(s.collector_running?"good pulse":"warn");
 $("toggle-live").textContent=s.collector_enabled?"Pause live":"Start live";
 $("toggle-live").disabled=false;$("refresh-now").disabled=!s.database_ready || s.live_refreshing;
 const busy=Boolean(s.job || s.queued);
 document.querySelectorAll(".batch-action").forEach(b=>b.disabled=busy || (!s.database_ready && b.dataset.action!=="bootstrap"));
 $("pipeline-status").textContent=s.job?({bootstrap:"Initializing",weather:"Refreshing weather",sample:"Loading sample","full-month":"Loading full month"}[s.job.action] || "Working"):(s.phase==="ready"?"Ready":s.phase==="attention"?"Needs attention":"Starting");
 $("pipeline-status").className="badge "+(s.job?"blue":s.phase==="ready"?"good":s.phase==="attention"?"bad":"neutral");
 $("pipeline-steps").innerHTML=Object.entries(s.steps).map(([name,step])=>'<div class="pipeline-step '+esc(step.state)+'"><b>'+esc(name[0].toUpperCase()+name.slice(1))+' · '+esc(step.state)+'</b><span>'+esc(step.detail)+'</span></div>').join("");
 const log=$("activity-log"), nearBottom=log.scrollHeight-log.scrollTop-log.clientHeight<40;
 log.textContent=s.logs.map(l=>l.at.slice(11,19)+" UTC · "+l.source+" · "+l.message).join("\n") || "Waiting for activity…";
 if(nearBottom)log.scrollTop=log.scrollHeight;
 if(s.phase==="attention")$("pipeline-panel").open=true;
 if(s.last_job?.finished_at && s.last_job.finished_at!==lastFinished) {lastFinished=s.last_job.finished_at;loadView();}
}
async function refreshStatus() {
 if(statusBusy)return;statusBusy=true;
 try {renderStatus(await api("/api/status"));}
 catch(error){$("connection").textContent="Reconnecting";$("connection").classList.remove("online");}
 finally{statusBusy=false;}
}
document.addEventListener("click",event=>{
 const button=event.target.closest("[data-action]");
 if(button)action(button.dataset.action);
 if(event.target.closest("#prev-page")){livePage=Math.max(0,livePage-1);loadView(true);}
 if(event.target.closest("#next-page")){livePage++;loadView(true);}
});
document.addEventListener("change",event=>{
 if(event.target.id==="live-state"){liveState=event.target.value;livePage=0;loadView(true);}
 if(event.target.id==="demand-day"){selectedDay=Number(event.target.value);loadView(true);}
 if(event.target.id==="demand-hour"){selectedHour=Number(event.target.value);loadView(true);}
});
document.addEventListener("input",event=>{
 if(event.target.id==="live-search"){liveSearch=event.target.value;livePage=0;clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadView(true),350);}
});
$("toggle-live").addEventListener("click",()=>action(latestStatus?.collector_enabled?"stop-live":"start-live"));
$("refresh-now").addEventListener("click",()=>action("refresh-live"));
window.addEventListener("hashchange",navigate);
function clock(){ $("ny-clock").textContent=new Intl.DateTimeFormat("en-US",{timeZone:"America/New_York",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(new Date()); }
clock();setInterval(clock,1000);
navigate();refreshStatus();
setInterval(refreshStatus,5000);
setInterval(()=>{if(document.visibilityState==="visible" && document.activeElement?.id!=="live-search")loadView();},15000);
