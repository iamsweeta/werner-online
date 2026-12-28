const $ = (id) => document.getElementById(id);
const numeric = (v) => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
const escapeHtml = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (v, unit='₽') => numeric(v) ? `${new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2}).format(Number(v))} ${unit}` : '—';
const fmtMoney = (v) => numeric(v) ? `${new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2}).format(Number(v))} ₽` : '—';
const cleanText = (v) => String(v ?? '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
const truncate = (v, n=150) => { const t=cleanText(v); return t.length>n ? `${t.slice(0,n-1)}…` : t; };

const state = {
  workspace:'route',
  options:null, comparison:null, matrix:null, busy:false, bulkActive:false,
  compareSeq:0, compareController:null, optionsSeq:0, optionsController:null,
  refreshingRoutes:new Set(), refreshedRoutes:new Set(),
  companiesInitialized:false, refreshLocked:false, calculationCompanies:new Set(), hiddenGraphCompanies:new Set(), graphScope:'small', unitMode:'tariff', liveOnly:false, includeImports:true
};

function toast(message){ const n=$('toast'); n.textContent=message; n.classList.add('visible'); clearTimeout(window.__toast); window.__toast=setTimeout(()=>n.classList.remove('visible'),3600); }
function showConnectionError(error){
  const panel=$('connectionWarning');if(!panel)return;
  const auth=error?.status===401;
  $('connectionWarningTitle').textContent=auth?'Нужно войти на сайт':'Не удалось загрузить данные';
  $('connectionWarningText').textContent=auth?'На сервере включён пароль. Нажмите «Войти», затем повторите загрузку.':(error?.message||'Проверьте соединение и повторите загрузку.');
  $('connectionLogin').hidden=!auth;panel.hidden=false;
}
function clearConnectionError(){if($('connectionWarning'))$('connectionWarning').hidden=true;}
let apiCooldownUntil=0;
function rateLimitError(wait){const e=new Error(`Сервер ограничил частоту запросов. Следующая попытка через ${Math.ceil(wait/1000)} сек. Сохранённые цены не удалены.`);e.status=429;e.retryAfterMs=wait;return e;}
function retryDelay(error,failures=1){return Math.max(error?.retryAfterMs||0,apiCooldownUntil-Date.now(),Math.min(120000,5000*2**Math.min(Math.max(0,failures-1),5)));}
function transientServerError(error){return !error.status||[408,425,429,500,502,503,504].includes(error.status);}
async function getJSON(url, options={}){
  if(apiCooldownUntil>Date.now())throw rateLimitError(apiCooldownUntil-Date.now());
  const controller=new AbortController();
  const cancel=()=>controller.abort();
  options.signal?.addEventListener('abort',cancel,{once:true});
  if(options.signal?.aborted)cancel();
  let timedOut=false;
  const timer=setTimeout(()=>{timedOut=true;cancel();},options.timeout||20000);
  try{
    const r=await fetch(url,{...options,signal:controller.signal,cache:'no-store'});
    const d=await r.json().catch(()=>({}));
    if(r.status===429){
      const retry=r.headers?.get?.('Retry-After');
      const wait=retry&&/^\d+(?:\.\d+)?$/.test(retry.trim())?Number(retry)*1000:retry?Date.parse(retry)-Date.now():60000;
      const delay=Number.isFinite(wait)&&wait>0?Math.max(1000,wait):60000;
      apiCooldownUntil=Math.max(apiCooldownUntil,Date.now()+delay);
      throw rateLimitError(delay);
    }
    if(!r.ok){const error=new Error(r.status===401?'На сайте включён вход по паролю.':typeof d.detail==='string'?d.detail:(d.error||`Сервер не смог выполнить запрос (HTTP ${r.status}). Повторите загрузку.`));error.status=r.status;if(r.status===401)showConnectionError(error);throw error;}
    return d;
  }catch(error){
    if(timedOut){const failure=new Error('Сервер не ответил вовремя. Повторите загрузку; сохранённые данные не удаляются.');failure.code='request_timeout';throw failure;}
    throw error;
  }finally{clearTimeout(timer);options.signal?.removeEventListener('abort',cancel);}
}
function setBusy(v){ state.busy=v; document.body.classList.toggle('loading',v); $('compareButton').textContent=v?'Считаем…':'Сравнить'; }
function queryString(){ return new URLSearchParams({origin:$('originSelect').value,destination:$('destinationSelect').value,profile:$('profileSelect').value,companies:[...state.calculationCompanies].join(','),view:state.unitMode,live_only:state.liveOnly?'true':'false',include_imports:state.includeImports?'true':'false'}).toString(); }
function setRefreshRouteLock(locked, origin='', destination=''){
  state.refreshLocked=!!locked;
  document.querySelectorAll('#calculationCompanySelector input').forEach(el=>el.disabled=!!locked);
  syncRetryButtons();
  const ids=['destinationSelect','originSelect','profileSelect','swapRouteButton','selectAllCompaniesButton','clearCompaniesButton'];
  ids.forEach(id=>{const el=$(id); if(el) el.disabled=!!locked;});
  const btn=$('collectButton');
  if(btn){ btn.disabled=!!locked||state.bulkActive; btn.textContent=state.bulkActive?'Идёт общий сбор':locked?'Обновляю…':'Обновить онлайн';btn.title=locked?`Обновляется ${origin} → ${destination}`:'Получить новые цены с сайтов компаний'; }
}
function rateProfile(profile){return !profile?.is_minimum_profile && Number(profile?.weight_kg)>=100;}
function activeUnit(profile){ return rateProfile(profile)?'₽/кг':'₽'; }
function calculatedWeightRate(item,profile){return rateProfile(profile)&&item?.rate_basis==='calculated_intercity_total_divided_by_weight'&&numeric(item?.calculated_rate_per_kg);}
function exactViewValue(item, profile){
  if(item?.price_is_minimum)return null;
  const value=rateProfile(profile)?(item?.city_service?item?.city_rate_per_kg:(item?.published_rate_per_kg??(calculatedWeightRate(item,profile)?item.calculated_rate_per_kg:null))):item?.comparison_value;
  return numeric(value)&&Number(value)>0?Number(value):null;
}
function updateUnitLabels(){
  const ps=$('profileSelect'),profiles=state.options?.profiles||[];
  if(ps && profiles.length){const selected=ps.value;ps.innerHTML=profiles.map(p=>`<option value="${escapeHtml(p.id)}">${escapeHtml(p.description)} · ${escapeHtml(activeUnit(p))}</option>`).join('');if(profiles.some(p=>p.id===selected))ps.value=selected;}
}
function rerenderUnitMode(){ updateUnitLabels(); if(state.comparison) renderComparison(state.comparison); if(state.matrix){ renderMatrix(state.matrix); renderTariffGraph(state.matrix); } }


async function loadOptions(origin='Москва',destination=$('destinationSelect').value){
  const seq=++state.optionsSeq;
  if(state.optionsController) state.optionsController.abort();
  const controller=new AbortController(); state.optionsController=controller;
  let d;
  try{ d=await getJSON(`/api/options?${new URLSearchParams({origin,catalog:$('extendedRoutesToggle')?.checked?'all':'main',include_status:'false',...(destination?{destination}:{})})}`,{signal:controller.signal}); }
  catch(e){ if(e?.name==='AbortError') return false; throw e; }
  if(seq!==state.optionsSeq) return false;
  state.options=d;
  if($('extendedRoutesToggle'))$('extendedRoutesToggle').checked=d.catalog==='all';
  const valid=new Set(d.companies.map(x=>x.id));
  if(!state.companiesInitialized){d.companies.forEach(x=>state.calculationCompanies.add(x.id));state.companiesInitialized=true;}
  state.calculationCompanies=new Set([...state.calculationCompanies].filter(x=>valid.has(x)));
  $('originSelect').innerHTML=d.origins.map(x=>`<option>${escapeHtml(x)}</option>`).join(''); $('originSelect').value=d.selected_origin||origin;
  $('destinationSelect').innerHTML=d.destinations.map(x=>`<option>${escapeHtml(x)}</option>`).join(''); $('destinationSelect').value=d.selected_destination||d.paired_destination||d.destinations[0]; $('destinationSelect').disabled=state.refreshLocked;
  const oldP=$('profileSelect').value||'w100'; $('profileSelect').innerHTML=d.profiles.map(p=>`<option value="${escapeHtml(p.id)}">${escapeHtml(p.description)} · ${escapeHtml(p.tariff_type||'Тариф')} · ${escapeHtml(p.unit||'')}</option>`).join(''); $('profileSelect').value=d.profiles.some(p=>p.id===oldP)?oldP:'w100';
  renderCompanySelector(); renderIntegrations(d.integration_status); updateUnitLabels();
  if(document.querySelector('.sources-card')?.open)loadIntegrationStatus().catch(showConnectionError);
  return true;
}

async function loadIntegrationStatus(){
  if(state.workspace==='city')return loadCityComparison();
  if(!state.options)return;
  const seq=state.optionsSeq;
  const params=new URLSearchParams({origin:$('originSelect').value,destination:$('destinationSelect').value,catalog:$('extendedRoutesToggle')?.checked?'all':'main'});
  const data=await getJSON('/api/options?'+params);
  if(seq!==state.optionsSeq)return;
  state.options.integrations=data.integrations||[];state.options.integration_status=data.integration_status||{};
  renderIntegrations(state.options.integration_status);
}

function renderCompanySelector(){
  const host=$('calculationCompanySelector');
  host.innerHTML=(state.options?.companies||[]).map(c=>`<label class="company-option ${state.calculationCompanies.has(c.id)?'active':''}"><input type="checkbox" ${state.refreshLocked?'disabled':''} value="${escapeHtml(c.id)}" ${state.calculationCompanies.has(c.id)?'checked':''}><span>${escapeHtml(c.label)}</span></label>`).join('');
  host.querySelectorAll('input').forEach(input=>input.addEventListener('change',()=>{ if(input.checked) state.calculationCompanies.add(input.value); else state.calculationCompanies.delete(input.value); renderCompanySelector(); renderIntegrations(state.options?.integration_status||{}); if(state.workspace==='city')loadCityComparison(); }));
  $('calculationSelectionMessage').textContent=`${state.calculationCompanies.size} из ${(state.options?.companies||[]).length}`;
}
function setAllCompanies(on){ state.calculationCompanies.clear(); if(on)(state.options?.companies||[]).forEach(c=>state.calculationCompanies.add(c.id)); renderCompanySelector(); renderIntegrations(state.options?.integration_status||{}); if(state.workspace==='city')loadCityComparison(); }

function visiblePrice(item){return !state.liveOnly || item?.online || (state.includeImports && item?.uploaded);}
function statusLabel(item){
  if(item?.manual)return 'Введено вручную';
  if(item?.uploaded)return item.document_selected?'Выбранный файл':'Файл пользователя';
  if(item?.online) return item?.price_is_minimum?'Обновлено · цена «от»':'Обновлено · LIVE';
  if(item?.refresh_status==='unavailable' && item?.status!=='ok') return 'Прайс маршрута не опубликован';
  const failed=item?.refresh_status==='failed';
  if(item?.price_is_minimum) return failed?'Не обновилось · сохранённая цена «от»':'Сохранённая цена «от»';
  if(item?.status==='ok') return item?.refresh_status==='running'?'Обновляется · прежняя цена':failed||item?.latest_availability||item?.refresh_status==='partial'?'Не обновилось · прежняя цена':'Сохранённая цена';
  if(item?.status==='document_unavailable'||item?.status==='unavailable') return failed?'Не загрузилось · сохранённой цены нет':'Нет подтверждённой строки';
  return item?.status||'Нет данных';
}
function errorBlock(info, raw=''){
  if(!info&&!raw)return '';
  const title=info?.summary||'Ошибка загрузки';
  const hint=info?.hint||'Откройте источник или повторите загрузку.';
  return `<div class="error-help"><strong>${escapeHtml(title)}</strong><span>${escapeHtml(hint)}</span><details><summary>Технические подробности</summary><pre>${escapeHtml(info?.technical||raw)}</pre></details></div>`;
}
function syncRetryButtons(){
  document.querySelectorAll('[data-retry-company]').forEach(btn=>{btn.disabled=state.refreshLocked;});
  const retry=$('retryFailedButton');
  if(retry){
    retry.disabled=state.refreshLocked;
    retry.hidden=state.refreshLocked||!(state.comparison?.items||[]).some(x=>['failed','partial'].includes(x.refresh_status)&&state.calculationCompanies.has(x.company));
  }
}
function sourceBlock(item){
  const url=item?.source_url; const note=truncate(item?.message||item?.formula||'',180);
  const hasData=numeric(item?.comparison_value)||(item?.price_is_minimum&&numeric(item?.price));
  const mode=item?.manual?'ВВЕДЕНО ВРУЧНУЮ':item?.uploaded?'ФАЙЛ ПОЛЬЗОВАТЕЛЯ':item?.online?'LIVE':(hasData?'СОХРАНЁННАЯ ЦЕНА':(item?.refresh_status==='failed'?'ОШИБКА ЗАГРУЗКИ':'НЕ ЗАГРУЖЕНО'));
  const file=item?.source_file?`<a href="${escapeHtml(item.source_download_url||(item.uploaded?'/api/import-file/':'/api/source-file/')+encodeURIComponent(item.source_file))}" target="_blank" rel="noopener">${item.uploaded?escapeHtml(item.original_filename||'Загруженный документ'):'Скачанный прайс'}</a>`:'';
  const taxes=item?.tax_basis?`<span>${escapeHtml(item.tax_basis)}</span>`:'';
  const basis=item?.calculation_basis?`<span>${escapeHtml(item.calculation_basis)}</span>`:'';
  const error=item?.refresh_error?errorBlock(item.error_info,item.refresh_error):'';
  const documentDate=item?.uploaded?`<span>Дата в документе: ${escapeHtml(item.document_date||'не распознана')}</span>`:'';
  const time=item?.captured_at?` · ${escapeHtml(new Date(item.captured_at).toLocaleString('ru-RU'))}`:'';
  const transport=item?.origin_terminal?` · Терминал отправления: ${escapeHtml(item.origin_terminal)}`:'';
  return `<div class="source-block"><strong>${escapeHtml(item?.source_type||'Источник')}</strong><span><b>${escapeHtml(mode)}</b>${time}${transport}${note?` · ${escapeHtml(note)}`:''}</span>${url?`<a href="${escapeHtml(url)}" target="_blank" rel="noopener">Открыть источник</a>`:''}${file}${documentDate}${taxes}${basis}${error}</div>`;
}

function graphColor(index){ const light=['#007565','#896000','#3457c4','#ab326f','#067699','#7046bd','#248443','#af5317','#816900','#007e88','#1e795d','#8750a7','#b23f43','#336db0','#567a09','#865baa','#b63c72','#157b73','#996327','#515ba3','#4c596a']; const palette=document.documentElement.dataset.theme==='dark'?['#46F0D2','#FBE2B4','#8BA4FF','#F59AC8','#7DD3FC','#C4B5FD','#86EFAC','#FDBA74','#FDE047','#67E8F9','#A7F3D0','#D8B4FE','#FCA5A5','#93C5FD','#BEF264','#E9D5FF','#F9A8D4','#99F6E4','#FED7AA','#C7D2FE','#E5E7EB']:light; return palette[index % palette.length]; }
function graphSegments(points){
  const segments=[]; let current=[];
  points.forEach(p=>{ if(p){ current.push(p); } else if(current.length){ segments.push(current); current=[]; } });
  if(current.length) segments.push(current);
  return segments;
}
function updateGraphUnitLabels(){
  const perKg=state.graphScope==='large';
  if(state.workspace==='city'){
    const leg=$('cityService').value==='pickup'?'Забор':'Доставка';
    $('graphDescription').textContent=perKg?leg+' · цена, ₽/кг':leg+' · за отправку, ₽';
    $('graphExplainer').textContent='До 50 кг показана цена услуги целиком. От 100 кг — эта сумма, делённая на вес груза. Перевозку между городами и дополнительные услуги считают отдельно.';return;
  }
  $('graphDescription').textContent=perKg?'Цена за килограмм, ₽/кг':'Стоимость отправки, ₽';
  $('graphExplainer').textContent='Нажмите на компанию в легенде, чтобы скрыть или вернуть линию.';
}
function graphDimensions(host){
  const width=Math.max(200,Math.floor(host.clientWidth||Math.min(1000,window.innerWidth-56)));
  const compact=width<520;
  return {width,height:compact?250:360,compact};
}
function graphWeightLabel(weight){return weight>=1000?`${new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(weight/1000)} т`:`${weight} кг`;}
function renderTariffGraph(data){
  const host=$('rateChart');
  const legend=$('graphLegend');
  if(!host || !legend) return;
  updateGraphUnitLabels();
  const graphUnit=state.graphScope==='large'?'₽/кг':'₽';
  const scope=state.graphScope||'small';
  $('heavyRangeControls').hidden=false;
  let rows=(data?.profiles||[]).filter(r=>!r.profile?.is_minimum_profile);
  const [minWeight,maxWeight]=weightWindow();
  rows=rows.filter(r=>Number(r.profile?.weight_kg)>0&&Number(r.profile.weight_kg)>=minWeight&&Number(r.profile.weight_kg)<=maxWeight);
  const companies=(state.options?.companies||[]).filter(c=>state.calculationCompanies.has(c.id));
  if(!rows.length || !companies.length){ host.innerHTML='<div class="empty">Нет данных для выбранного масштаба графика.</div>'; legend.innerHTML=''; return; }
  const series=companies.map((company,idx)=>{
    const values=rows.map(row=>{
      const item=(row.items||[]).find(x=>x.company===company.id);
      return item && visiblePrice(item) ? exactViewValue(item,row.profile) : null;
    });
    return {company,...company,color:graphColor(idx),values,count:values.filter(numeric).length};
  });
  legend.innerHTML=series.map(s=>`<button type="button" class="graph-legend-item ${s.count?'':'no-data'} ${state.hiddenGraphCompanies.has(s.id)?'hidden-series':''}" data-company="${escapeHtml(s.id)}" ${s.count?'':'disabled'}><i style="--series-color:${s.color}"></i><span>${escapeHtml(s.label)}</span>${s.count?'':'<small>нет цен</small>'}</button>`).join('');
  legend.querySelectorAll('button:not([disabled])').forEach(btn=>btn.addEventListener('click',()=>{ const id=btn.dataset.company; if(state.hiddenGraphCompanies.has(id)) state.hiddenGraphCompanies.delete(id); else state.hiddenGraphCompanies.add(id); renderTariffGraph(data); }));

  const visible=series.filter(s=>s.count && !state.hiddenGraphCompanies.has(s.id));
  if($('graphCompaniesCount'))$('graphCompaniesCount').textContent=`${visible.length} из ${series.length}`;
  const allValues=visible.flatMap(s=>s.values.filter(numeric));
  if(!allValues.length){ host.innerHTML=`<div class="empty">${series.some(s=>s.count)?'Все линии скрыты. Нажмите на компанию в легенде, чтобы вернуть её на график.':'Нет подтверждённых точек для выбранного масштаба и фильтра свежести.'}</div>`; return; }
  const {width,height,compact}=graphDimensions(host);
  const m={left:compact?53:72,right:24,top:26,bottom:38}; const plotW=width-m.left-m.right; const plotH=height-m.top-m.bottom;
  const rawMax=Math.max(...allValues); const rawMin=Math.min(...allValues);
  const step=rawMax>100000?20000:rawMax>50000?10000:rawMax>10000?2000:rawMax>2000?500:rawMax>500?100:20;
  const yMax=Math.max(step,Math.ceil(rawMax/step)*step);
  const yMin=0;
  const x=(i)=>m.left+(rows.length===1?plotW/2:(i/(rows.length-1))*plotW);
  const y=(v)=>m.top+plotH-((Number(v)-yMin)/(yMax-yMin))*plotH;
  const grid=[]; const ticks=5;
  for(let i=0;i<=ticks;i++){
    const value=yMin+(yMax-yMin)*(i/ticks); const yy=y(value);
    grid.push(`<line x1="${m.left}" x2="${width-m.right}" y1="${yy}" y2="${yy}" class="graph-grid-line"/><text x="${m.left-12}" y="${yy+4}" text-anchor="end" class="graph-y-label">${escapeHtml(new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1,notation:compact?'compact':'standard'}).format(value))}</text>`);
  }
  const selectedId=state.comparison?.profile_id; const selectedIndex=rows.findIndex(r=>r.profile?.id===selectedId);
  const marker=selectedIndex>=0?`<rect x="${Math.max(m.left,x(selectedIndex)-22)}" y="${m.top}" width="44" height="${plotH}" class="graph-selected-band"/><line x1="${x(selectedIndex)}" x2="${x(selectedIndex)}" y1="${m.top}" y2="${m.top+plotH}" class="graph-selected-line"/>`:'';
  // Reduce only tick labels; all confirmed price points stay on the chart.
  const labelCount=Math.min(rows.length,Math.max(2,Math.floor(plotW/70)+1));
  const labelIndexes=new Set(Array.from({length:labelCount},(_,i)=>Math.round(i*(rows.length-1)/Math.max(1,labelCount-1))));
  const xLabels=rows.map((row,i)=>labelIndexes.has(i)?`<text x="${x(i)}" y="${m.top+plotH+23}" class="graph-x-label" text-anchor="${i===0?'start':i===rows.length-1?'end':'middle'}">${escapeHtml(graphWeightLabel(Number(row.profile.weight_kg)))}</text>`:'').join('');
  const paths=[];
  visible.forEach(s=>{
    const points=s.values.map((v,i)=>numeric(v)?{x:x(i),y:y(v),v:Number(v),label:rows[i].profile?.range_weight}:null);
    graphSegments(points).forEach(seg=>{ if(seg.length>=2){ const d=seg.map((p,i)=>`${i?'L':'M'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' '); paths.push(`<path d="${d}" class="graph-series-line" style="--series-color:${s.color}"/>`); } });
    points.filter(Boolean).forEach(p=>paths.push(`<circle cx="${p.x}" cy="${p.y}" r="4" class="graph-series-point" style="--series-color:${s.color}"><title>${escapeHtml(s.label)} · ${escapeHtml(p.label)} · ${escapeHtml(fmt(p.v,graphUnit))}</title></circle>`));
  });
  const scopeText=`${minWeight}–${maxWeight} кг · ${graphUnit}`;
  host.innerHTML=`<div class="graph-scroll"><svg class="tariff-graph" viewBox="0 0 ${width} ${height}" width="100%" height="${height}" role="img" aria-label="График тарифов: ${scopeText}"><text x="${m.left}" y="15" class="graph-axis-title">${graphUnit}</text>${marker}${grid.join('')}<line x1="${m.left}" x2="${width-m.right}" y1="${m.top+plotH}" y2="${m.top+plotH}" class="graph-axis"/>${paths.join('')}${xLabels}</svg></div><details class="graph-note"><summary>Данные диаграммы</summary><p>Масштаб: ${scopeText}. Минимум по видимым точкам ${fmt(rawMin,graphUnit)}, максимум ${fmt(rawMax,graphUnit)}. Строка «МИН» и цены «от» не строятся. </p></details>`;
}
function renderComparison(data){
  state.comparison=data;
  const savedTimes=(data.items||[]).map(i=>i.captured_at).filter(t=>t&&Number.isFinite(Date.parse(t))).sort((a,b)=>Date.parse(b)-Date.parse(a));
  $('updatedAt').textContent=savedTimes.length?'Сохранено · '+new Date(savedTimes[0]).toLocaleString('ru-RU'):'Цены ещё не загружены';
  $('updatedAt').title='Последние успешные данные сохраняются без срока удаления. Нажмите «Обновить онлайн», когда нужны новые цены.';
  const selectedProfile=(state.options?.profiles||[]).find(p=>p.id===data.profile_id)||{}; const unit=activeUnit(selectedProfile); $('summaryTitle').textContent=`${data.range_weight} · ${selectedProfile.tariff_type||'Тариф'} · ${unit}`;
  $('summaryRoute').textContent=data.city?`${data.city} · ${data.city_services_equal?'Доставка по городу':data.service==='delivery'?'Доставка':'Забор'}`:`${data.origin} → ${data.destination}`;
  const items=data.items||[];
  const selected=items.length;
  const visibleItems=items.filter(visiblePrice);
  const exact=visibleItems.filter(x=>numeric(exactViewValue(x,selectedProfile))&&!x.price_is_minimum).length;
  const lower=visibleItems.filter(x=>x.price_is_minimum&&numeric(x.price)).length;
  const online=Number(data.online_count ?? items.filter(x=>x.online&&(numeric(x.comparison_value)||(x.price_is_minimum&&numeric(x.price)))).length);
  const onlineExact=items.filter(x=>x.online&&numeric(exactViewValue(x,selectedProfile))&&!x.price_is_minimum).length;
  const onlineLower=Number(data.online_lower_bound_count ?? items.filter(x=>x.online&&x.price_is_minimum&&numeric(x.price)).length);
  const missing=Math.max(0,selected-exact-lower);
  $('selectedCount').textContent=String(selected);
  $('exactCount').textContent=String(exact);
  if($('onlineCount')) $('onlineCount').textContent=String(online); if($('onlineExactCount')) $('onlineExactCount').textContent=String(onlineExact); if($('onlineLowerCount')) $('onlineLowerCount').textContent=String(onlineLower);
  $('lowerCount').textContent=String(lower);
  $('missingCount').textContent=String(missing);
  if($('importedCount'))$('importedCount').textContent=visibleItems.filter(x=>x.uploaded).length;
  $('missingLabel').textContent=state.liveOnly?(state.includeImports?'нет LIVE / файла':'нет LIVE'):'нет строки';
  $('valueHeader').textContent=unit;
  $('comparisonTable').innerHTML=items.map(item=>{
    const hiddenByFreshness=!visiblePrice(item);
    const exactValue=hiddenByFreshness?null:exactViewValue(item,selectedProfile);
    let value=item.availability==='on_request'?'по запросу':hiddenByFreshness?(numeric(item.price)?'скрыто — не LIVE':'нет данных'):(numeric(exactValue)?fmt(exactValue,unit):(item.display_text||'нет данных'));
    let lowerNote='';
    if(!hiddenByFreshness&&!numeric(exactValue)&&item.price_is_minimum&&numeric(item.price)){
      value=activeUnit(selectedProfile)==='₽/кг'?'нет точной ставки':(item.display_text||'нет данных');
      lowerNote=`<div class="lower-note">от ${fmtMoney(item.price)}${activeUnit(selectedProfile)==='₽/кг'?' · цена «от» не переводится в ₽/кг без точной весовой строки':''}</div>`;
    }
    if(!hiddenByFreshness&&!numeric(exactValue)&&numeric(item.comparison_value)&&activeUnit(selectedProfile)==='₽/кг'){value='нет ставки';lowerNote=`<div class="lower-note">Источник даёт сумму отправки: ${fmtMoney(item.comparison_value)}. Добавьте прайс со ставкой за кг.</div>`;}
    return `<tr><td class="company-cell"><strong>${escapeHtml(item.company_label)}</strong></td><td class="value-cell"><button type="button" class="cell-price" data-edit-price="${escapeHtml(item.company)}" data-price-profile="${escapeHtml(selectedProfile.id)}" aria-label="Изменить цену: ${escapeHtml(item.company_label)}">${value}<span aria-hidden="true" class="edit-mark">✎</span></button>${lowerNote}</td><td><span class="status-pill">${escapeHtml(hiddenByFreshness?(item.uploaded?'Файл скрыт фильтром':(numeric(item.price)||numeric(item.comparison_value))?'LAST GOOD скрыт':'нет LIVE'):statusLabel(item))}</span></td><td>${sourceBlock(item)}${['failed','partial'].includes(item.refresh_status)?`<button type="button" class="text-button" data-retry-company="${escapeHtml(item.company)}" ${state.refreshLocked?'disabled':''}>Повторить загрузку</button>`:''}</td></tr>`;
  }).join('')||'<tr><td colspan="4" class="empty">Нет данных.</td></tr>';
  $('comparisonTable').querySelectorAll('[data-retry-company]').forEach(btn=>btn.addEventListener('click',()=>refreshRouteSources(true,[btn.dataset.retryCompany])));
  syncRetryButtons();
}

function renderMatrix(data){
  document.querySelectorAll('#comparisonTable tr').forEach(row=>[...row.children].forEach((td,i)=>td.dataset.label=['Компания','Стоимость','Статус','Источник'][i]||''));
  state.matrix=data; const companies=(state.options?.companies||[]).filter(c=>state.calculationCompanies.has(c.id));
  $('matrixHead').innerHTML=`<tr><th>Диапазон</th><th>Тип тарифа</th><th>Ед.</th>${companies.map(c=>`<th>${escapeHtml(c.label)}</th>`).join('')}</tr>`;
  $('matrixBody').innerHTML=(data.profiles||[]).map(row=>{
    const by=Object.fromEntries((row.items||[]).map(x=>[x.company,x]));
    const rowUnit=activeUnit(row.profile);
    const cells=companies.map(c=>{ const item=by[c.id]||{}; const hiddenByFreshness=!visiblePrice(item); let text=item.availability==='on_request'?'по запросу':hiddenByFreshness?(numeric(item.price)?'—':'нет данных'):(item.display_text||'нет данных'); let cls='empty-cell'; const v=hiddenByFreshness?null:exactViewValue(item,row.profile); if(numeric(v)){ text=fmt(v,rowUnit); cls='value-matrix'; } else if(!hiddenByFreshness&&item.price_is_minimum&&numeric(item.price)){ text=rowUnit==='₽/кг'?'— (от '+fmtMoney(item.price)+')':`от ${fmtMoney(item.price)}`; cls='lower-cell'; } if(!hiddenByFreshness&&!numeric(v)&&numeric(item.comparison_value)&&rowUnit==='₽/кг')text='нет ставки'; return `<td class="${cls} ${item.manual?'manual-cell':''}" title="${escapeHtml([statusLabel(item),item.captured_at?new Date(item.captured_at).toLocaleString('ru-RU'):'',cleanText(item.message||'')].filter(Boolean).join(' · '))}"><button type="button" class="cell-price" data-edit-price="${escapeHtml(c.id)}" data-price-profile="${escapeHtml(row.profile.id)}" aria-label="Изменить цену: ${escapeHtml(c.label)}, ${escapeHtml(row.profile.range_weight)}">${escapeHtml(text)}<span aria-hidden="true" class="edit-mark">✎</span></button>${item.manual?'<small class="manual-tag">вручную</small>':''}</td>`; }).join('');
    return `<tr class="shipment-row"><td class="range-cell"><strong>${escapeHtml(row.profile.range_weight)}</strong></td><td class="type-cell">${escapeHtml(row.profile.is_minimum_profile?'Минимум':rateProfile(row.profile)?(data.city?'Расчёт на 1 кг':'Ставка за кг'):'За отправку')}</td><td class="unit-cell">${escapeHtml(rowUnit)}</td>${cells}</tr>`;
  }).join('');
  renderMobileMatrix(companies);
}

function renderMobileMatrix(companies=(state.options?.companies||[]).filter(c=>state.calculationCompanies.has(c.id))){
  const select=$('mobileCompanySelect');if(!select)return;
  const previous=select.value;
  select.innerHTML=companies.map(c=>`<option value="${escapeHtml(c.id)}">${escapeHtml(c.label)}</option>`).join('');
  const hasPrice=c=>(state.matrix?.profiles||[]).some(r=>(r.items||[]).some(x=>x.company===c.id&&visiblePrice(x)&&numeric(x.comparison_value)));
  select.value=companies.some(c=>c.id===previous)?previous:(companies.find(hasPrice)||companies[0])?.id||'';
  const index=companies.findIndex(c=>c.id===select.value);
  // Reuse rendered cells so the mobile view has identical units, provenance and
  // manual-edit actions to the full comparison table.
  $('mobileMatrixBody').innerHTML=[...$('matrixBody').rows].map(row=>{
    const cell=row.cells[index+3];if(!cell||index<0)return '';
    return `<tr><th scope="row">${escapeHtml(row.cells[0].textContent)}</th>${cell.outerHTML}</tr>`;
  }).join('');
  $('mobileMatrixNote').textContent=companies.length?'Цены выбранной компании · нажмите на ячейку для редактирования.':'Выберите компании для сравнения.';
}
$('mobileCompanySelect')?.addEventListener('change',()=>renderMobileMatrix());
$('mobileAllCompanies')?.addEventListener('click',()=>{
  const button=$('mobileAllCompanies'),card=button.closest('.matrix-card');
  const all=card.classList.toggle('mobile-show-all');button.setAttribute('aria-pressed',String(all));
  button.textContent=all?'По одной компании':'Все компании';
  $('mobileMatrixNote').textContent=all?'Прокрутите таблицу вправо, чтобы сравнить все компании.':'Цены выбранной компании · нажмите на ячейку для редактирования.';
});

function renderIntegrations(statuses){
  const items=(state.options?.integrations||[]).filter(x=>state.calculationCompanies.has(x.id));
  $('integrationGrid').innerHTML=items.map(item=>{
    const rows=Number(item.evidence_rows||item.embedded_rows||0); const liveRows=Number(item.collected_rows||0); const updated=item.last_collected_at?new Date(item.last_collected_at).toLocaleString('ru-RU'):'ещё не было';
    const rs=String(item.refresh_status||'not_run'); const stateLabel=rs==='success'?(liveRows?'Обновлено':'Сохранённые цены'):rs==='partial'?'Обновлено частично':rs==='failed'?'Не обновилось':rs==='running'?'Обновляется':rs==='unavailable'?'Источник недоступен':'Ещё не обновляли';
    const err=Array.isArray(item.collection_errors)&&item.collection_errors.length?errorBlock(item.error_info,item.collection_errors[0]):'';
    return `<article class="integration-item"><div class="integration-top"><strong>${escapeHtml(item.label)}</strong><span>${escapeHtml(stateLabel)}</span></div><p>${escapeHtml(item.method||'')}</p><small>Подтверждённых строк: ${rows} · LIVE сейчас: ${liveRows} · последний успех: ${escapeHtml(updated)}</small>${item.source_url?`<a href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener">Официальный источник</a>`:''}${err}</article>`;
  }).join('');
}

async function compare(){
  if(state.workspace==='city')return loadCityComparison();
  if(state.workspace!=='route')return;
  if(!state.calculationCompanies.size){toast('Выберите хотя бы одну компанию');return;}
  const origin=$('originSelect').value;
  const destination=$('destinationSelect').value;
  const profile=$('profileSelect').value;
  const companies=[...state.calculationCompanies];
  const requestKey=JSON.stringify([origin,destination,profile,companies]);
  if(state.compareRequestKey===requestKey && state.comparePromise)return state.comparePromise;
  state.compareRequestKey=requestKey;
  const seq=++state.compareSeq;
  if(state.compareController) state.compareController.abort();
  const controller=new AbortController(); state.compareController=controller;
  setBusy(true);
  const task=(async()=>{
  try{
    const q=new URLSearchParams({origin,destination,profile,companies:companies.join(',')}).toString();
    const mq=new URLSearchParams({origin,destination,companies:companies.join(',')}).toString();
    let cmp,matrix;
    if(state.options?.route_view){
      const view=await getJSON(`/api/route-view?${q}`,{signal:controller.signal});
      cmp=view.comparison;matrix=view.matrix;
    }else{
      [cmp,matrix]=await Promise.all([
        getJSON(`/api/compare?${q}`,{signal:controller.signal}),
        getJSON(`/api/profile-matrix?${mq}`,{signal:controller.signal})
      ]);
    }
    if(seq!==state.compareSeq) return;
    if(state.workspace!=='route'||$('originSelect').value!==origin || $('destinationSelect').value!==destination || $('profileSelect').value!==profile) return;
    if(cmp.origin!==origin||cmp.destination!==destination||(matrix.origin&&matrix.origin!==origin)||(matrix.destination&&matrix.destination!==destination))throw Error('Получены цены другого маршрута. Повторите выбор.');
    renderComparison(cmp); renderMatrix(matrix); renderTariffGraph(matrix);$('exportButton').disabled=false;
    clearConnectionError();
    const documentKey=JSON.stringify([origin,destination]);
    if(typeof refreshRouteDocuments==='function' && (state.documentRouteKey!==documentKey || $('routeLibraryDetails')?.open)){
      state.documentRouteKey=documentKey;refreshRouteDocuments(origin,destination);
    }
  }catch(e){
    if(e?.name!=='AbortError' && seq===state.compareSeq){showConnectionError(e);toast(e.message||'Ошибка расчёта');}
  }finally{
    if(seq===state.compareSeq){setBusy(false);state.comparePromise=null;state.compareRequestKey=null;}
  }
  })();
  state.comparePromise=task;
  return task;
}
function renderJob(job){
  state.lastJob=job;
  if($('routeStopButton')){$('routeStopButton').hidden=!['queued','running'].includes(job.status);$('routeStopButton').disabled=!!job.stop_requested;}
  const results=job.results||[];
  const retry=$('retryFailedButton');
  retry.hidden=!results.some(r=>!r.ok)||['running','queued'].includes(job.status);
  syncRetryButtons();
  const total=(job.requested_companies||[]).length;
  const done=Number(job.completed_companies??results.length);
  $('liveAuditTitle').textContent=`${job.origin} → ${job.destination}: ${job.status==='done'?'проверка завершена':job.status==='error'?'ошибка проверки':job.status==='paused'?'остановлено':'загрузка'} · ${done}/${total} компаний`;
  $('liveAuditText').textContent=job.status==='done'
    ?`Обновлено: ${job.success_count||0}. Ошибок: ${job.failed_count||0}. Нет опубликованного прайса маршрута: ${job.unavailable_count||0}. Неполных таблиц: ${job.partial_count||0}. Прайсы и открытые API заполняют доступные веса; остальные калькуляторы — выбранный вес. Подробности по каждой компании ниже.`
    :job.stop_requested||job.status==='paused'?job.message:'Полученные прайсы появляются сразу. Можно закрыть страницу и вернуться — загрузка продолжится на сервере.';
  $('companyProgress').innerHTML=(job.requested_companies||[]).map(c=>{
    const result=results.find(x=>x.company===c);
    return `<div class="company-progress-row"><strong>${escapeHtml(c)}</strong><span>${result?(result.ok?`Получено диапазонов: ${result.rows}`:(result.error_info?.summary||'Ошибка загрузки')):'Ожидание ответа'}</span>${result&&!result.ok?errorBlock(result.error_info,result.message):''}</div>`;
  }).join('');
}
async function monitorJob(job){
  const origin=job.origin,destination=job.destination,key=`${origin}|${destination}`;
  state.refreshingRoutes.add(key);setRefreshRouteLock(true,origin,destination);
  let revision=-1,errors=0;
  try{
    while(true){
      let d;
      try{d=await getJSON(`/api/collect-status?origin=${encodeURIComponent(origin)}&destination=${encodeURIComponent(destination)}`);errors=0;}
      catch(e){
        errors++;$('liveAuditText').textContent='Связь с приложением прервана. Повторяю проверку состояния…';
        if(errors>=5)throw e;
        await new Promise(resolve=>setTimeout(resolve,3000));continue;
      }
      renderJob(d);
      const next=Number(d.progress_revision||0);
      if(next!==revision||d.status==='done'||d.status==='error'){
        revision=next;
        if($('originSelect').value===origin && $('destinationSelect').value===destination)await compare();
      }
      if(!['queued','running'].includes(d.status))break;
      await new Promise(resolve=>setTimeout(resolve,2000));
    }
  }catch(e){$('liveAuditText').textContent=`Не удалось получить состояние: ${e.message}. При восстановлении связи проверка возобновится.`;}
  finally{state.refreshingRoutes.delete(key);setRefreshRouteLock(false);}
}
async function refreshRouteSources(force=false,onlyCompanies=null){
  if(state.workspace==='city')return refreshCity(onlyCompanies);
  if(state.bulkActive||state.refreshingRoutes.size||!state.calculationCompanies.size)return;
  const origin=$('originSelect').value,destination=$('destinationSelect').value;
  setRefreshRouteLock(true,origin,destination);
  try{
    const d=await getJSON('/api/collect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({companies:onlyCompanies||[...state.calculationCompanies],origin,destination,profile:$('profileSelect').value,force})});
    if(d.status==='fresh'){
      const last=await getJSON(`/api/collect-status?origin=${encodeURIComponent(origin)}&destination=${encodeURIComponent(destination)}`);
      if(last.status!=='idle')renderJob(last);
      else {$('liveAuditTitle').textContent='Онлайн-данные уже проверены';$('liveAuditText').textContent=d.message;}
      return;
    }
    if(d.status==='busy'){
      const active=await getJSON('/api/active-collect');
      if(active.mode==='bulk'){setRefreshRouteLock(false);await monitorBulk(active.bulk_job_id);}
      else if(active.status!=='idle')await monitorJob(active);
    }else await monitorJob({...d,origin,destination});
  }catch(e){$('liveAuditTitle').textContent='Не удалось начать загрузку';$('liveAuditText').textContent=e.message;toast(e.message);}
  finally{if(!state.refreshingRoutes.size)setRefreshRouteLock(false);}
}
async function updateSources(){await refreshRouteSources(true);}
async function resumeRefresh({compareIdle=true}={}){
  const active=await getJSON('/api/active-collect');
  if(active.mode==='bulk'){await monitorBulk(active.bulk_job_id);return;}
  if(active.status!=='idle'){await loadOptions(active.origin,active.destination);await compare();await monitorJob(active);return;}
  if(compareIdle)await compare();
}

function exportExcel(){ if(state.workspace==='city'){window.location.href='/api/city/export?'+cityQuery();return;} window.location.href=`/api/export/route?${queryString()}`; }

const bulkState={job:null,monitoring:false,monitorSeq:0,viewSeq:0,requesting:false,planSeq:0,planReady:false};
function stopBulkMonitor(){bulkState.monitorSeq++;bulkState.monitoring=false;bulkState.monitoredId=null;}
function bulkBody(){
  const scope=$('bulkScope').value;
  const origins=[...$('bulkOrigins').selectedOptions].map(x=>x.value);
  const destinations=[...$('bulkDestinations').selectedOptions].map(x=>x.value);
  return {scope,...(scope==='origins'?{origins,...(destinations.length?{destinations}:{})}:{})};
}
function bulkMatchesSelection(job){
  if(!job?.job_id)return false;
  const body=bulkBody();if((job.scope||'reference')!==body.scope)return false;
  const same=(a,b)=>JSON.stringify([...(a||[])].sort())===JSON.stringify([...(b||[])].sort());
  return body.scope!=='origins'||same(body.origins,job.origins)&&same(body.destinations,job.destinations);
}
function bulkCanResume(job){return bulkMatchesSelection(job)&&job.mode!=='saved'&&['paused','error'].includes(job.status)&&Number(job.pending_checks)>0;}
function bulkControls(){
  const job=bulkState.job||{};
  const active=['queued','running','pausing'].includes(job.status);
  const exporting=job.export_status==='running';
  state.bulkActive=active;
  $('bulkStartButton').hidden=active;
  $('bulkStartButton').disabled=active||exporting||bulkState.requesting||!bulkState.planReady;
  $('bulkStartButton').textContent=bulkCanResume(job)?'Продолжить обновление':'Обновить цены';
  ['bulkScope','bulkOrigins','bulkDestinations'].forEach(id=>$(id).disabled=active||exporting||bulkState.requesting);
  $('bulkPauseButton').hidden=!active;$('bulkPauseButton').disabled=job.status==='pausing'||bulkState.requesting;
  const canTakePartial=active&&job.mode!=='saved'&&job.status==='running'&&Number(job.completed_checks)>0&&bulkMatchesSelection(job);
  const download=$('bulkDownload'),disabled=(active&&!canTakePartial)||exporting||bulkState.requesting||!bulkState.planReady;
  download.hidden=false;download.setAttribute('aria-disabled',String(disabled));download.tabIndex=disabled?-1:0;
  download.classList.toggle('disabled',disabled);download.textContent=exporting?'Создаётся Excel…':canTakePartial?'Остановить и скачать':'Скачать Excel';
  $('collectButton').disabled=active||state.refreshLocked;
  if(active)$('collectButton').textContent='Идёт общий сбор';else if(!state.refreshLocked)$('collectButton').textContent='Обновить онлайн';
}
async function updateBulkPlan(){
  const seq=++bulkState.planSeq;bulkState.planReady=false;
  const origins=$('bulkScope').value==='origins';
  $('bulkOriginsField').hidden=!origins;$('bulkDestinationsField').hidden=!origins;bulkControls();
  try{
    const plan=await getJSON('/api/bulk/plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(bulkBody())});
    if(seq!==bulkState.planSeq)return;
    const n=x=>Number(x).toLocaleString('ru-RU');
    const count=Number(plan.routes),last=count%10;
    const routeWord=count%100>=11&&count%100<=14?'маршрутов':last===1?'маршрут':last>=2&&last<=4?'маршрута':'маршрутов';
    $('bulkPlan').textContent=`${n(plan.routes)} ${routeWord} · ${plan.companies} компаний${plan.export_parts>1?` · ZIP: ${plan.export_parts} файлов`:''}`;
    bulkState.planReady=true;
  }catch(e){if(seq===bulkState.planSeq)$('bulkPlan').textContent=e.message;}
  finally{if(seq===bulkState.planSeq){bulkControls();if(bulkState.job)renderBulk(bulkState.job);}}
}
function exportingStatus(job){return job.export_status==='running'?'Создаю Excel из сохранённых цен.':job.export_status==='ready'?'Excel из сохранённых цен готов.':job.export_status==='error'?'Не удалось создать Excel.':'Подготавливаю выгрузку.';}
function renderBulk(job){
  $('bulkStatus').dataset.tone='';bulkState.job=job;bulkControls();const matches=bulkMatchesSelection(job);
  if(typeof renderCoverage==='function')renderCoverage(matches&&job.export_status==='ready'&&!job.export_outdated&&job.download_url?job:{status:'idle'});
  const dates=job.price_dates,node=$('bulkPriceDates');
  const ready=matches&&job.export_status==='ready'&&!job.export_outdated&&!!job.download_url;
  const coverage=ready?(job.coverage||[]):[];
  const counts=$('bulkNumbers'),n=v=>Number(v||0).toLocaleString('ru-RU');
  const sum=key=>coverage.reduce((total,r)=>total+Number(r[key]||0),0);
  const fresh=sum('online'),saved=sum('saved'),docs=sum('document'),manual=sum('manual'),gaps=sum('missing');
  const filled=fresh+saved+docs+manual;
  counts.hidden=!coverage.length;
  counts.replaceChildren();
  if(coverage.length){
    const metrics=[['С сайтов за эту проверку',fresh],['Ранее сохранено',saved],['Из прайсов',docs],['Введено вручную',manual],['Пусто',gaps]];
    for(const [label,value] of metrics){
      const box=document.createElement('div'),num=document.createElement('strong');
      num.textContent=n(value);box.append(num,label);counts.append(box);
    }
  }
  if(node){
    const stamp=job.mode!=='saved'&&job.collection_finished_at;
    const display=t=>new Date(t).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit',timeZone:'Europe/Moscow'});
    const notes=[];
    if(ready&&stamp)notes.push('Проверка: '+display(stamp)+' МСК');
    if(ready&&dates?.oldest)notes.push('Цены получены: '+display(dates.oldest)+' — '+display(dates.newest||dates.oldest)+' МСК');
    if(ready&&dates?.older_30_days)notes.push('На момент выгрузки старше 30 дней: '+n(dates.older_30_days));
    if(ready&&dates?.unknown)notes.push('Без даты: '+n(dates.unknown));
    node.hidden=!notes.length;node.textContent=notes.join(' · ');
  }
  if(job.status==='idle'||!matches&&!['queued','running','pausing'].includes(job.status)){
    $('bulkDownload').removeAttribute('href');
    $('bulkProgress').hidden=true;$('bulkResults').hidden=true;$('bulkRecent').textContent='';
    $('bulkStatus').textContent='«Обновить цены» проверит сайты. «Скачать Excel» выгрузит уже сохранённые цены.';return;
  }
  const running=['queued','running','pausing'].includes(job.status);
  const checks=Number(job.completed_checks||0).toLocaleString('ru-RU')+' из '+Number(job.total_checks||0).toLocaleString('ru-RU');
  const summary={queued:'Готовлю обновление…',running:'Проверено '+checks,pausing:'Сохраняю цены…',paused:'Пауза · проверено '+checks,partial:'Часть сайтов недоступна · проверено '+checks,done:'Проверка завершена',error:'Проверка прервана'};
  let status=job.mode==='saved'?'Excel из сохранённых цен':(summary[job.status]||'');
  if(job.export_status==='running')status='Создаётся Excel… Дождитесь готовности файла.';
  else if(job.export_status==='error')status='Excel не готов. Нажмите «Скачать Excel» ещё раз. '+(job.message||'');
  else if(job.export_outdated&&!running)status='Цены изменились. Нажмите «Скачать Excel», чтобы собрать новый файл.';
  else if(ready&&!running){
    const incomplete=job.status!=='done'||Number(job.pending_checks)>0;
    const prefix=job.mode==='saved'?'Без онлайн-проверки. Excel из сохранённых цен готов.':
      incomplete?'Проверка не завершена. Можно скачать промежуточный Excel.':
      'Проверка завершена. Можно скачать Excel.';
    const warning=coverage.length&&!filled?'В файле нет цен. Обновите цены или добавьте прайс.':
      job.mode!=='saved'&&coverage.length&&!fresh?'В файле нет цен с сайтов за эту проверку.':'';
    status=coverage.length&&!filled?warning:prefix+(warning?' '+warning:gaps?' Есть пустые ячейки.':'');
    
  }else if(job.status==='running'&&job.mode!=='saved')status='Идёт проверка: '+checks+'. Дождитесь окончания для полной выгрузки.';
  else if(job.status==='paused')status='Пауза: проверено '+checks+'. Продолжите обновление или скачайте промежуточный Excel.';
  else if(job.status==='error')status=job.message||'Проверка прервана. Повторите попытку.';
  else if(job.status==='done'&&job.mode!=='saved')status='Проверка завершена. Нажмите «Скачать Excel», чтобы собрать файл.';
  $('bulkStatus').dataset.tone=ready&&!running&&coverage.length&&filled&&!gaps&&!saved&&fresh&&job.status==='done'&&!job.pending_checks?'ok':'';
  $('bulkStatus').textContent=status;
  $('bulkProgress').hidden=!running||job.mode==='saved';$('bulkProgress').value=job.percent||0;
  const download=$('bulkDownload');
  if(job.download_url&&matches)download.href=job.download_url;else download.removeAttribute('href');
  if(matches&&bulkState.downloadJob===job.job_id&&job.download_url){bulkState.downloadJob=null;window.location.href=job.download_url;}
  if(bulkState.downloadJob===job.job_id&&(job.export_status==='error'||job.export_outdated||job.status==='error'))bulkState.downloadJob=null;
  $('bulkResults').hidden=!job.recent?.length;
  const statuses={complete:'Все 28 весов',partial:'Неполная сетка',failed:'Ошибка',unavailable:'Нет публичного тарифа',saved:'Текущие данные и прайсы'};
  $('bulkRecent').innerHTML=(job.recent||[]).map(r=>`<div class="company-progress-row"><strong>${escapeHtml(r.company)} · ${escapeHtml(statuses[r.status]||r.status)}</strong><span>${escapeHtml(r.origin)} → ${escapeHtml(r.destination)}</span><span>Точных весов: ${Number(r.exact_weights)||0}/28 · по запросу: ${Number(r.on_request)||0}</span><small>${escapeHtml(r.checked_at||'')}</small><details><summary>Ответ источника</summary>${escapeHtml(r.message||'')}</details></div>`).join('');
}
async function restoreBulkSelection(job){
  if(!job.job_id||bulkMatchesSelection(job))return;
  $('bulkScope').value=job.scope||'reference';
  if(job.scope==='origins'){
    for(const [field,values] of [['bulkOrigins',job.origins],['bulkDestinations',job.destinations]])
      [...$(field).options].forEach(option=>option.selected=(values||[]).includes(option.value));
  }
  await updateBulkPlan();
}
async function monitorBulk(id){
  id=id||null;
  if(bulkState.monitoring&&bulkState.monitoredId===id)return;
  bulkState.monitoredId=id;
  const seq=++bulkState.monitorSeq;
  bulkState.monitoring=true;let errors=0,revision=-1;
  try{
    while(seq===bulkState.monitorSeq){
      let job;
      try{job=await getJSON('/api/bulk'+(id?'/'+encodeURIComponent(id):''));errors=0;}
      catch(e){
        if(seq!==bulkState.monitorSeq)return;
        if(!transientServerError(e))throw e;
        const delay=retryDelay(e,++errors);
        $('bulkStatus').textContent=`${e.status===429?'Сервер ограничил частоту запросов.':'Связь с сервером временно прервана.'} Автоматическая проверка через ${Math.ceil(delay/1000)} сек. Полученные цены сохранены; повторно загружать их не нужно.`;
        await new Promise(r=>setTimeout(r,delay));continue;
      }
      if(seq!==bulkState.monitorSeq)return;
      if(bulkState.selectHistoryJob===job.job_id||['queued','running','pausing'].includes(job.status)||job.export_status==='running'){
        bulkState.selectHistoryJob=null;
        await restoreBulkSelection(job);
        if(seq!==bulkState.monitorSeq)return;
      }
      renderBulk(job);
      if(bulkState.afterStop===job.job_id&&!['queued','running','pausing'].includes(job.status)&&job.export_status!=='running'){
        bulkState.afterStop=null;
        if(bulkMatchesSelection(job))await downloadBulkExcel();
        return;
      }
      if(job.completed_checks!==revision){revision=job.completed_checks;if(state.workspace==='route')await compare();}
      if(!['queued','running','pausing'].includes(job.status)&&job.export_status!=='running')break;
      await new Promise(r=>setTimeout(r,document.hidden?60000:Math.max(5000,Number(job.poll_after_ms)||(job.export_status==='running'?5000:10000))));
    }
  }catch(e){if(seq===bulkState.monitorSeq)$('bulkStatus').textContent=`Не удалось прочитать состояние: ${e.message}. Полученные цены сохранены. Повторите подключение к загрузке из истории.`;}
  finally{if(seq===bulkState.monitorSeq){bulkState.monitoring=false;bulkState.monitoredId=null;if(typeof loadBulkHistory==='function')loadBulkHistory();}}
}
async function bulkAction(action){
  if(bulkState.requesting)return;
  if(action==='start'&&bulkCanResume(bulkState.job))action='resume';
  stopBulkMonitor();++bulkState.viewSeq;
  bulkState.requesting=true;bulkControls();
  try{
    const url=['start','saved'].includes(action)?'/api/bulk':`/api/bulk/${encodeURIComponent(bulkState.job.job_id)}/${action}`;
    const job=await getJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},...(['start','saved'].includes(action)?{body:JSON.stringify({...bulkBody(),...(action==='saved'?{mode:'saved'}:{})})}:{})});
    renderBulk(job);monitorBulk(job.job_id);
  }catch(e){bulkState.afterStop=null;$('bulkStatus').textContent=e.message;toast(e.message);if(bulkState.job?.job_id&&(['queued','running','pausing'].includes(bulkState.job.status)||bulkState.job.export_status==='running'))monitorBulk(bulkState.job.job_id);}
  finally{bulkState.requesting=false;bulkControls();}
}
async function downloadBulkExcel(event){
  event?.preventDefault();
  if($('bulkDownload').getAttribute('aria-disabled')==='true'||bulkState.requesting)return;
  if(bulkState.job?.status==='running'){
    bulkState.afterStop=bulkState.job.job_id;
    await bulkAction('pause');
    return;
  }
  stopBulkMonitor();++bulkState.viewSeq;bulkState.downloadJob=null;bulkState.requesting=true;bulkControls();
  try{
    const job=await getJSON('/api/bulk/download',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(bulkBody())});
    bulkState.downloadJob=job.job_id;renderBulk(job);
    if(!job.download_url)monitorBulk(job.job_id);
  }catch(e){bulkState.downloadJob=null;$('bulkStatus').textContent=e.message;toast(e.message);}
  finally{bulkState.requesting=false;bulkControls();}
}
async function initBulk(){
  const options=(state.options?.all_origins||state.options?.origins||[]).map(c=>`<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
  $('bulkOrigins').innerHTML=options;$('bulkDestinations').innerHTML=options;
  [...$('bulkOrigins').options].forEach(o=>o.selected=o.value===$('originSelect').value);
  await updateBulkPlan();
  const seq=++bulkState.viewSeq;
  try{
    const job=await getJSON('/api/bulk');if(seq!==bulkState.viewSeq)return;
    const busy=['queued','running','pausing'].includes(job.status)||job.export_status==='running';
    if(busy)await restoreBulkSelection(job);
    if(seq!==bulkState.viewSeq)return;
    renderBulk(job);if(busy)monitorBulk(job.job_id);
  }
  catch(e){if(seq===bulkState.viewSeq){$('bulkStatus').textContent=e.message;if(transientServerError(e))monitorBulk(null);}}
}

async function openSettings(){
  const dialog=$('settingsDialog'); $('settingsMessage').textContent='';
  try{ const configured=await getJSON('/api/settings'); $('browserCalculatorsToggle').checked=configured.public_browser_enabled===true; $('publicBrowserStatus').textContent='Онлайн-загрузка включена по умолчанию. LIVE означает успешное получение за последние 30 минут. Старые значения остаются LAST GOOD. Некоторые точные калькуляторы требуют API-ключ; цена «от» показывается отдельно.'; const map={dellin_appkey:'dellinAppKey',vozovoz_api_key:'vozovozKey',baikal_api_key:'baikalApiKey',baikal_api_url:'baikalApiUrl'}; Object.entries(map).forEach(([k,id])=>{$(id).value='';$(id).placeholder=configured[k]?'Сохранено — введите новое значение':'';}); }catch(e){$('settingsMessage').textContent=e.message;}
  if(!dialog.open) dialog.showModal();
}
function closeSettings(){if($('settingsDialog').open)$('settingsDialog').close();}
const importsState={seq:0,openSeq:0,route:null,token:null,busy:false,companies:{},jobId:null,files:[],routeFiles:[],mode:'library',applying:false};
const IMPORT_JOB_KEY='tariff-route-import-jobs-v55';
function importJobKey(route=importsState.route){return JSON.stringify([route?.origin,route?.destination]);}
function savedImportJob(){
  try{return JSON.parse(localStorage.getItem(IMPORT_JOB_KEY)||'{}')[importJobKey()]||null;}catch{return null;}
}
function rememberImportJob(job){
  try{
    const saved=JSON.parse(localStorage.getItem(IMPORT_JOB_KEY)||'{}');
    for(const key of Object.keys(saved)){if(Date.now()-Number(saved[key].saved_at)>3600000)delete saved[key];}
    saved[importJobKey(job)]={...job,saved_at:Date.now()};localStorage.setItem(IMPORT_JOB_KEY,JSON.stringify(saved));
  }catch{}
}
function forgetImportJob(jobId){
  try{
    const saved=JSON.parse(localStorage.getItem(IMPORT_JOB_KEY)||'{}');
    for(const key of Object.keys(saved)){if(saved[key].job_id===jobId)delete saved[key];}
    localStorage.setItem(IMPORT_JOB_KEY,JSON.stringify(saved));
  }catch{}
}
function importApplyNotice(message,error=false){const node=$('importApplyFeedback');node.hidden=!message;node.textContent=message;node.classList.toggle('error',error);}
function resetImportPreview(){
  $('importConfirmed').parentElement.hidden=false;
  importApplyNotice('');$('importDoneButton').hidden=true;$('importApplyButton').textContent='Применить цены из файла';
  importsState.seq++;importsState.token=null;importsState.jobId=null;$('importPreview').hidden=true;
  $('importConfirmed').checked=false;$('importApplyButton').disabled=true;$('importMessage').textContent='';
}
function importBusy(busy){
  importsState.busy=busy;
  ['importCompany','importFile','importPreviewButton','importRemoveButton','importSavedFile','importLibraryMode','importUploadMode'].forEach(id=>$(id).disabled=busy);
  $('importApplyButton').disabled=busy||!importsState.token||!$('importConfirmed').checked;
}
function showCurrentImport(){
  const saved=importsState.companies[$('importCompany').value];
  const guide=state.options?.import_guide?.[$('importCompany').value];
  $('importCompanyGuide').innerHTML=guide?`<a href="${escapeHtml(guide.page_url)}" target="_blank" rel="noopener">Где скачать прайс ${escapeHtml($('importCompany').value)}</a><span>${escapeHtml(guide.instruction)}</span>`:'';
  $('importCurrent').textContent=saved?`Документ в библиотеке: ${saved.original_filename}. Импортирован: ${saved.uploaded_at}. Дата в документе: ${saved.document_date||'не распознана'}.`:'Для этой компании и направления пользовательский файл ещё не применён.';
  $('importRemoveButton').hidden=!saved;
}
function setImportMode(mode){
  importsState.mode=mode==='upload'?'upload':'library';
  const library=importsState.mode==='library';
  $('importSavedPanel').hidden=!library;$('importUploadPanel').hidden=library;
  $('importLibraryMode').setAttribute('aria-pressed',String(library));
  $('importUploadMode').setAttribute('aria-pressed',String(!library));
  $('importPreviewButton').textContent=library?'Извлечь цены для маршрута':'Распознать и проверить';
  if(library&&importsState.routeFiles.some(f=>f.id===$('importSavedFile').value))$('importPreviewButton').textContent='Применить сохранённые цены';
}
function renderSavedImportFiles(preferred=''){
  const select=$('importSavedFile'),previous=preferred||select.value;
  const files=importsState.files.filter(f=>f.company===$('importCompany').value);
  select.innerHTML='<option value="">Выберите прайс-лист</option>'+files.map(f=>`<option value="${escapeHtml(f.id)}">${escapeHtml(f.original_filename)}${importsState.routeFiles.some(r=>r.id===f.id)?' · цены маршрута готовы':''}</option>`).join('');
  select.value=files.some(f=>f.id===previous)?previous:files[0]?.id||'';
  $('importSavedHint').textContent=files.length?'Оригинал уже на сервере. Извлечём только цены выбранного направления.':'У этой компании пока нет сохранённых файлов. Выберите «Новый файл».';
  setImportMode(importsState.mode);
}
async function openImport(options={}){
  if(state.workspace==='city')return openCityImport();
  const openSeq=++importsState.openSeq;
  resetImportPreview();importBusy(false);$('importFile').value='';
  importsState.route={origin:$('originSelect').value,destination:$('destinationSelect').value};
  $('importRoute').textContent=`${importsState.route.origin} → ${importsState.route.destination}`;
  $('importCompany').innerHTML=(state.options?.companies||[]).map(c=>`<option value="${escapeHtml(c.id)}">${escapeHtml(c.label)}</option>`).join('');
  if(state.calculationCompanies.size===1)$('importCompany').value=[...state.calculationCompanies][0];
  if(options.company)$('importCompany').value=options.company;
  importsState.companies={};importsState.files=[];importsState.routeFiles=[];
  importsState.mode='library';renderSavedImportFiles();$('importSavedHint').textContent='Загружаю библиотеку…';
  showCurrentImport();$('importDialog').showModal();
  const seq=importsState.seq;
  try{
    const [data,library,matched]=await Promise.all([
      getJSON('/api/imports?'+new URLSearchParams(importsState.route)),
      getJSON('/api/price-documents'),
      getJSON('/api/route-documents?'+new URLSearchParams(importsState.route))]);
    if(openSeq!==importsState.openSeq||!$('importDialog').open)return;
    importsState.companies=data.companies||{};importsState.files=library.files||[];importsState.routeFiles=matched.files||[];
    if(seq===importsState.seq&&!options.company&&state.calculationCompanies.size!==1&&importsState.files.length)$('importCompany').value=importsState.files[0].company;
    renderSavedImportFiles(options.document_id);showCurrentImport();
    if(!importsState.files.length&&seq===importsState.seq)setImportMode('upload');
  }catch(e){if(openSeq===importsState.openSeq&&$('importDialog').open){$('importSavedHint').textContent='Библиотека временно недоступна: '+e.message;$('importMessage').textContent=e.message;}}
  if(seq===importsState.seq&&$('importDialog').open){
    const saved=savedImportJob();
    if(saved&&[...$('importCompany').options].some(o=>o.value===saved.company)){
      $('importCompany').value=saved.company;showCurrentImport();renderSavedImportFiles(saved.document_id);importsState.jobId=saved.job_id;
      await monitorImportJob(saved.job_id,seq);
    }
  }
}
function closeImport(){if(importsState.applying)return;resetImportPreview();$('importDialog').close();}
function renderImportPreview(data){
  if(data.origin!==importsState.route.origin||data.destination!==importsState.route.destination||data.company!==$('importCompany').value)throw Error('Результат относится к другому маршруту или компании. Откройте нужное направление.');
  importsState.token=data.token;
  $('importRows').closest('.table-wrap').hidden=false;
  $('importMessage').textContent=`Распознано ${data.rows.length} из ${state.options.profiles.length} строк. Цены ещё не применены.`;
  const m=data.meta;
  $('importEvidence').textContent=`${data.company} · ${data.origin} → ${data.destination}. ${m.parser}. Дата в документе: ${m.document_date||'не распознана'}. ${m.source_page?'Страница '+m.source_page+'. ':''}${m.source_row?'Строка '+m.source_row+'. ':''}${m.archive_member?'Файл в архиве: '+m.archive_member+'. ':''}${m.calculation_basis||''}`;
  $('importWarnings').innerHTML=(data.warnings||[]).map(x=>`<li>${escapeHtml(x)}</li>`).join('');
  $('importRows').innerHTML=data.rows.map(r=>`<tr><td>${escapeHtml(r.profile.label)}</td><td>${r.profile.is_minimum_profile?'—':escapeHtml(r.profile.weight_kg)+' кг'}</td><td>${escapeHtml(fmt(r.price))}</td><td>${r.rate_per_kg?escapeHtml(fmt(r.rate_per_kg,'₽/кг')):'сумма отправки; ставка не указана'}${r.minimum?' · минимум '+escapeHtml(fmt(r.minimum)):''}</td></tr>`).join('');
  $('importMissing').textContent=data.missing_profiles.length?'Не распознаны: '+data.missing_profiles.join(', '):'Все весовые строки распознаны.';
  $('importPreview').hidden=false;
}
function transientImportError(error){return !error.status||[408,425,429,500,502,503,504].includes(error.status);}
async function monitorImportJob(jobId,seq,initial=null,recoverUpload=false){
  importBusy(true);let job=initial,failures=0;const began=Date.now();
  try{
    while(seq===importsState.seq&&$('importDialog').open){
      if(!job){
        try{job=await getJSON('/api/import/jobs/'+encodeURIComponent(jobId),{timeout:12000});failures=0;recoverUpload=false;}
        catch(error){
          if(seq!==importsState.seq||!$('importDialog').open)return;
          if(!transientImportError(error)&&!(recoverUpload&&error.status===404)){
            forgetImportJob(jobId);importsState.jobId=null;throw error;
          }
          if(++failures>6)throw Error('Не удалось восстановить связь с сервером. Если файл был принят, распознавание продолжится. Откройте это окно снова — приложение проверит готовность без повторной загрузки.');
          if(seq!==importsState.seq||!$('importDialog').open)return;
          $('importMessage').textContent=`Связь с сервером прервана${error.status?' (HTTP '+error.status+')':''}. Восстанавливаю соединение… Файл повторно не отправляется.`;
          await new Promise(resolve=>setTimeout(resolve,Math.min(1000*failures,5000)));continue;
        }
      }
      if(seq!==importsState.seq||!$('importDialog').open)return;
      if(job.status==='ready'){renderImportPreview(job.preview);return;}
      if(job.can_retry){
        $('importMessage').textContent=job.message+' ';
        const button=document.createElement('button');button.type='button';button.className='button secondary';button.textContent='Повторить распознавание';
        button.addEventListener('click',async()=>{
          try{button.disabled=true;const next=await getJSON('/api/import/jobs/'+encodeURIComponent(jobId)+'/retry',{method:'POST'});await monitorImportJob(jobId,seq,next);}
          catch(error){$('importMessage').textContent=error.message;button.disabled=false;}
        });$('importMessage').append(button);return;
      }
      if(['error','interrupted','expired','committed'].includes(job.status)){
        forgetImportJob(jobId);importsState.jobId=null;$('importMessage').textContent=job.message||'Распознавание остановлено. Загрузите документ снова.';return;
      }
      if(!['queued','parsing'].includes(job.status))throw Error('Сервер вернул неизвестный статус. Откройте окно загрузки снова.');
      const elapsed=Number(job.elapsed_seconds)||0,stageElapsed=Number(job.stage_elapsed_seconds)||0;
      const timing=elapsed>0?` Прошло ${Math.floor(elapsed/60)} мин ${elapsed%60} сек.`:'';
      const slow=job.ocr_page&&stageElapsed>=30?` Текущий этап выполняется ${stageElapsed} сек. Если он не завершится за 120 сек, обработка остановится с пояснением.`:'';
      $('importMessage').textContent=(job.message||'Распознаю документ…')+timing+slow+' Можно закрыть окно — обработка продолжится на сервере. При повторном открытии покажем статус или результат.';
      if(Date.now()-began>900000)throw Error('Обработка продолжается дольше обычного. Откройте окно снова, чтобы проверить результат.');
      job=null;await new Promise(resolve=>setTimeout(resolve,1200));
    }
  }catch(error){if(seq===importsState.seq)$('importMessage').textContent=error.message;}
  finally{if(seq===importsState.seq)importBusy(false);}
}
async function previewImport(){
  if(importsState.busy)return;
  if(importsState.jobId&&!importsState.token){
    await monitorImportJob(importsState.jobId,++importsState.seq);return;
  }
  if(importsState.mode==='library'){await previewSavedImport();return;}
  const file=$('importFile').files[0];resetImportPreview();
  if(!file){$('importMessage').textContent='Выберите документ на компьютере.';return;}
  if(file.size>20*1024*1024){$('importMessage').textContent='Файл превышает 20 МБ.';return;}
  const seq=importsState.seq;const form=new FormData();
  Object.entries({...importsState.route,company:$('importCompany').value}).forEach(([k,v])=>form.append(k,v));form.append('file',file);
  const jobId=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
  form.append('job_id',jobId);importsState.jobId=jobId;
  rememberImportJob({job_id:jobId,...importsState.route,company:$('importCompany').value,filename:file.name});
  importBusy(true);$('importMessage').textContent='Передаю файл серверу… Распознавание будет выполняться в фоне.';
  try{
    const job=await getJSON('/api/import/jobs',{method:'POST',body:form,timeout:30000});
    if(seq!==importsState.seq||!$('importDialog').open)return;
    await monitorImportJob(jobId,seq,job);
  }catch(e){
    if(seq!==importsState.seq||!$('importDialog').open)return;
    if(transientImportError(e))await monitorImportJob(jobId,seq,null,true);
    else{forgetImportJob(jobId);importsState.jobId=null;$('importMessage').textContent=e.message;}
  }
  finally{if(seq===importsState.seq)importBusy(false);}
}
async function previewSavedImport(){
  const documentId=$('importSavedFile').value;
  if(!documentId){$('importMessage').textContent='Выберите сохранённый прайс или загрузите новый файл.';return;}
  const file=importsState.files.find(f=>f.id===documentId&&f.company===$('importCompany').value);
  if(!file)return;
  resetImportPreview();const seq=importsState.seq;importBusy(true);
  if(importsState.routeFiles.some(f=>f.id===documentId)){
    importsState.applying=true;
    try{
      const data=await getJSON('/api/route-documents/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...importsState.route,company:file.company,document_id:documentId})});
      importApplyNotice(`✓ Цены применены: ${data.applied_prices} строк. Файл «${file.original_filename}» остаётся в библиотеке.`);
      $('importPreview').hidden=false;$('importRows').textContent='';$('importEvidence').textContent='';$('importWarnings').textContent='';$('importMissing').textContent='';
      $('importRows').closest('.table-wrap').hidden=true;
      $('importConfirmed').parentElement.hidden=true;
      $('importDoneButton').hidden=false;$('importApplyButton').textContent='Цены применены';
      $('importMessage').textContent='Сохранённые цены этого маршрута применены без повторного распознавания.';
      showDocumentPrices(file.company);
      if(typeof appliedFileNotice==='function')appliedFileNotice(data);
      await loadOptions(data.origin,data.destination);await compare();
      if(typeof refreshBulkAfterDocuments==='function')await refreshBulkAfterDocuments();
      toast('Цены из библиотеки применены');
    }catch(error){importApplyNotice('Не удалось применить файл: '+error.message,true);$('importPreview').hidden=false;}
    finally{importsState.applying=false;importBusy(false);}
    return;
  }
  const jobId=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
  importsState.jobId=jobId;
  rememberImportJob({job_id:jobId,...importsState.route,company:file.company,filename:file.original_filename,document_id:documentId});
  $('importMessage').textContent='Извлекаю цены из сохранённого оригинала… Повторная загрузка файла не нужна.';
  try{
    const job=await getJSON('/api/price-documents/'+encodeURIComponent(documentId)+'/extract',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...importsState.route,job_id:jobId}),timeout:30000});
    if(seq!==importsState.seq||!$('importDialog').open)return;
    await monitorImportJob(jobId,seq,job);
  }catch(error){
    if(seq!==importsState.seq||!$('importDialog').open)return;
    if(transientImportError(error))await monitorImportJob(jobId,seq,null,true);
    else{forgetImportJob(jobId);importsState.jobId=null;$('importMessage').textContent=error.message;}
  }finally{if(seq===importsState.seq)importBusy(false);}
}
async function applyImport(){
  if(importsState.busy||!importsState.token||!$('importConfirmed').checked)return;
  importsState.applying=true;importBusy(true);importApplyNotice('Применяю цены…');$('importApplyButton').textContent='Применяю…';
  let committed=false;
  try{
    const data=await getJSON('/api/import/commit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:importsState.token})});
    committed=true;
    forgetImportJob(importsState.jobId);importsState.jobId=null;
    importsState.token=null;importsState.companies[data.company]=data.meta;showCurrentImport();
    $('importMessage').textContent=`✓ Файл «${data.meta.original_filename}» применён. Сохранено ${data.rows} цен.`;
    importApplyNotice($('importMessage').textContent);$('importApplyButton').textContent='Цены применены';$('importDoneButton').hidden=false;toast('Цены из файла применены');
    $('importConfirmed').parentElement.hidden=true;
    if(typeof appliedFileNotice==='function')appliedFileNotice({company:data.company,origin:data.origin,destination:data.destination,filename:data.meta.original_filename,applied_prices:data.rows,document_id:data.meta.document_id});
    showDocumentPrices(data.company);
    await loadOptions(data.origin,data.destination);await compare();
    if(typeof refreshDocuments==='function'){await refreshDocuments();await refreshBulkAfterDocuments();}
  }catch(e){if(committed){toast('Цены сохранены. Не удалось обновить экран: '+e.message);}else{importApplyNotice('Не удалось применить цены: '+e.message,true);$('importMessage').textContent=e.message;$('importApplyButton').textContent='Применить цены из файла';}}
  finally{importsState.applying=false;importBusy(false);}
}
$('importDoneButton').addEventListener('click',closeImport);
async function removeImport(){
  if(importsState.busy)return;
  const company=$('importCompany').value;importBusy(true);
  try{
    await getJSON('/api/import?'+new URLSearchParams({...importsState.route,company}),{method:'DELETE'});
    delete importsState.companies[company];resetImportPreview();showCurrentImport();
    $('importMessage').textContent='Файл отключён для этого направления. Снова используются результаты онлайн-загрузки.';
    await loadOptions(importsState.route.origin,importsState.route.destination);await compare();
  }catch(e){$('importMessage').textContent=e.message;}
  finally{importBusy(false);}
}
$('importButton').addEventListener('click',openImport);
$('closeImportButton').addEventListener('click',closeImport);
$('importDialog').addEventListener('cancel',event=>{if(importsState.applying)event.preventDefault();else resetImportPreview();});
$('importCompany').addEventListener('change',()=>{resetImportPreview();$('importFile').value='';showCurrentImport();renderSavedImportFiles();});
$('importSavedFile').addEventListener('change',()=>{resetImportPreview();setImportMode('library');});
$('importLibraryMode').addEventListener('click',()=>{resetImportPreview();setImportMode('library');});
$('importUploadMode').addEventListener('click',()=>{resetImportPreview();setImportMode('upload');});
$('importFile').addEventListener('change',resetImportPreview);
$('importConfirmed').addEventListener('change',()=>importBusy(importsState.busy));
$('importPreviewButton').addEventListener('click',previewImport);
$('importApplyButton').addEventListener('click',applyImport);
$('importRemoveButton').addEventListener('click',removeImport);
$('importTemplateButton').addEventListener('click',()=>{window.location.href='/api/import/template?'+new URLSearchParams({...importsState.route,company:$('importCompany').value});});
async function saveSettings(){ const map={dellin_appkey:'dellinAppKey',vozovoz_api_key:'vozovozKey',baikal_api_key:'baikalApiKey',baikal_api_url:'baikalApiUrl'}; const payload={public_browser_enabled:$('browserCalculatorsToggle').checked}; Object.entries(map).forEach(([k,id])=>{const v=$(id).value.trim();if(v)payload[k]=v;}); if(!Object.keys(payload).length){$('settingsMessage').textContent='Введите хотя бы одно значение.';return;} try{await getJSON('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});$('settingsMessage').textContent='Настройки сохранены.';setTimeout(closeSettings,500);}catch(e){$('settingsMessage').textContent=e.message;} }
function setTheme(next){
  next=next==='dark'?'dark':'light';
  document.documentElement.dataset.theme=next;
  document.documentElement.style.colorScheme=next==='dark'?'dark':'only light';
  try{localStorage.setItem('tariff-theme-v51',next);}catch{}
  const url=new URL(location.href);if(url.searchParams.has('theme')){url.searchParams.delete('theme');history.replaceState(null,'',url);}
  if(typeof updateThemeButton==='function')updateThemeButton();
  if(state.matrix)renderTariffGraph(state.matrix);
}
function toggleTheme(){setTheme(document.documentElement.dataset.theme==='dark'?'light':'dark');}
async function init(){
  if(state.initializing)return;
  state.initializing=true;
  const retry=$('connectionRetry');if(retry)retry.disabled=true;
  try{
    if(typeof updateThemeButton==='function')updateThemeButton();
    state.graphScope='small';state.unitMode='tariff';configureGraphRange();
    state.liveOnly=false;state.includeImports=true;
    if($('liveModeSelect'))$('liveModeSelect').value='all';
    updateUnitLabels();
    let route={origin:'Санкт-Петербург',destination:'Москва'};
    try{route={...route,...JSON.parse(localStorage.getItem('tariff-route-v44')||'{}')};}catch{}
    let loaded;
    try{loaded=await loadOptions(route.origin,route.destination);}
    catch(error){
      // Only an obsolete saved city is corrected automatically. Login failures,
      // timeouts and database errors need visible feedback, not a second request.
      if(error.status!==400)throw error;
      loaded=await loadOptions('Санкт-Петербург','Москва');
    }
    if(!loaded)return;
    clearConnectionError();
    $('profileSelect').value='w100';
    if(typeof initWorkspace==='function')initWorkspace().catch(showConnectionError);
    initBulk().catch(showConnectionError);
    await compare();
    resumeRefresh({compareIdle:false}).catch(showConnectionError);
  }catch(error){showConnectionError(error);throw error;}
  finally{state.initializing=false;if(retry)retry.disabled=false;}
}
$('connectionRetry')?.addEventListener('click',()=>{init().catch(showConnectionError);});
document.querySelector('.sources-card')?.addEventListener('toggle',event=>{
  if(event.currentTarget.open)loadIntegrationStatus().catch(showConnectionError);
});


function clearRoutePrices(){
  ++state.compareSeq;state.compareController?.abort();state.comparePromise=null;state.compareRequestKey=null;
  state.comparison=null;state.matrix=null;state.documentRouteKey=null;
  ['matrixBody','mobileMatrixBody','comparisonTable','rateChart','graphLegend','integrationGrid','routeDocumentList'].forEach(id=>$(id)?.replaceChildren());
  $('summaryRoute').textContent='Загружаю направление…';$('updatedAt').textContent='';$('exportButton').disabled=true;
  $('appliedFileFeedback').hidden=true;
}
async function changeRoute(origin,destination){
  clearRoutePrices();
  try { if(await loadOptions(origin,destination)){localStorage.setItem('tariff-route-v44',JSON.stringify({origin:$('originSelect').value,destination:$('destinationSelect').value}));await compare();} }
  catch(e){showConnectionError(e);toast(e.message);}
}
if($('swapRouteButton')) $('swapRouteButton').addEventListener('click',()=>changeRoute($('destinationSelect').value,$('originSelect').value));
$('originSelect').addEventListener('change',()=>changeRoute($('originSelect').value,$('destinationSelect').value));
$('destinationSelect').addEventListener('change',()=>changeRoute($('originSelect').value,$('destinationSelect').value));
$('profileSelect').addEventListener('change',()=>{const p=state.options?.profiles?.find(x=>x.id===$('profileSelect').value);state.graphScope=rateProfile(p)?'large':'small';configureGraphRange();compare();});
$('graphScopeSelect').addEventListener('change',()=>{state.graphScope=$('graphScopeSelect').value;configureGraphRange();if(state.matrix)renderTariffGraph(state.matrix);});
 if($('liveModeSelect')) $('liveModeSelect').addEventListener('change',()=>{ state.liveOnly=$('liveModeSelect').value!=='all'; state.includeImports=$('liveModeSelect').value!=='live'; localStorage.setItem('tariff-source-mode-v450',$('liveModeSelect').value); if(state.comparison) renderComparison(state.comparison); if(state.matrix){renderMatrix(state.matrix);renderTariffGraph(state.matrix);} }); $('compareButton').addEventListener('click',compare);
$('selectAllCompaniesButton').addEventListener('click',()=>setAllCompanies(true)); $('clearCompaniesButton').addEventListener('click',()=>setAllCompanies(false));
$('retryFailedButton').addEventListener('click',()=>{const failed=(state.comparison?.items||[]).filter(r=>['failed','partial'].includes(r.refresh_status)&&state.calculationCompanies.has(r.company)).map(r=>r.company);if(failed.length)refreshRouteSources(true,failed);});
$('diagnosticsButton').addEventListener('click',()=>{window.location.href='/api/diagnostics/download?'+new URLSearchParams({origin:$('originSelect').value,destination:$('destinationSelect').value,profile:$('profileSelect').value});});

['bulkScope','bulkOrigins','bulkDestinations'].forEach(id=>$(id).addEventListener('change',updateBulkPlan));
[['bulkStartButton','start'],['bulkPauseButton','pause']].forEach(([id,action])=>$(id).addEventListener('click',()=>bulkAction(action)));
$('bulkDownload').addEventListener('click',downloadBulkExcel);
$('bulkDownload').addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' ')downloadBulkExcel(event);});
$('routeStopButton')?.addEventListener('click',async()=>{if(state.workspace==='city'){await stopCityRefresh();return;}try{renderJob(await getJSON('/api/collect/stop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({origin:state.lastJob.origin,destination:state.lastJob.destination})}));}catch(e){toast(e.message);}});
$('collectButton').addEventListener('click',updateSources); $('exportButton').addEventListener('click',exportExcel); $('themeButton').addEventListener('click',toggleTheme);
$('bulkDownload')?.addEventListener('click',event=>{if(apiCooldownUntil>Date.now()){event.preventDefault();toast(rateLimitError(apiCooldownUntil-Date.now()).message);}});
$('settingsButton').addEventListener('click',openSettings); $('closeSettingsButton').addEventListener('click',closeSettings); $('closeSettingsIcon').addEventListener('click',closeSettings); $('saveSettingsButton').addEventListener('click',saveSettings);
$('settingsDialog').addEventListener('click',e=>{if(e.target===$('settingsDialog'))closeSettings();});
setInterval(()=>{if(!document.hidden&&!state.refreshingRoutes.size&&!bulkState.monitoring&&apiCooldownUntil<=Date.now())resumeRefresh().catch(()=>{});},60000);
// Explicit, server-persisted cell edits. Drafts never alter calculated prices.
const editState={cell:null,busy:false};
const GRAPH_WEIGHTS={small:[0,1,3,5,10,15,20,35,40,50],large:[100,200,250,300,400,500,600,700,750,800,1000,1200,1500,2000,2500,3000,5000,10000,20000]};
function configureGraphRange(){
  const weights=GRAPH_WEIGHTS[state.graphScope]||GRAPH_WEIGHTS.small;
  $('graphScopeSelect').value=state.graphScope;
  for(const id of ['heavyRangeFrom','heavyRangeTo']){$(id).max=weights.length-1;$(id).value=id==='heavyRangeFrom'?0:weights.length-1;}
  weightWindow();updateGraphUnitLabels();
}
function weightWindow(){
  const weights=GRAPH_WEIGHTS[state.graphScope]||GRAPH_WEIGHTS.small;
  const values=[weights[Number($('heavyRangeFrom').value)],weights[Number($('heavyRangeTo').value)]];
  $('heavyRangeLabel').textContent=values.map(x=>x.toLocaleString('ru-RU')).join('–')+' кг';
  ['heavyRangeFrom','heavyRangeTo'].forEach((id,i)=>$(id).setAttribute('aria-valuetext',values[i]+' кг'));
  return values;
}
['heavyRangeFrom','heavyRangeTo'].forEach(id=>$(id).addEventListener('input',()=>{
  if(Number($('heavyRangeFrom').value)>Number($('heavyRangeTo').value))$(id==='heavyRangeFrom'?'heavyRangeTo':'heavyRangeFrom').value=$(id).value;
  weightWindow();if(state.matrix)renderTariffGraph(state.matrix);
}));
function manualBusy(value){editState.busy=value;['manualPriceSave','manualPriceDelete','manualPriceCancel','manualPriceClose','manualPriceValue'].forEach(id=>$(id).disabled=value);}
function openManualPrice(company,pid){
  const row=state.matrix?.profiles?.find(r=>r.profile.id===pid),profile=row?.profile||state.options?.profiles?.find(p=>p.id===pid);
  if(!profile)return;
  const item=row?.items?.find(i=>i.company===company)||state.comparison?.items?.find(i=>i.company===company)||{};
  editState.cell={...(state.workspace==='city'?{city:$('citySelect').value,service:$('cityService').value}:{}),company,origin:$('originSelect').value,destination:$('destinationSelect').value,profile:pid};
  const rate=Number(profile.weight_kg)>=100&&!profile.is_minimum_profile;
  $('manualPriceContext').textContent=`${company} · ${editState.cell.city||editState.cell.origin}${editState.cell.city?'':' → '+editState.cell.destination} · ${profile.range_weight}`;
  $('manualPriceUnit').querySelector('[value=rub_per_kg]').disabled=!rate;
  const unit=rate?'rub_per_kg':'rub';$('manualPriceUnit').value=unit;
  const value=exactViewValue(item,profile);
  $('manualPriceValue').value=numeric(value)?String(value).replace('.',','):'';
  $('manualPriceDelete').hidden=!item.manual;$('manualPriceMessage').textContent='';
  manualBusy(false);manualUnitHelp();$('manualPriceDialog').showModal();$('manualPriceValue').focus();$('manualPriceValue').select();
}
function manualUnitHelp(){
  const p=state.options?.profiles?.find(p=>p.id===editState.cell?.profile);
  $('manualPriceUnitHelp').textContent=rateProfile(p)?(editState.cell?.city?'Введите городской тариф в пересчёте на 1 кг.':'Введите опубликованную ставку в ₽/кг.'):'Введите стоимость всей отправки в рублях.';
}
$('manualPriceUnit').addEventListener('change',manualUnitHelp);
document.addEventListener('click',event=>{const button=event.target.closest('[data-edit-price]');if(button)openManualPrice(button.dataset.editPrice,button.dataset.priceProfile);});
['manualPriceClose','manualPriceCancel'].forEach(id=>$(id).addEventListener('click',()=>{if(!editState.busy)$('manualPriceDialog').close();}));
$('manualPriceDialog').addEventListener('cancel',event=>{if(editState.busy)event.preventDefault();});
async function saveManualPrice(remove=false){
  if(editState.busy||!editState.cell)return;manualBusy(true);const cell={...editState.cell};
  try{
    await getJSON(cell.city?'/api/city/manual-price':'/api/manual-price',{method:remove?'DELETE':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...cell,value:$('manualPriceValue').value,unit:$('manualPriceUnit').value})});
    state.liveOnly=false;state.includeImports=true;$('liveModeSelect').value='all';
    await compare();if(typeof refreshBulkAfterDocuments==='function')await refreshBulkAfterDocuments();
    $('manualPriceDialog').close();toast(remove?'Ручная цена удалена. Показан доступный источник.':'Цена сохранена. Она доступна при следующем входе и в Excel.');
  }catch(e){$('manualPriceMessage').textContent=e.message;}finally{manualBusy(false);}
}
$('manualPriceForm').addEventListener('submit',e=>{e.preventDefault();saveManualPrice();});
$('manualPriceDelete').addEventListener('click',()=>saveManualPrice(true));

init().catch(e=>toast(e.message));

document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!state.refreshingRoutes.size&&!bulkState.monitoring&&apiCooldownUntil<=Date.now())resumeRefresh().catch(()=>{});});

$('extendedRoutesToggle')?.addEventListener('change',async()=>{
  const expanded=$('extendedRoutesToggle').checked;
  clearRoutePrices();
  try{await loadOptions(expanded?$('originSelect').value:'Москва',expanded?$('destinationSelect').value:'Санкт-Петербург');await compare();}
  catch(e){toast(e.message);}
});

$('lightThemeButton').addEventListener('click',()=>setTheme('light'));
$('darkThemeButton').addEventListener('click',()=>setTheme('dark'));

// Refit the plot on rotation and when its container changes size.
let graphResizeTimer, graphLastWidth=0;
function resizeTariffGraph(){
  clearTimeout(graphResizeTimer);
  graphResizeTimer=setTimeout(()=>{const width=$('rateChart')?.clientWidth;if(width&&width!==graphLastWidth){graphLastWidth=width;if(state.matrix)renderTariffGraph(state.matrix);}},100);
}
window.addEventListener('resize',resizeTariffGraph);
if(typeof ResizeObserver!=='undefined')new ResizeObserver(resizeTariffGraph).observe($('rateChart'));
