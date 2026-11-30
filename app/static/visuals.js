'use strict';
const visualColors=['#00cc88','#197e65','#4b9bdf','#aa8be8','#e6ae46','#ea7963','#547c90'];
const compactMoney=(v,digits=1)=>v==null?'Unknown':new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',notation:'compact',maximumFractionDigits:digits}).format(v);
const exactMoney=v=>v==null?'Unknown':new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:2}).format(v);
const compactNumber=v=>new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:1}).format(v||0);
function chartVisual(c){
 const rows=(c.rows||[]).filter(r=>Number.isFinite(Number(r.value))&&r.value>=0),total=rows.reduce((s,r)=>s+Number(r.value),0),max=Math.max(1,...rows.map(r=>Number(r.value)));
 const format=v=>c.unit==='USD'?compactMoney(v):Number(v).toLocaleString();
 let graphic='';
 if(c.type==='donut'){
  let offset=0;const size=440,ring=2*Math.PI*70;
  graphic=`<div class="viz-donut"><svg viewBox="0 0 200 200" role="img" aria-label="${esc(c.title)}"><circle cx="100" cy="100" r="70" fill="none" stroke="#e7efeb" stroke-width="25"/>${rows.map((r,i)=>{const length=total?r.value/total*ring:0;const arc=`<circle cx="100" cy="100" r="70" fill="none" stroke="${r.color||visualColors[i%visualColors.length]}" stroke-width="25" stroke-dasharray="${length} ${ring-length}" stroke-dashoffset="${-offset}" transform="rotate(-90 100 100)"><title>${esc(r.label)}: ${format(r.value)}</title></circle>`;offset+=length;return arc}).join('')}<text x="100" y="101" text-anchor="middle" class="viz-total">${esc(format(total))}</text><text x="100" y="121" text-anchor="middle" class="viz-caption">${c.unit==='USD'?'USD':'records'}</text></svg><div class="viz-legend">${rows.map((r,i)=>`<div><i class="viz-color-${i%7}"></i><span>${esc(r.label)}</span><b>${format(r.value)}</b></div>`).join('')}</div></div>`;
 }else graphic=`<div class="viz-bars">${rows.map((r,i)=>`<div class="viz-bar-row"><span title="${esc(r.label)}">${esc(cut(r.label,48))}</span><div><svg width="100%" height="14" role="img" aria-label="${esc(r.label)}: ${esc(format(r.value))}"><rect width="${Math.max(r.value?1:0,r.value/max*100)}%" height="14" rx="7" fill="${r.color||visualColors[i%visualColors.length]}"/></svg></div><b>${format(r.value)}</b></div>`).join('')}</div>`;
 return `<section class="viz-card"><h2>${esc(c.title)}</h2>${rows.length?graphic:'<div class="viz-empty"><strong>Awaiting evidence</strong><span>Unknown values remain open.</span></div>'}${c.note?`<p class="helper">${esc(c.note)}</p>`:''}</section>`;
}
function valueCards(v){return `<div class="viz-value-cards"><div><span>Values captured</span><strong>${v.known}<small> / ${v.known+v.unknown}</small></strong></div><div><span>Gross annual value</span><strong data-metric="gacv" title="${exactMoney(v.totals.gacv)}">${compactMoney(v.totals.gacv,2)}</strong><small class="exact-total" data-exact="gacv">${exactMoney(v.totals.gacv)}</small><small>Includes labeled estimates</small></div><div><span>CARR</span><strong data-metric="carr" title="${exactMoney(v.totals.carr)}">${compactMoney(v.totals.carr,2)}</strong><small class="exact-total" data-exact="carr">${exactMoney(v.totals.carr)}</small><small>${v.carr_counts?.estimated||0} estimated at 70% · ${v.carr_counts?.manual||0} manual</small></div><div><span>Shared or excluded</span><strong>${v.excluded}</strong><small>Not summed in portfolio totals</small></div></div>`}
function funnelVisual(data){
 const names=['Lead','Discovery','Qualified','Demo / Evaluation','Proposal','Negotiation','Won'],counts=data.stages;
 return `<div class="opportunity-visual"><section class="viz-card funnel-card"><div class="viz-card-head"><h2>Pursuit funnel</h2>${button('visual-stage','All stages','text-button','data-stage=""')}</div><div class="stage-funnel">${names.map((s,i)=>`<button type="button" data-action="visual-stage" data-stage="${esc(s)}" aria-pressed="${state.stage===s}" class="funnel-step funnel-${i}"><span>${esc(s==='Won'?'Closed Won':s)}</span><strong>${counts[s]||0}</strong></button>`).join('')}</div><div class="funnel-other">${Object.entries(counts).filter(([s])=>!names.includes(s)).map(([s,n])=>button('visual-stage',`${esc(s)} <b>${n}</b>`,'chip '+(state.stage===s?'active':''),`data-stage="${esc(s)}" aria-pressed="${state.stage===s}"`)).join('')}</div><p class="viz-footnote">Select a stage to see its deals. Counts show current stages, not conversion rates.</p></section><div>${valueCards(data.values)}${chartVisual({title:'Value coverage',type:'donut',rows:[{label:'Value recorded',value:data.values.known,color:'#00cc88'},{label:'Value to confirm',value:data.values.unknown,color:'#dce8e2'}]})}</div></div>`;
}
let visualRequest=0;
async function renderVisualLead(page,refresh=false){
 if(($('#view-visuals')&&!refresh)||state.page!==page)return;
 const request=++visualRequest;
 const main=$('#main'),headingNode=main.querySelector('.page-heading');if(!headingNode)return;
 const v=await api('visuals');if(request!==visualRequest||state.page!==page||!document.contains(headingNode))return;
 let html='';
 if(page==='opportunities')html=funnelVisual(v.opportunities)+valuedDealsVisual(v.opportunities.valued_deals||[]);
 else if(page==='settings')html=`<section class="viz-card connection-path"><div><span class="connection-icon">✉</span><h2>Local Outlook</h2><small>Cached email evidence</small></div><b>→</b><div><img src="static/brand/KMZA-favicon-1.svg" alt="Kamiwaza"><h2>Federal CRM</h2><small>Persistent local workspace</small></div><b>⇄</b><div><span class="connection-icon">✧</span><h2>Local model</h2><small>${esc(state.config.model||'Not configured')}</small></div></section>`;
 else if(page==='outlook'){
  const s=await api('outlook/status'),cpu=s.state.resources?.cpu_percent;
  html=`<div class="viz-grid">${chartVisual({title:'Email processing',type:'donut',rows:Object.entries(s.counts).map(([label,value],i)=>({label,value,color:visualColors[i%7]}))})}<section class="viz-card"><h2>Processing preference</h2><div class="resource-mode"><strong>${esc(s.settings.mode)}</strong><span>${esc(s.settings.resource_profile)} resource use</span></div><div class="resource-meter"><svg width="100%" height="14"><rect width="${Math.min(100,Math.max(0,cpu||0))}%" height="14" fill="#00cc88"/></svg></div><p>${cpu==null?'CPU sample pending':`${cpu}% laptop CPU`} · ${s.settings.cpu_threshold}% wait threshold</p><div class="processing-flow"><span>Read</span><b>→</b><span>Propose</span><b>→</b><span>You review</span></div></section></div>`;
 }else{
  const charts=page==='reports'?v.overview:page==='overview'?v.overview:v[page]||[];
  html=`<div class="viz-grid">${charts.map(chartVisual).join('')}</div>`;
  if(page==='overview')html=valueCards(v.opportunities.values)+html;
 }
 if(request!==visualRequest||state.page!==page||!document.contains(headingNode))return;
 const existing=$('#view-visuals');if(existing&&!refresh)return;
 const node=document.createElement('div');node.id='view-visuals';node.innerHTML=html;
 if(['overview','opportunities'].includes(page))node.insertAdjacentHTML('afterbegin',`<div class="live-update-bar"><span id="live-update-status" role="status">Live updates every 10 seconds</span>${button('refresh-live','Refresh now','text-button')}</div>`);
 if(existing)existing.replaceWith(node);else headingNode.after(node);
 // Keep operation explanations available without making them the first screen.
 if(page==='outlook'&&!refresh)for(const panel of main.querySelectorAll('.panel')){if(panel.querySelector('h2')?.textContent==='Local processing controls'){const body=panel.querySelector('.panel-body'),details=document.createElement('details');details.className='visual-details';details.innerHTML='<summary>How local processing works</summary>';body.before(details);details.append(body)}}
}
function dealValue(r){const f=r._financial||r;if(f.gacv!=null&&f.gacv!=='')return {amount:f.gacv,label:'GACV / year',basis:r.gacv_basis||'Basis needed'};if(f.value!=null&&f.value!=='')return {amount:f.value,high:f.value_high,label:(f.value_period||r.value_period||'Unknown')==='Annual'?'Annual value':'Opportunity value',basis:r.value_basis||'Basis needed'};if(f.reported_carr!=null)return {amount:f.reported_carr,label:'Reported CARR',basis:'Source reported'};return {amount:null,label:'Value to confirm',basis:''}}
function dealValueMarkup(r){const v=dealValue(r),f=r._financial||r;return `<div class="deal-value"><strong>${compactMoney(v.amount)}${v.high!=null?' to '+compactMoney(v.high):''}</strong><small>${esc(v.label)}${v.basis?' · '+esc(v.basis):''}</small>${f.gacv==null&&f.value!=null?'<small>Annual GACV not set</small>':''}${f.carr!=null?`<small class="carr-detail">CARR <b>${compactMoney(f.carr,2)}</b> · ${f.carr_is_estimate?'Estimated at 70%':'Manual'}</small>`:''}</div>`}
document.addEventListener('click',async e=>{const b=e.target.closest('[data-action="visual-stage"]');if(!b)return;state.stage=b.dataset.stage;state.offset=0;const select=$('#stage-filter');if(select)select.value=state.stage;for(const x of document.querySelectorAll('[data-action="visual-stage"]')){x.setAttribute('aria-pressed',String(x.dataset.stage===state.stage));x.classList.toggle('active',x.dataset.stage===state.stage)}await loadRows().catch(e=>toast(e.message));$('#record-results')?.scrollIntoView({behavior:'smooth',block:'start'})});

function valuedDealsVisual(rows){return rows.length?`<section class="viz-card valued-deals"><h2>Recorded deal values</h2><div class="deal-value-grid">${rows.map(r=>`<button class="deal-value-tile" data-record="${esc(r.id)}" data-kind="opportunities"><span>${esc(r.initiative)}</span>${dealValueMarkup(r)}<small>${esc(r._stage==='Won'?'Closed Won':r._stage)}${r.value_rollup&&r.value_rollup!=='Include'?' · Excluded from totals':''}</small></button>`).join('')}</div></section>`:''}

let liveTimer,liveBusy=false,liveRevision=null,livePending=false;
function liveStatus(text){const el=$('#live-update-status');if(el)el.textContent=text}
async function refreshLiveData(force=false){
 if(liveBusy||document.hidden||$('#workspace').hidden)return;
 liveBusy=true;
 try{
  const current=await api('revision');
  if(force||liveRevision===null||current.revision!==liveRevision)livePending=true;
  liveRevision=current.revision;
  if(livePending){
   if(document.querySelector('dialog[open]')){liveStatus('Updates waiting until the editor closes');return}
   const page=state.page;
   if(page==='overview')await overview();else{await refreshDashboard();if(state.page!==page)return;if(['opportunities','contacts','actions','sources'].includes(page))await loadRows()}
   if(state.page!==page)return;
   await renderVisualLead(page,true);
   livePending=false;
  }
  liveStatus('Live · checked '+new Date().toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit',second:'2-digit'}));
 }catch(e){liveStatus('Refresh unavailable. Retrying automatically.')}finally{liveBusy=false}
}
function startLiveUpdates(){clearInterval(liveTimer);liveRevision=null;livePending=true;refreshLiveData();liveTimer=setInterval(()=>refreshLiveData(),10000)}
window.addEventListener('focus',()=>refreshLiveData(true));
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshLiveData(true)});
document.addEventListener('close',()=>{if(livePending)refreshLiveData()},true);
document.addEventListener('click',e=>{if(e.target.closest('[data-action="refresh-live"]'))refreshLiveData(true)});
