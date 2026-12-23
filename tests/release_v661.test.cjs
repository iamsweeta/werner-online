const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{spawnSync}=require('node:child_process'),{JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'..'),pause=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
 const fixture=spawnSync(process.env.PYTHON||'python',['tests/baikal_view_fixture.py'],{cwd:root,encoding:'utf8'});
 assert.equal(fixture.status,0,fixture.stderr);const data=JSON.parse(fixture.stdout);
 const dom=new JSDOM(fs.readFileSync(path.join(root,'static/index.html'),'utf8'),{url:'http://localhost:8423',runScripts:'outside-only'}),w=dom.window,$=id=>w.document.getElementById(id);
 Object.defineProperty(w,'innerWidth',{value:375});w.AbortController=AbortController;
 const errors=[];w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async url=>{
  const p=new URL(url,w.location.href).pathname;let d;
  if(p==='/api/options')d=data.options;
  else if(p==='/api/route-view')d=data.view;
  else if(p==='/api/active-collect'||p==='/api/bulk')d={status:'idle'};
  else if(p==='/api/bulk/plan')d={routes:254,companies:17,checks:4318,export_parts:1};
  else if(p==='/api/bulk/history')d={jobs:[]};
  else if(p==='/api/price-documents'||p==='/api/route-documents')d={files:[]};
  else if(p==='/api/storage')d={files:0,bytes:0};
  else throw Error('Unexpected endpoint '+url);
  return {ok:true,status:200,json:async()=>d};
 };
 w.eval(['workspace.js','app.js','city.js'].map(f=>fs.readFileSync(path.join(root,'static',f),'utf8')).join('\n'));
 for(let i=0;i<400&&$('matrixBody').rows.length!==29;i++)await pause(10);
 assert.equal($('matrixBody').rows.length,29);
 assert.match($('matrixBody').textContent,/≈ 30[,.]29 ₽\/кг/);
 assert.match($('matrixBody').textContent,/расчётная/);
 assert.match($('rateChart').textContent,/500/); // small range is still RUB/shipment
 $('graphScopeSelect').value='large';$('graphScopeSelect').dispatchEvent(new w.Event('change'));
 assert.match($('rateChart').textContent,/30[,.]29/);
 assert.match($('graphLegend').querySelector('[data-company="Байкал Сервис"]').textContent,/расчётная/);
 assert.match($('graphDescription').textContent,/расчётная/);
 $('mobileCompanySelect').value='Байкал Сервис';$('mobileCompanySelect').dispatchEvent(new w.Event('change'));
 assert.match($('mobileMatrixBody').querySelector('.rate-help').textContent,/Калькулятор Байкал Сервиса.*÷.*кг/);
 assert.match($('mobileMatrixBody').textContent,/≈ 30[,.]29/);
 assert.ok(Number($('rateChart').querySelector('svg').getAttribute('viewBox').split(' ')[2])<=375);
 assert.deepEqual(errors,[]);w.close();console.log('PASS 66.1: saved Baikal response -> API -> marked calculated kg table/chart/mobile, small shipment units retained');
})().catch(e=>{console.error(e);process.exit(1)});
