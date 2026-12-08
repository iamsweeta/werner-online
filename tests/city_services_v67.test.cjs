const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'..'),pause=ms=>new Promise(r=>setTimeout(r,ms));
async function until(f){for(let i=0;i<200;i++){if(f())return;await pause(10);}throw Error('UI timeout');}
(async()=>{
 const dom=new JSDOM(fs.readFileSync(path.join(root,'static/index.html'),'utf8'),{url:'http://localhost:8423',runScripts:'outside-only'}),w=dom.window,$=id=>w.document.getElementById(id);
 w.AbortController=AbortController;Object.defineProperty(w,'innerWidth',{value:375});
 const errors=[];w.addEventListener('error',e=>errors.push(e.message));
 const profiles=[{id:'w001',weight_kg:1,label:'до 1 кг',range_weight:'0–1 кг'},{id:'w050',weight_kg:50,label:'до 50 кг',range_weight:'40–50 кг'},{id:'w100',weight_kg:100,label:'до 100 кг',range_weight:'до 100 кг'}];
 const companies=[{id:'ПЭК',label:'ПЭК'},{id:'CTSgroup',label:'CTSGroup'}];
 let equalOnly=false;
 const item=(company,service,p)=>{const price=company==='CTSgroup'||equalOnly?860:service==='delivery'?2300:1100;return {company,company_label:company==='CTSgroup'?'CTSGroup':company,status:'ok',price,comparison_value:price,city_rate_per_kg:p.weight_kg>=100?price/p.weight_kg:null,city_service:service,service_scope:company==='CTSgroup'?'joint':'separate'};};
 const view=service=>({comparison:{city:'Москва',origin:'Москва',destination:'Москва',service,profile_id:'w100',city_services_equal:equalOnly,items:companies.map(c=>item(c.id,service,profiles[2]))},matrix:{city:'Москва',service,profiles:profiles.map(p=>({profile:p,items:companies.map(c=>item(c.id,service,p))}))},service_summary:{has_prices:true,identical:equalOnly,different_companies:equalOnly?[]:['ПЭК']},sources:companies,job:{status:'idle'}});
 let hold=false,reject=false,replies=[],opened=[];
 w.open=url=>opened.push(url);
 w.fetch=async url=>{
  const u=new URL(url,w.location.href),p=u.pathname;let d;
  if(p==='/api/options')d={route_view:true,origins:['Москва'],destinations:['Казань'],all_origins:['Москва','Казань'],selected_origin:'Москва',selected_destination:'Казань',companies,profiles,integrations:[]};
  else if(p==='/api/route-view')d={comparison:{origin:'Москва',destination:'Казань',profile_id:'w100',items:[]},matrix:{profiles:profiles.map(profile=>({profile,items:[]}))}};
  else if(p==='/api/active-collect'||p==='/api/bulk')d={status:'idle'};
  else if(p==='/api/bulk/plan')d={routes:254,companies:17,checks:4318,export_parts:1};
  else if(p==='/api/bulk/history')d={jobs:[]};
  else if(p==='/api/price-documents'||p==='/api/route-documents')d={files:[]};
  else if(p==='/api/storage')d={files:0,bytes:0};
  else if(p==='/api/city/view'){
   if(reject)return {ok:false,status:503,headers:{get:()=>null},json:async()=>({detail:'Тест: источник недоступен'})};
   d=view(u.searchParams.get('service'));if(hold)await new Promise(r=>replies.push(r));
  }else throw Error('Unexpected '+url);
  return {ok:true,status:200,headers:{get:()=>null},json:async()=>d};
 };
 w.eval(['workspace.js','app.js','city.js'].map(f=>fs.readFileSync(path.join(root,'static',f),'utf8')).join('\n').replaceAll('window.location.href=', 'window.__navigation='));
 await until(()=>$('matrixBody').rows.length===3);
 $('cityTab').click();await until(()=>$('summaryRoute').textContent.includes('Доставка'));
 $('cityService').value='pickup';$('cityService').dispatchEvent(new w.Event('change'));await until(()=>$('summaryRoute').textContent.includes('Забор'));
 assert.match($('matrixBody').textContent,/1\s?100 ₽/);assert.match($('cityScopeNote').textContent,/цены различаются/);
 const change=service=>{$('cityService').value=service;$('cityService').dispatchEvent(new w.Event('change'));};
 hold=true;change('delivery');assert.equal($('matrixBody').rows.length,0);assert.equal($('rateChart').textContent,'');assert.equal($('exportButton').disabled,true);
 await until(()=>replies.length===1);hold=false;replies.shift()();await until(()=>$('summaryRoute').textContent.includes('Доставка'));
 assert.match($('matrixBody').textContent,/2\s?300 ₽/);assert.doesNotMatch($('matrixBody').textContent,/1\s?100 ₽/);
 $('graphScopeSelect').value='large';$('graphScopeSelect').dispatchEvent(new w.Event('change'));
 assert.match($('rateChart').textContent,/23/);assert.ok(Number($('rateChart').querySelector('svg').getAttribute('viewBox').split(' ')[2])<=375);
 $('exportButton').click();assert.match(w.__navigation,/service=delivery/);
 reject=true;change('pickup');await until(()=>$('cityMessage').textContent.includes('недоступен'));
 assert.equal($('matrixBody').rows.length,0);assert.equal($('rateChart').textContent,'');assert.equal($('exportButton').disabled,true);
 reject=false;hold=true;change('delivery');await until(()=>replies.length===1);hold=false;change('pickup');await until(()=>$('summaryRoute').textContent.includes('Забор')&&$('matrixBody').rows.length===3);
 replies.shift()();await pause(30);assert.match($('matrixBody').textContent,/1\s?100 ₽/);assert.doesNotMatch($('matrixBody').textContent,/2\s?300 ₽/);
 equalOnly=true;change('delivery');await until(()=>$('cityServiceOptions').hidden&&$('matrixBody').rows.length===3);assert.match($('cityScopeNote').textContent,/цена обеих услуг одинакова/);
 equalOnly=false;change('pickup');await until(()=>!$('cityServiceOptions').hidden&&$('matrixBody').textContent.match(/1\s?100/));
 assert.deepEqual(errors,[]);w.close();console.log('PASS 67: independent city services, shared-price note, fresh chart/export, failed and out-of-order requests never show previous service prices; 375px layout');
})().catch(e=>{console.error(e);process.exit(1)});
