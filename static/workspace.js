// Four workspaces share one library and the last confirmed prices.
const wsEl=id=>document.getElementById(id);
const documentState={job:null,busy:false,file:null,files:[],resolutions:{},seq:0};
function setWorkspace(name,{focus=false,refresh=true}={}){
  if(!['bulk','route','city','documents'].includes(name))name='route';
  const previous=state.workspace;
  if(previous!==name){state.compareController?.abort();state.compareSeq++;}
  state.workspace=name;localStorage.setItem('tariff-workspace-v48',name);
  const panels={city:'cityPanel',bulk:'bulkPanel',route:'routeWorkspace',documents:'documentsPanel'};
  Object.entries(panels).forEach(([key,id])=>wsEl(id).hidden=key!==name);
  if(name==='route'||name==='city'){wsEl(name==='city'?'cityPanel':'routeWorkspace').appendChild(wsEl('comparisonWorkspace'));configureComparisonContext(name);}
  document.querySelectorAll('[data-workspace]').forEach(btn=>{const on=btn.dataset.workspace===name;btn.classList.toggle('active',on);btn.setAttribute('aria-selected',String(on));btn.tabIndex=on?0:-1;});
  const labels={city:['Доставка по городу','Тарифы перевозчиков в пределах одного города'],bulk:['Большая таблица','Обновление тарифов в формате заказчика'],route:['Один маршрут','Сравнение компаний и отдельный Excel'],documents:['Прайс-листы','Документы для заполнения недостающих цен']};
  wsEl('workspaceSubtitle').hidden=name==='bulk';wsEl('workspaceTitle').textContent=labels[name][0];wsEl('workspaceSubtitle').textContent=labels[name][1];
  if(focus)wsEl('workspaceTitle').focus({preventScroll:true});
  if(name==='city'&&typeof initCity==='function')initCity();
  if(name!=='city'&&typeof stopCityMonitor==='function')stopCityMonitor();
  if(name==='documents'){refreshDocuments();refreshStorageInfo();}
  if(name==='bulk'){refreshBulkAfterDocuments();loadBulkHistory();}
  if(name==='route'&&state.options&&refresh){compare();}
}
function updateThemeButton(){
  const dark=document.documentElement.dataset.theme==='dark';
  wsEl('lightThemeButton')?.setAttribute('aria-pressed',String(!dark));
  wsEl('darkThemeButton')?.setAttribute('aria-pressed',String(dark));
  wsEl('themeButton').textContent=dark?'Светлая тема':'Тёмная тема';
  wsEl('themeButton').setAttribute('aria-label',dark?'Включить светлую тему':'Включить тёмную тему');
  document.querySelector('meta[name=theme-color]').content=dark?'#090a0c':'#ffffff';
}
async function initWorkspace(){
  const cities=(state.options.all_origins||state.options.origins).map(c=>`<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
  wsEl('documentOrigin').innerHTML='<option value="">Определить из файла</option>'+cities;
  wsEl('documentCompany').innerHTML=state.options.companies.map(c=>`<option value="${escapeHtml(c.id)}">${escapeHtml(c.label)}</option>`).join('');
  documentGuide();updateThemeButton();
  setWorkspace('route',{refresh:false});
  await refreshDocuments();
  refreshStorageInfo();
  restoreDocumentPreview();
}
async function refreshStorageInfo(){
  try{
    const info=await getJSON('/api/storage');
    if(wsEl('storageInfo'))wsEl('storageInfo').textContent=`${info.files} оригиналов · ${(info.bytes/1024/1024).toFixed(1)} МБ. ${info.persistence?.message||info.confirmed_retention} ${info.disabled_retention}${info.persistence?.persistence_status==='cloud'?'':' Папка данных: '+(info.data_directory||info.location)}`;
    if(wsEl('storageWarning')){
      wsEl('storageWarning').hidden=!info.persistence?.needs_attention;
      wsEl('storageWarningText').textContent=info.persistence?.message||'';
    }
  }catch{
    if(wsEl('storageInfo'))wsEl('storageInfo').textContent='Не удалось проверить хранилище. Проверьте подключение к серверу и повторите открытие раздела.';
  }
}
function documentGuide(){
  const guide=state.options?.import_guide?.[wsEl('documentCompany').value];
  wsEl('documentGuide').textContent='';
  if(!guide)return;
  const entries=Array.isArray(guide)?guide:[guide];
  for(const entry of entries){
    const p=document.createElement('p');p.textContent=typeof entry==='string'?entry:(entry.instruction||entry.description||entry.instructions||entry.note||'');wsEl('documentGuide').append(p);if(entry.page_url&&/^https?:\/\//i.test(entry.page_url)){const a=document.createElement('a');a.href=entry.page_url;a.target='_blank';a.rel='noopener';a.textContent='Открыть страницу с прайсами';wsEl('documentGuide').append(a);}
  }
}
function documentBusy(value){
  documentState.busy=value;
  ['documentCompany','documentOrigin','documentDate','documentFile','documentParseButton'].forEach(id=>wsEl(id).disabled=value);
  wsEl('documentConfirmed').disabled=value;
  wsEl('documentConflictChoices').querySelectorAll('select').forEach(el=>el.disabled=value);
  wsEl('documentCommitButton').disabled=value||documentState.job?.status!=='ready'||!wsEl('documentConfirmed').checked||(documentState.job?.conflicts||[]).some(c=>documentState.resolutions[c.id]===undefined);
}
function resetDocumentPreview(){
  if(documentState.busy)return;
  documentState.seq++;documentState.job=null;documentState.resolutions={};wsEl('documentPreview').hidden=true;wsEl('documentConfirmed').checked=false;
  wsEl('documentProgress').hidden=true;wsEl('documentMessage').textContent='';documentBusy(false);
}
function selectDocument(file){selectDocuments(file?[file]:[]);}
function selectDocuments(files){
  if(documentState.busy)return;
  resetDocumentPreview();documentState.files=Array.from(files||[]);documentState.file=documentState.files[0]||null;
  const size=documentState.files.reduce((n,f)=>n+f.size,0);
  wsEl('documentFileName').textContent=documentState.files.length?`${documentState.files.length} файлов · ${(size/1024/1024).toFixed(1)} МБ · ${documentState.files.map(f=>f.name).join(', ')}`:'PDF, включая скан ДЛ, Excel, CSV или архив с документами';
}
function renderConflicts(){
  const conflicts=documentState.job?.conflicts||[];wsEl('documentConflicts').hidden=!conflicts.length;
  wsEl('documentConflictChoices').innerHTML=conflicts.map(c=>{
    const profile=state.options.profiles.find(p=>p.id===c.profile_id);
    return `<label class="conflict-field field"><span>${escapeHtml(c.origin)} → ${escapeHtml(c.destination)} · ${escapeHtml(profile?.label||c.profile_id)}</span><select data-price-conflict="${escapeHtml(c.id)}"><option value="">Выберите подтверждённую цену</option>${c.options.map((v,i)=>`<option value="${i}">${escapeHtml(fmt(v.price))}${numeric(v.rate_per_kg)?' · ставка '+escapeHtml(fmt(v.rate_per_kg,'₽/кг')):''}${v.minimum?' · минимум '+escapeHtml(fmt(v.minimum)):''} · ${escapeHtml(v.original_filename||v.archive_member||'Файл')} · ${escapeHtml(v.document_date||'дата не определена')}</option>`).join('')}</select></label>`;
  }).join('');
  wsEl('documentConflictChoices').querySelectorAll('[data-price-conflict]').forEach(select=>select.addEventListener('change',()=>{
    const id=select.dataset.priceConflict;
    if(select.value==='')delete documentState.resolutions[id];else documentState.resolutions[id]=Number(select.value);
    renderDocumentRoute();documentBusy(documentState.busy);
  }));
}
function renderDocumentRoute(){
  const route=documentState.job?.routes?.[Number(wsEl('documentRoutePreview').value)];
  wsEl('documentPriceRows').innerHTML='';if(!route)return;
  wsEl('documentPriceRows').innerHTML=(state.options.profiles||[]).filter(p=>route.values[p.id]).map(p=>{
    const conflict=(documentState.job.conflicts||[]).find(c=>c.origin===route.origin&&c.destination===route.destination&&c.profile_id===p.id);
    const unresolved=conflict&&documentState.resolutions[conflict.id]===undefined;
    const item=conflict&&!unresolved?conflict.options[documentState.resolutions[conflict.id]]:route.values[p.id],proof=item.source_page||route.meta?.source_page||item.source_row||route.meta?.source_row||'—';
    return `<tr><td>${escapeHtml(p.label||p.range_weight)}</td><td class="value-cell">${unresolved?'Выберите цену':escapeHtml(rateProfile(p)?(numeric(item.rate_per_kg)?fmt(item.rate_per_kg,'₽/кг'):'нет ставки · сумма '+fmt(item.price)):fmt(item.price))}</td><td>${escapeHtml(item.original_filename||item.archive_member||'')} ${escapeHtml(proof)}${route.meta?.ocr?' · OCR':''}</td></tr>`;
  }).join('');
}
function renderDocumentCityPreview(cities){
  let host=wsEl('documentCityPreview');
  if(!host){host=document.createElement('details');host.id='documentCityPreview';wsEl('documentWarnings').after(host);}
  const names=Object.keys(cities);host.hidden=!names.length;host.open=false;
  if(!names.length){host.replaceChildren();return;}
  host.innerHTML=`<summary>Городские тарифы в этом файле · ${names.length}</summary><label>Город<select>${names.map(c=>`<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('')}</select></label><div class="table-wrap"></div>`;
  function show(){const rows=cities[host.querySelector('select').value]?.rows||[];host.querySelector('div').innerHTML='<table><thead><tr><th>Вес</th><th>Забор, ₽</th><th>Доставка, ₽</th><th>Объём / условия</th></tr></thead><tbody>'+rows.map(r=>`<tr><td>${escapeHtml(r.weight)}</td><td>${escapeHtml(fmtMoney(r.pickup))}</td><td>${escapeHtml(fmtMoney(r.delivery))}</td><td>${escapeHtml([r.volume,r.dimensions,r.area].filter(Boolean).join(' · '))}</td></tr>`).join('')+'</tbody></table>';}
  host.querySelector('select').addEventListener('change',show);show();
}
function renderDocumentPreview(job){
  documentState.job=job;wsEl('documentPreview').hidden=false;
  wsEl('documentPreviewTitle').textContent=job.filename;
  wsEl('documentCommitButton').textContent=job.expand_id?'Добавить направления':'Сохранить прайс-лист';
  wsEl('documentPreviewSummary').textContent=`${job.company} · маршрутов: ${job.routes.length} · цен: ${job.values_count}. Цены ещё не сохранены.`;
  wsEl('documentWarnings').innerHTML=(job.warnings||[]).map(w=>`<li>${escapeHtml(w)}</li>`).join('');
  wsEl('documentRoutePreview').innerHTML=job.routes.map((r,i)=>`<option value="${i}">${escapeHtml(r.origin)} → ${escapeHtml(r.destination)} · ${Object.keys(r.values).length} цен</option>`).join('');
  wsEl('documentSkipped').hidden=!job.errors?.length;
  wsEl('documentErrors').innerHTML=(job.errors||[]).map(r=>`<p>${escapeHtml(r.file||[r.origin,r.destination].filter(Boolean).join(' → ')||(r.source_page?'Страница '+r.source_page:''))}: ${escapeHtml(r.message)}</p>`).join('');
  renderDocumentCityPreview(job.city_results||{});
  renderConflicts();renderDocumentRoute();
}
async function parsePriceDocument(event,fromLibrary=null){
  if(documentState.busy)return;
  const files=documentState.files.length?documentState.files:Array.from(wsEl('documentFile').files||[]);
  if(!fromLibrary&&!files.length){wsEl('documentMessage').textContent='Выберите прайс-лист.';return;}
  if(!fromLibrary&&(files.length>30||files.reduce((n,f)=>n+f.size,0)>20*1024*1024)){wsEl('documentMessage').textContent='Выберите до 30 файлов общим размером не более 20 МБ.';return;}
  resetDocumentPreview();const seq=++documentState.seq;documentBusy(true);wsEl('documentProgress').hidden=false;
  try{
    const form=new FormData();files.forEach(file=>form.append(files.length===1?'file':'files',file));form.append('company',wsEl('documentCompany').value);
    form.append('origin',wsEl('documentOrigin').value);form.append('document_date',wsEl('documentDate').value);
    let job=fromLibrary?await getJSON('/api/price-documents/'+encodeURIComponent(fromLibrary)+'/expand',{method:'POST'}):await getJSON('/api/price-documents/preview',{method:'POST',body:form});
    localStorage.setItem('tariff_document_job',job.token);
    while(job.status==='parsing'){
      if(seq!==documentState.seq)return;
      wsEl('documentMessage').textContent=job.total?`Проверено направлений: ${job.done}/${job.total}. Распознано: ${job.matched}.`:(job.message||'Читаю документ и определяю маршруты…');
      wsEl('documentProgress').value=job.total?100*job.done/job.total:0;
      await new Promise(r=>setTimeout(r,1200));job=await getJSON('/api/price-documents/preview/'+encodeURIComponent(job.token));
    }
    if(job.status!=='ready')throw Error(job.message||'Не удалось распознать прайс');
    renderDocumentPreview(job);wsEl('documentMessage').textContent='Распознавание завершено. Проверьте маршруты и цены ниже.';wsEl('documentProgress').value=100;
  }catch(e){wsEl('documentMessage').textContent=e.message;}
  finally{documentBusy(false);}
}
async function commitPriceDocument(){
  if(documentState.busy||documentState.job?.status!=='ready'||!wsEl('documentConfirmed').checked||(documentState.job.conflicts||[]).some(c=>documentState.resolutions[c.id]===undefined))return;
  documentBusy(true);
  try{
    const result=await getJSON('/api/price-documents/commit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:documentState.job.token,resolutions:documentState.resolutions})});
    documentState.job.status='committed';localStorage.removeItem('tariff_document_job');wsEl('documentPreview').hidden=true;
    wsEl('documentMessage').textContent=result.added_routes!=null?`Добавлено направлений: ${result.added_routes}. Цены доступны в обеих таблицах.`:`Сохранено: ${result.route_count} маршрутов, ${result.values_count} цен. Прайс доступен в «Одном маршруте» и большой таблице.${result.city_count?` Также применены городские тарифы: ${result.city_count} городов.`:""} Внизу можно открыть любое его направление.`;
    showDocumentPrices(result.company);
    await refreshDocuments();await refreshBulkAfterDocuments();await compare();
  }catch(e){wsEl('documentMessage').textContent=e.message;}
  finally{documentBusy(false);}
}
function renderCoverage(job){
  const rows=job.coverage||[];wsEl('bulkCoverage').hidden=!rows.length;
  wsEl('bulkFillSummary').hidden=!rows.length;
  if(rows.length){
    const filled=rows.reduce((n,r)=>n+Number(r.online||0)+Number(r.saved||0)+Number(r.document||0)+Number(r.manual||0),0),missing=rows.reduce((n,r)=>n+Number(r.missing||0),0),total=filled+missing;
    const pct=total?(100*filled/total).toLocaleString('ru-RU',{maximumFractionDigits:1}):'0';
    wsEl('bulkFillTitle').textContent=job.routes_with_prices!=null?`Хотя бы одна цена: ${job.routes_with_prices} из ${job.total_routes} маршрутов`:'Заполнение';
    wsEl('bulkFillText').textContent=`Заполнено ${pct}% тарифов · ${filled.toLocaleString("ru-RU")} из ${total.toLocaleString("ru-RU")}`;
    wsEl('bulkFillSummary').classList.toggle('incomplete',missing>0);
  }
  wsEl('bulkCoverageRows').innerHTML=rows.map(r=>`<tr><td><strong>${escapeHtml(r.company)}</strong></td><td>${Number(r.online).toLocaleString('ru-RU')}</td><td>${Number(r.saved||0).toLocaleString('ru-RU')}</td><td>${Number(r.document).toLocaleString('ru-RU')}</td><td>${Number(r.manual||0).toLocaleString('ru-RU')}</td><td class="${r.missing?'coverage-missing':''}">${Number(r.missing).toLocaleString('ru-RU')}</td><td>${r.missing?`<button class="text-button" data-add-price-company="${escapeHtml(r.company)}" type="button">Добавить прайс</button>`:'Заполнено'}</td></tr>`).join('');
  wsEl('bulkCoverageRows').querySelectorAll('[data-add-price-company]').forEach(button=>button.addEventListener('click',()=>{
    if(!documentState.busy){resetDocumentPreview();wsEl('documentCompany').value=button.dataset.addPriceCompany;documentGuide();}
    setWorkspace('documents',{focus:true});
  }));
}
async function refreshBulkAfterDocuments(){
  if(bulkState.requesting)return;
  const seq=++bulkState.viewSeq,id=bulkState.job?.job_id;
  try{
    const job=await getJSON(id?'/api/bulk/'+encodeURIComponent(id):'/api/bulk');
    if(seq!==bulkState.viewSeq)return;
    stopBulkMonitor();renderBulk(job);
    if(['queued','running','pausing'].includes(job.status)||job.export_status==='running')monitorBulk(job.job_id);
  }catch{}
}
async function refreshDocuments(){
  const seq=(documentState.listSeq||0)+1;documentState.listSeq=seq;
  wsEl('documentsList').textContent='Загружаю библиотеку…';
  try{
    const data=await getJSON('/api/price-documents');const files=data.files||[];
    if(seq!==documentState.listSeq)return;
    wsEl('documentCountBadge').textContent=files.length?`(${files.length})`:'';
    if(!files.length){wsEl('documentsList').innerHTML='<p class="empty">Пока нет прайс-листов. Добавьте первый документ выше.</p>';return;}
    wsEl('documentsList').innerHTML=files.map(f=>`<article class="document-item"><span class="document-icon">${escapeHtml((f.extension||'').slice(1).toUpperCase())}</span><div><h3>${escapeHtml(f.original_filename)}</h3><p>${escapeHtml(f.company)} · ${f.service==='city'?'городской прайс':Number(f.route_count)+' маршрутов'} · ${Number(f.values_count)} цен${f.city_count?' · городов: '+Number(f.city_count):''}${f.ocr?' · OCR':''}</p><small>Дата тарифов: ${escapeHtml(f.document_date||'не определена')} · загружен ${escapeHtml(new Date(f.uploaded_at).toLocaleString('ru-RU'))}</small></div><div class="file-actions"><a href="/api/import-file/${encodeURIComponent(f.source_file)}" target="_blank" rel="noopener">Оригинал</a>${f.service==='city'?'<button class="text-button" type="button" data-open-workspace="city">Открыть городские тарифы</button>':`<button class="text-button" type="button" data-document-routes="${escapeHtml(f.id)}">Выбрать маршрут из файла</button><button type="button" class="text-button" data-expand-document="${escapeHtml(f.id)}">Найти все направления</button>`}<button class="text-button" type="button" data-disable-document="${escapeHtml(f.id)}">Отключить</button></div><div class="document-route-picker" hidden></div></article>`).join('');
    wsEl('documentsList').querySelectorAll('[data-expand-document]').forEach(button=>button.addEventListener('click',async()=>{
      if(documentState.busy)return;
      const file=files.find(f=>f.id===button.dataset.expandDocument);if(!file)return;
      selectDocuments([]);wsEl('documentFile').value='';wsEl('documentOrigin').value='';wsEl('documentDate').value='';
      wsEl('documentCompany').value=file.company;documentGuide();
      wsEl('documentFileName').textContent=file.original_filename;
      await parsePriceDocument(null,file.id);
      (wsEl('documentPreview').hidden?wsEl('documentMessage'):wsEl('documentPreview')).scrollIntoView?.({block:'start'});
    }));
    wsEl('documentsList').querySelectorAll('[data-document-routes]').forEach(btn=>btn.addEventListener('click',()=>openDocumentRoutes(btn)));
    wsEl('documentsList').querySelectorAll('[data-disable-document]').forEach(btn=>btn.addEventListener('click',async()=>{
      btn.disabled=true;
      try{await getJSON('/api/price-documents/'+encodeURIComponent(btn.dataset.disableDocument),{method:'DELETE'});await refreshDocuments();await refreshBulkAfterDocuments();await compare();toast('Прайс отключён. Пересоберите Excel, чтобы обновить файл.');}
      catch(e){toast(e.message);btn.disabled=false;}
    }));
  }catch(e){if(seq===documentState.listSeq)wsEl('documentsList').textContent=e.message;}
}
function downloadCSVTemplate(){
  const raw='\ufeffКомпания;Откуда;Куда;Вес от, кг;Вес до, кг;Тариф;Единица;Минимум, руб\r\n';
  const url=URL.createObjectURL(new Blob([raw],{type:'text/csv;charset=utf-8'}));
  const link=document.createElement('a');link.href=url;link.download='price_import_template.csv';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
document.querySelectorAll('[data-workspace]').forEach(btn=>{
  btn.addEventListener('click',()=>setWorkspace(btn.dataset.workspace,{focus:true}));
  btn.addEventListener('keydown',event=>{
    if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return;
    event.preventDefault();const tabs=[...document.querySelectorAll('[data-workspace]')];
    const next=tabs[(tabs.indexOf(btn)+(['ArrowLeft','ArrowUp'].includes(event.key)?-1:1)+tabs.length)%tabs.length];next.click();next.focus();
  });
});
document.addEventListener('click',e=>{const button=e.target.closest('[data-open-workspace]');if(button){e.preventDefault();setWorkspace(button.dataset.openWorkspace||'route');}});
wsEl('bulkDocumentsButton').addEventListener('click',()=>setWorkspace('documents',{focus:true}));
wsEl('documentsExportButton').addEventListener('click',()=>setWorkspace('bulk',{focus:true}));
wsEl('documentFile').addEventListener('change',()=>selectDocuments(wsEl('documentFile').files));
['documentCompany','documentOrigin','documentDate'].forEach(id=>wsEl(id).addEventListener('change',()=>{resetDocumentPreview();if(id==='documentCompany')documentGuide();}));
wsEl('documentRoutePreview').addEventListener('change',renderDocumentRoute);
wsEl('documentParseButton').addEventListener('click',parsePriceDocument);
wsEl('documentConfirmed').addEventListener('change',()=>documentBusy(documentState.busy));
wsEl('documentCommitButton').addEventListener('click',commitPriceDocument);
wsEl('documentWorkbookButton').addEventListener('click',()=>{window.location.href='/api/price-documents/template?'+new URLSearchParams({company:wsEl('documentCompany').value,origin:wsEl('documentOrigin').value});});
wsEl('documentTemplateButton').addEventListener('click',downloadCSVTemplate);

const dropzone=wsEl('documentDropzone');
['dragenter','dragover'].forEach(type=>dropzone.addEventListener(type,event=>{event.preventDefault();if(!documentState.busy)dropzone.classList.add('drag-over');}));
['dragleave','drop'].forEach(type=>dropzone.addEventListener(type,event=>{event.preventDefault();dropzone.classList.remove('drag-over');}));
dropzone.addEventListener('drop',event=>{if(!documentState.busy)selectDocuments(event.dataTransfer.files);});

wsEl('documentPointsButton')?.addEventListener('click',()=>{window.location.href='/api/price-documents/template?'+new URLSearchParams({company:wsEl('documentCompany').value,origin:wsEl('documentOrigin').value,kind:'points'});});


// One document library and one persisted source choice for both Excel workflows.
const routeDocumentsState={seq:0,busy:false};
function showDocumentPrices(company){
  state.liveOnly=false;state.includeImports=true;
  if(company){state.calculationCompanies.add(company);state.hiddenGraphCompanies.delete(company);}
  if(wsEl('liveModeSelect'))wsEl('liveModeSelect').value='all';
}
async function refreshRouteDocuments(origin,destination){
  const host=wsEl('routeDocumentList');if(!host||routeDocumentsState.busy)return;
  const seq=++routeDocumentsState.seq;
  try{
    const data=await getJSON('/api/route-documents?'+new URLSearchParams({origin,destination}));
    if(appliedReceipt&&appliedReceipt.route!==origin+'|'+destination)wsEl('appliedFileFeedback').hidden=true;
    if(seq!==routeDocumentsState.seq||wsEl('originSelect').value!==origin||wsEl('destinationSelect').value!==destination)return;
    const companies=(state.options?.companies||[]).filter(c=>state.calculationCompanies.has(c.id));
    const matched=(data.files||[]).filter(f=>state.calculationCompanies.has(f.company));
    wsEl('routeDocumentStatus').textContent=matched.length?`${origin} → ${destination}: ${matched.length} подходящих документов. Выбор сохраняется для обеих таблиц.`:data.total_files?'Для этого направления цены ещё не извлекались. Нажмите «Цены из файла» и выберите сохранённый прайс компании.':'Библиотека пуста. Загрузите и подтвердите прайс в разделе «Прайс-листы» или кнопкой «Цены из файла».';
    host.innerHTML=companies.map(company=>{
      const files=matched.filter(f=>f.company===company.id);if(!files.length)return '';
      const chosen=files.find(f=>f.selected);
      return `<div class="route-document-choice"><label class="field"><span>${escapeHtml(company.label)} · источник для этого направления</span><select data-route-document="${escapeHtml(company.id)}"><option value="">Автоматически · онлайн, затем библиотека</option>${files.map(f=>`<option value="${escapeHtml(f.id)}" ${f.selected?'selected':''}>${escapeHtml(f.original_filename)} · ${f.route_values_count} цен · ${escapeHtml(f.document_date||'дата не указана')} · загружен ${escapeHtml(f.uploaded_at?new Date(f.uploaded_at).toLocaleString('ru-RU'):'дата не сохранена')}</option>`).join('')}</select></label><button type="button" class="button secondary" data-use-route-document="${escapeHtml(company.id)}">Применить</button><small>${chosen?'✓ Применён файл: '+escapeHtml(chosen.original_filename)+'. Цены из него имеют приоритет.':'Автоматический выбор. Можно назначить конкретный файл из списка.'}</small></div>`;
    }).join('');
    host.querySelectorAll('[data-use-route-document]').forEach(button=>button.addEventListener('click',async()=>{
      const company=button.dataset.useRouteDocument;
      const select=[...host.querySelectorAll('[data-route-document]')].find(s=>s.dataset.routeDocument===company);
      routeDocumentsState.busy=true;routeDocumentsState.seq++;
      host.querySelectorAll('select,button').forEach(el=>el.disabled=true);
      try{
        const receipt=await getJSON('/api/route-documents/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({company,origin,destination,document_id:select.value||null})});
        appliedFileNotice(receipt);
        showDocumentPrices(company);await compare();await refreshBulkAfterDocuments();
        toast(select.value?`Файл применён: ${company} · ${origin} → ${destination}`:'Автоматический выбор источника включён');
      }catch(e){const note=wsEl('appliedFileFeedback');note.hidden=false;note.classList.add('error');note.textContent='Не удалось применить файл: '+e.message;toast(e.message);}
      finally{routeDocumentsState.busy=false;await refreshRouteDocuments(wsEl('originSelect').value,wsEl('destinationSelect').value);}
    }));
  }catch(e){if(seq===routeDocumentsState.seq)wsEl('routeDocumentStatus').textContent='Не удалось прочитать библиотеку: '+e.message;}
}
async function openDocumentRoutes(button){
  const host=button.closest('.document-item').querySelector('.document-route-picker');
  button.disabled=true;host.hidden=false;host.textContent='Читаю направления документа…';
  try{
    const data=await getJSON('/api/price-documents/'+encodeURIComponent(button.dataset.documentRoutes)+'/routes');
    host.innerHTML=`<label class="field"><span>Направление из документа</span><select>${data.routes.map((r,i)=>`<option value="${i}">${escapeHtml(r.origin)} → ${escapeHtml(r.destination)} · ${r.values_count} цен</option>`).join('')}</select></label><button type="button" class="button secondary">Использовать в «Одном маршруте»</button><small>Этот же документ будет источником выбранного направления в большой таблице.</small>`;
    host.querySelector('button').addEventListener('click',async()=>{
      const route=data.routes[Number(host.querySelector('select').value)];if(!route)return;
      const action=host.querySelector('button');action.disabled=true;
      try{
        const receipt=await getJSON('/api/route-documents/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({company:data.company,origin:route.origin,destination:route.destination,document_id:data.id})});
        showDocumentPrices(data.company);
        // Documents may name destinations outside the shortened main catalog.
        wsEl('extendedRoutesToggle').checked=true;
        await changeRoute(route.origin,route.destination);setWorkspace('route',{focus:true});appliedFileNotice(receipt);
        await refreshBulkAfterDocuments();toast('Цены из выбранного файла применены к направлению.');
      }catch(e){toast(e.message);}
      finally{action.disabled=false;}
    });
  }catch(e){host.textContent=e.message;}
  finally{button.disabled=false;}
}
wsEl('routeLibraryButton')?.addEventListener('click',()=>setWorkspace('documents',{focus:true}));

let appliedReceipt=null;
function appliedFileNotice(data){
  const name=data.filename||data.original_filename;
  const message=name?`✓ Файл «${name}» применён: ${data.company}, ${data.origin} → ${data.destination}. Применено цен: ${data.applied_prices||data.rows||0}. Данные сохранены и доступны в обеих выгрузках.`:`✓ Автоматический выбор источника сохранён: ${data.company}.`;
  appliedReceipt={route:data.origin+'|'+data.destination,message};
  const node=wsEl('appliedFileFeedback');node.hidden=false;node.classList.remove('error');node.textContent=message+(data.replaced_manual?` Заменено ручных цен: ${data.replaced_manual}.`:'');
}

async function loadBulkHistory(){
  try{
    const result=await getJSON('/api/bulk/history');
    const names={reference:'Основные · 254',extended_reference:'Эталон · 318',all:'Все пары городов',origins:'Выбранные города'};
    const states={partial:'Часть сайтов недоступна',paused:'На паузе',done:'Завершено',error:'Прервано',running:'Идёт загрузка',queued:'В очереди',pausing:'Остановка'};
    wsEl('bulkHistory').innerHTML=(result.jobs||[]).map(j=>`<div class="history-row"><span>${escapeHtml(names[j.scope]||j.scope)} · ${escapeHtml(states[j.status]||j.status)}<small>${escapeHtml(new Date(j.created_at).toLocaleString('ru-RU'))}</small></span><button type="button" class="text-button" data-history-job="${escapeHtml(j.job_id)}">Открыть</button></div>`).join('')||'<p>Пока нет загрузок.</p>';
    wsEl('bulkHistory').querySelectorAll('[data-history-job]').forEach(button=>button.addEventListener('click',async()=>{
      if(state.bulkActive||bulkState.requesting||bulkState.job?.export_status==='running'){toast('Дождитесь создания Excel или остановите текущую загрузку.');return;}
      ++bulkState.viewSeq;stopBulkMonitor();
      bulkState.selectHistoryJob=button.dataset.historyJob;
      monitorBulk(button.dataset.historyJob);
    }));
  }catch{wsEl('bulkHistory').textContent='История временно недоступна. Сохранённые цены остаются в таблице.';}
}


async function restoreDocumentPreview(retry=false){
  const token=localStorage.getItem('tariff_document_job');if(!token||documentState.busy)return;
  documentBusy(true);const seq=++documentState.seq;
  try{
    let job=await getJSON('/api/price-documents/preview/'+encodeURIComponent(token)+(retry?'/retry':''),retry?{method:'POST'}:{});
    while(job.status==='parsing'){
      if(seq!==documentState.seq)return;
      wsEl('documentMessage').textContent=job.message||'Распознавание продолжается…';
      await new Promise(resolve=>setTimeout(resolve,1500));
      job=await getJSON('/api/price-documents/preview/'+encodeURIComponent(token));
    }
    if(seq!==documentState.seq)return;
    if(job.status==='ready'){renderDocumentPreview(job);wsEl('documentMessage').textContent='Прайс распознан. Проверьте цены и примените файл.';}
    else if(['interrupted','error'].includes(job.status)){
      wsEl('documentMessage').textContent=job.message+' ';
      const button=document.createElement('button');button.type='button';button.className='button secondary';button.textContent='Повторить распознавание сохранённого файла';
      button.addEventListener('click',()=>restoreDocumentPreview(true));wsEl('documentMessage').append(button);
    }else localStorage.removeItem('tariff_document_job');
  }catch(error){wsEl('documentMessage').textContent=error.message;}
  finally{documentBusy(false);}
}
