const cityState={ready:false,initializing:false,seq:0,timer:null,data:null};
function stopCityMonitor(){clearTimeout(cityState.timer);cityState.timer=null;cityState.seq++;}
function citySelection(){return {company:$('cityCompany').value,city:$('citySelect').value};}
function cityQuery(){return new URLSearchParams(citySelection()).toString();}
async function initCity(){
  if(cityState.initializing)return;
  if(cityState.ready){loadCity();return;}
  cityState.initializing=true;
  try{
    const options=await getJSON('/api/city/options');
    $('citySelect').innerHTML=options.cities.map(c=>`<option>${escapeHtml(c)}</option>`).join('');
    $('cityCompany').innerHTML=options.companies.map(c=>`<option value="${escapeHtml(c.id)}">${escapeHtml(c.label)}</option>`).join('');
    let saved={};try{saved=JSON.parse(localStorage.getItem('tariff-city-v64')||'{}');}catch{}
    const defaultCity=options.cities.includes($('originSelect').value)?$('originSelect').value:'Москва';
    if(options.cities.includes(saved.city||defaultCity))$('citySelect').value=saved.city||defaultCity;
    if(options.companies.some(c=>c.id===saved.company))$('cityCompany').value=saved.company;
    cityState.ready=true;await loadCity();
  }catch(error){$('cityMessage').textContent=error.message;}
  finally{cityState.initializing=false;}
}
function renderCity(data){
  cityState.data=data;const rows=data.rows||[],busy=data.status==='running';
  $('cityRefresh').disabled=busy;$('cityApply').disabled=busy||!$('cityFile').value;
  $('cityRefresh').textContent=busy?'Обновляю…':'Обновить с сайта';
  $('cityMessage').textContent=(data.message||'')+(data.status==='error'&&rows.length?' Показан последний сохранённый прайс.':'');
  $('cityResultTitle').textContent=`${data.company} · ${data.city}`;
  $('cityMeta').textContent=rows.length?[data.tax_basis||'НДС: см. оригинал',data.document_date?'Тарифы от '+data.document_date:'Дата в документе не определена',data.captured_at?'Получено '+new Date(data.captured_at).toLocaleDateString('ru-RU'):'',data.uploaded?'Из прайс-листа':'С официального сайта'].filter(Boolean).join(' · '):'';
  $('cityEmpty').hidden=!!rows.length;$('cityTableWrap').hidden=!rows.length;$('cityConditionsBox').hidden=!rows.length;
  $('cityRows').innerHTML=rows.map(r=>`<tr><th scope="row">${escapeHtml(r.weight)}${r.dimensions?`<details class="city-size"><summary>Габариты</summary>${escapeHtml(r.dimensions)}${r.pallets?' · паллеты: '+escapeHtml(r.pallets):''}</details>`:''}</th><td>${escapeHtml(r.volume||'см. габариты')}</td><td>${escapeHtml(fmt(r.pickup))}</td><td>${escapeHtml(fmt(r.delivery))}</td></tr>`).join('');
  $('cityConditions').textContent=data.conditions||'';$('cityOriginal').hidden=!data.source_file;
  $('cityOriginal').href='/api/city-prices/source?'+cityQuery();
}
async function loadCity(){
  if(!cityState.ready)return;
  stopCityMonitor();const seq=cityState.seq,query=cityQuery();
  localStorage.setItem('tariff-city-v64',JSON.stringify(citySelection()));
  renderCity({...citySelection(),rows:[],message:'Читаю сохранённые тарифы…'});
  const read=async()=>{
    try{
      const data=await getJSON('/api/city-prices?'+query);if(seq!==cityState.seq)return;
      renderCity(data);
      if(data.status==='running'&&state.workspace==='city')cityState.timer=setTimeout(read,1800);
    }catch(error){if(seq===cityState.seq)$('cityMessage').textContent=error.message;}
  };
  await read();
  if($('cityLibrary').open)loadCityFiles();
}
async function loadCityFiles(){
  const company=$('cityCompany').value;$('cityApply').disabled=true;
  try{
    const data=await getJSON('/api/price-documents');if(company!==$('cityCompany').value)return;
    const files=(data.files||[]).filter(f=>f.company===company);
    $('cityFile').innerHTML='<option value="">Выберите прайс-лист</option>'+files.map(f=>`<option value="${escapeHtml(f.id)}">${escapeHtml(f.original_filename)}</option>`).join('');
    $('cityFileHint').textContent=files.length?'Нужен городской раздел этого города. Межтерминальные цены не используются.':'Здесь доступны сохранённые прайсы с маршрутами и городским разделом, например полный PDF ДЛ или Excel Возовоза.';
  }catch(error){$('cityFileHint').textContent=error.message;}
}
async function refreshCity(fromLibrary=false){
  const selection=citySelection();if(fromLibrary&&!$('cityFile').value)return;
  const seq=++cityState.seq;clearTimeout(cityState.timer);$('cityRefresh').disabled=true;$('cityApply').disabled=true;
  try{
    const data=await getJSON('/api/city-prices/refresh',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...selection,...(fromLibrary?{document_id:$('cityFile').value}:{})})});
    if(seq!==cityState.seq)return;renderCity(data);
    // Keep already saved rows visible while polling a replacement.
    const poll=async()=>{try{const next=await getJSON('/api/city-prices?'+new URLSearchParams(selection));if(seq!==cityState.seq)return;renderCity(next);if(next.status==='running')cityState.timer=setTimeout(poll,1800);else if(next.status==='ready')toast('Городские тарифы сохранены.');}catch(error){if(seq===cityState.seq){$('cityMessage').textContent=error.message;$('cityRefresh').disabled=false;}}};
    cityState.timer=setTimeout(poll,1200);
  }catch(error){if(seq===cityState.seq){$('cityMessage').textContent=error.message;$('cityRefresh').disabled=false;$('cityApply').disabled=!$('cityFile').value;}}
}
$('cityRefresh').addEventListener('click',()=>refreshCity());$('cityApply').addEventListener('click',()=>refreshCity(true));
['citySelect','cityCompany'].forEach(id=>$(id).addEventListener('change',loadCity));
$('cityLibrary').addEventListener('toggle',()=>{if($('cityLibrary').open)loadCityFiles();});
$('cityFile').addEventListener('change',()=>{$('cityApply').disabled=!$('cityFile').value||cityState.data?.status==='running';});
