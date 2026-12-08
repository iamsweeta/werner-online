const cityState={ready:false,seq:0,timer:null,view:null,viewKey:null,failures:0,importSeq:0,importToken:null,importBusy:false,importFiles:[]};
function configureComparisonContext(name){
  const city=name==='city';
  ['cityFilters','cityScopeNote','cityMessage','cityLibraryDetails'].forEach(id=>$(id).hidden=!city);
  ['routeFilters','routeLibraryDetails'].forEach(id=>$(id).hidden=city);
  $('extendedRoutesToggle').closest('label').hidden=city;
  $('comparisonHeading').textContent=city?'Выберите город':'Выберите направление';
  $('exportButton').textContent=city?'Excel по городу':'Excel маршрута';
  $('exportButton').disabled=false;
  $('exportButton').title=city?'Отдельный файл: все компании и веса для выбранного города.':'Отдельный файл Excel выбранного маршрута.';
  $('matrixDescription').textContent=city?'До 50 кг — за один забор или отвоз; от 100 кг — стоимость в пересчёте на 1 кг.':'Все контрольные веса маршрута. МИН — минимальная стоимость отправления компании.';
  $('routeStatistics').querySelector('summary').textContent='Статистика и состояние загрузки';
  state.compareController?.abort();state.comparePromise=null;state.compareRequestKey=null;
  state.matrix=null;state.comparison=null;
  ['matrixBody','mobileMatrixBody','comparisonTable','rateChart','graphLegend','integrationGrid'].forEach(id=>$(id)?.replaceChildren());
  $('appliedFileFeedback').hidden=true;
  if(city){state.liveOnly=false;state.includeImports=true;$('liveModeSelect').value='all';}
  setRefreshRouteLock(false);
}
function stopCityMonitor(){clearTimeout(cityState.timer);cityState.seq++;}
function cityQuery(){return new URLSearchParams({city:$('citySelect').value,service:$('cityService').value,profile:$('profileSelect').value,companies:[...state.calculationCompanies].join(',')}).toString();}
async function initCity(){
  if(!state.options)return;
  if(!cityState.ready){
    $('citySelect').innerHTML=(state.options.all_origins||state.options.origins).map(c=>`<option>${escapeHtml(c)}</option>`).join('');
    let saved={};try{saved=JSON.parse(localStorage.getItem('tariff-city-v65')||'{}');}catch{}
    const city=saved.city||$('originSelect').value;
    if([...$('citySelect').options].some(o=>o.value===city))$('citySelect').value=city;
    $('cityService').value=['pickup','delivery'].includes(saved.service)?saved.service:'delivery';
    cityState.ready=true;
  }
  await loadCityComparison();
}
async function loadCityComparison(){
  if(!cityState.ready||state.workspace!=='city')return;
  clearTimeout(cityState.timer);const seq=++cityState.seq,query=cityQuery();
  const service=$('cityService').value,key=$('citySelect').value+'|'+service;
  const direction=service==='pickup'?'Перевозчик заберёт груз по адресу отправителя и привезёт на свой склад.':'Перевозчик заберёт груз со своего склада и привезёт по адресу получателя.';
  $('cityScopeNote').textContent=direction+' Здесь сравниваем цену этой услуги в выбранном городе.';
  if(cityState.viewKey!==key){
    cityState.viewKey=key;cityState.view=null;state.matrix=null;state.comparison=null;
    ['matrixBody','mobileMatrixBody','comparisonTable','rateChart','graphLegend','integrationGrid'].forEach(id=>$(id)?.replaceChildren());
    $('cityMessage').textContent='Загружаю цены выбранной услуги…';
    $('exportButton').disabled=true;
  }
  localStorage.setItem('tariff-city-v65',JSON.stringify({city:$('citySelect').value,service:$('cityService').value}));
  try{
    const view=await getJSON('/api/city/view?'+query);
    if(seq!==cityState.seq||state.workspace!=='city')return;
    if(view.comparison?.service!==service||view.comparison?.city!==$('citySelect').value)throw new Error('Ответ относится к другой услуге или городу. Повторите выбор.');
    cityState.failures=0;$('exportButton').disabled=false;
    cityState.view=view;renderComparison(view.comparison);renderMatrix(view.matrix);renderTariffGraph(view.matrix);
    const serviceSummary=view.service_summary;
    if($('cityServiceOptions'))$('cityServiceOptions').hidden=!!serviceSummary&&(!serviceSummary.has_prices||serviceSummary.identical);
    const shared=view.comparison.items.filter(i=>i.price!=null&&i.service_scope==='joint').map(i=>i.company_label);
    if(shared.length)$('cityScopeNote').textContent+=' У некоторых компаний забор и доставка стоят одинаково — это указано в их прайсах.';
    if(serviceSummary?.identical)$('cityScopeNote').textContent='Один забор или доставка между адресом и складом перевозчика. В загруженных тарифах цена обеих услуг одинакова.';
    else if(serviceSummary?.different_companies?.length)$('cityScopeNote').textContent=direction+' Для части компаний цены различаются — услугу можно уточнить выше.';
    const legacy=view.comparison.items.filter(i=>i.price!=null&&i.service_scope==='legacy_unverified').map(i=>i.company_label);
    renderCitySources(view.sources);clearConnectionError();
    const job=view.job||{},busy=['running','pausing'].includes(job.status);
    $('cityMessage').textContent=job.message||(legacy.length?'Для части старых цен нужно повторно применить сохранённый прайс.':'');$('collectButton').disabled=busy;$('collectButton').textContent=busy?'Обновляю…':'Обновить онлайн';
    $('routeStopButton').hidden=!busy;$('routeStopButton').disabled=job.status==='pausing';
    $('citySelect').disabled=busy;$('cityService').disabled=false;
    if(busy)cityState.timer=setTimeout(loadCityComparison,5000);
    if($('cityLibraryDetails').open)loadCityFiles();
  }catch(e){if(seq===cityState.seq){$('cityMessage').textContent=e.message;$('collectButton').disabled=false;
    if(transientServerError(e)){
      const delay=retryDelay(e,cityState.failures++);
      cityState.timer=setTimeout(loadCityComparison,delay);
    }
  }}
}
function renderCitySources(sources){
  $('integrationGrid').innerHTML=sources.map(s=>{const item=cityState.view?.comparison.items.find(x=>x.company===s.id);return `<article class="integration-item"><strong>${escapeHtml(s.label)}</strong>${sourceBlock(item||{})}<button type="button" class="text-button" data-city-retry="${escapeHtml(s.id)}">Обновить компанию</button></article>`;}).join('');
  document.querySelectorAll('[data-city-retry]').forEach(b=>b.addEventListener('click',()=>refreshCity([b.dataset.cityRetry])));
}
async function refreshCity(companies=null){
  $('collectButton').disabled=true;
  try{await getJSON('/api/city/refresh',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({city:$('citySelect').value,companies:companies||[...state.calculationCompanies]})});await loadCityComparison();}
  catch(e){$('cityMessage').textContent=e.message;$('collectButton').disabled=false;toast(e.message);}
}
async function stopCityRefresh(){
  try{await getJSON('/api/city/stop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({city:$('citySelect').value})});$('cityMessage').textContent='Завершаю текущие запросы. Полученные цены останутся.';await loadCityComparison();}catch(e){toast(e.message);}
}
async function loadCityFiles(){
  const d=await getJSON('/api/price-documents');cityState.importFiles=d.files||[];
  $('cityDocumentList').innerHTML=(state.options?.companies||[]).filter(c=>state.calculationCompanies.has(c.id)).map(c=>{
    const files=cityState.importFiles.filter(f=>f.company===c.id);
    return `<div class="city-document-row"><strong>${escapeHtml(c.label)}</strong><span>${files.length?files.length+' документов':'Нет сохранённых документов'}</span><button class="button secondary" data-city-import="${escapeHtml(c.id)}" type="button">${files.length?'Применить файл':'Загрузить прайс'}</button></div>`;
  }).join('');
  $('cityDocumentList').querySelectorAll('[data-city-import]').forEach(b=>b.addEventListener('click',()=>openCityImport(b.dataset.cityImport)));
}
function resetCityPreview(){cityState.importSeq++;cityState.importToken=null;$('cityImportTable').innerHTML='';$('cityImportConfirmed').checked=false;$('cityImportConfirmWrap').hidden=true;$('cityImportApply').hidden=true;$('cityImportApply').disabled=true;$('cityImportApply').textContent='Применить цены из файла';$('cityImportMessage').textContent='';}
function cityImportOptions(){
  const c=$('cityImportCompany').value;$('cityImportSaved').innerHTML='<option value="">Выберите документ</option>'+cityState.importFiles.filter(f=>f.company===c).map(f=>`<option value="${escapeHtml(f.id)}">${escapeHtml(f.original_filename)}</option>`).join('');
  $('cityTemplateLink').href='/api/city/import/template?'+new URLSearchParams({city:$('citySelect').value,company:c});
}
async function openCityImport(company){
  resetCityPreview();$('cityImportFile').value='';
  $('cityImportCompany').innerHTML=(state.options?.companies||[]).map(c=>`<option value="${escapeHtml(c.id)}">${escapeHtml(c.label)}</option>`).join('');
  if(company)$('cityImportCompany').value=company;
  $('cityImportContext').textContent=$('citySelect').value+' · забор и доставка';$('cityImportDialog').showModal();
  try{const d=await getJSON('/api/price-documents');cityState.importFiles=d.files||[];cityImportOptions();}catch(e){$('cityImportMessage').textContent=e.message;}
}
function cityImportBusy(value){cityState.importBusy=value;['cityImportPreview','cityImportCompany','cityImportFile','cityImportSaved'].forEach(id=>$(id).disabled=value);$('cityImportPreview').textContent=value?'Распознаю…':'Распознать';}
async function previewCityImport(){
  if(cityState.importBusy)return;resetCityPreview();const seq=cityState.importSeq;
  const file=$('cityImportFile').files?.[0],document=$('cityImportSaved').value;
  if(!file&&!document){$('cityImportMessage').textContent='Выберите документ из библиотеки или с компьютера.';return;}
  const body=new FormData();body.set('company',$('cityImportCompany').value);body.set('city',$('citySelect').value);
  if(file)body.set('file',file);else body.set('document_id',document);
  cityImportBusy(true);
  try{
    let d=await getJSON('/api/city/import/preview',{method:'POST',body});
    while(d.status==='parsing'){
      if(seq!==cityState.importSeq)return;
      $('cityImportMessage').textContent=d.message;await new Promise(r=>setTimeout(r,1000));d=await getJSON('/api/city/import/'+d.token);
    }
    if(seq!==cityState.importSeq)return;
    if(d.status!=='ready')throw new Error(d.message||'Файл не распознан');
    cityState.importToken=d.token;$('cityImportMessage').textContent=d.message;
    const cityRows=d.city_rows||{[$('citySelect').value]:d.rows};
    const cities=Object.keys(cityRows);
    function renderPreview(city){
      $('cityImportTable').querySelector('[data-city-preview-table]').innerHTML='<table><thead><tr><th>Вес</th><th>Забор, ₽</th><th>Доставка, ₽</th><th>Объём / условия</th></tr></thead><tbody>'+(cityRows[city]||d.rows).map(r=>`<tr><td>${escapeHtml(r.weight)}</td><td>${escapeHtml(fmtMoney(r.pickup))}</td><td>${escapeHtml(fmtMoney(r.delivery))}</td><td>${escapeHtml([r.volume,r.dimensions,r.area].filter(Boolean).join(' · '))}</td></tr>`).join('')+'</tbody></table>';
    }
    $('cityImportTable').innerHTML=(cities.length>1?'<label>Проверить город<select data-city-preview-select>'+cities.map(c=>`<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('')+'</select></label>':'')+'<div data-city-preview-table></div>';
    const selector=$('cityImportTable').querySelector('[data-city-preview-select]');
    if(selector){selector.value=$('citySelect').value;selector.addEventListener('change',()=>renderPreview(selector.value));}
    renderPreview($('citySelect').value);
    $('cityImportConfirmWrap').hidden=false;$('cityImportApply').hidden=false;
  }catch(e){$('cityImportMessage').textContent=e.message;}finally{cityImportBusy(false);}
}
async function applyCityImport(event){
  event.preventDefault();if(!cityState.importToken||!$('cityImportConfirmed').checked)return;
  $('cityImportApply').disabled=true;$('cityImportApply').textContent='Применяю…';
  try{
    const r=await getJSON('/api/city/import/'+cityState.importToken+'/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirmed:true})});
    $('cityImportMessage').textContent=r.message;$('cityImportApply').textContent='Цены применены ✓';
    $('appliedFileFeedback').textContent=r.message;$('appliedFileFeedback').hidden=false;toast(r.message);
    showDocumentPrices(r.company||$('cityImportCompany').value);
    await loadCityComparison();await refreshDocuments();
  }catch(e){$('cityImportMessage').textContent=e.message;$('cityImportApply').textContent='Применить цены из файла';$('cityImportApply').disabled=false;}
}
['citySelect','cityService'].forEach(id=>$(id).addEventListener('change',loadCityComparison));
$('cityLibraryDetails').addEventListener('toggle',()=>{if($('cityLibraryDetails').open)loadCityFiles().catch(e=>toast(e.message));});
$('cityImportCompany').addEventListener('change',()=>{resetCityPreview();cityImportOptions();});
$('cityImportSaved').addEventListener('change',()=>{resetCityPreview();$('cityImportFile').value='';});
$('cityImportFile').addEventListener('change',()=>{resetCityPreview();$('cityImportSaved').value='';});
$('cityImportPreview').addEventListener('click',previewCityImport);
$('cityImportConfirmed').addEventListener('change',()=>{$('cityImportApply').disabled=!$('cityImportConfirmed').checked;});
$('cityImportForm').addEventListener('submit',applyCityImport);
$('cityImportClose').addEventListener('click',()=>{$('cityImportDialog').close();});
