const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{spawnSync}=require('node:child_process'),{JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'..'),pause=ms=>new Promise(r=>setTimeout(r,ms));
async function until(f){for(let i=0;i<400;i++){if(f())return;await pause(10);}throw Error('UI timeout');}
(async()=>{
 const fixture=spawnSync(process.env.PYTHON||'python',['tests/dellin_view_fixture.py'],{cwd:root,encoding:'utf8'});
 assert.equal(fixture.status,0,fixture.stderr);const data=JSON.parse(fixture.stdout);
 const dom=new JSDOM(fs.readFileSync(path.join(root,'static/index.html'),'utf8'),{url:'http://localhost:8423',runScripts:'outside-only'}),w=dom.window,$=id=>w.document.getElementById(id);
 w.AbortController=AbortController;w.HTMLDialogElement.prototype.showModal=function(){this.open=true};w.HTMLDialogElement.prototype.close=function(){this.open=false};
 Object.defineProperty(w,'innerWidth',{value:375});let applied=false;const errors=[];w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async(url,request={})=>{
  const p=new URL(url,w.location.href).pathname;let d;
  if(p==='/api/options')d=data.options;
  else if(p==='/api/route-view')d=applied?data.after:data.before;
  else if(p==='/api/import/commit'){applied=true;d=data.receipt;}
  else if(p==='/api/active-collect'||p==='/api/bulk')d={status:'idle'};
  else if(p==='/api/bulk/plan')d={routes:254,companies:17,checks:4318,export_parts:1};
  else if(p==='/api/bulk/history')d={jobs:[]};
  else if(p==='/api/price-documents')d={files:applied?data.files:[]};
  else if(p==='/api/route-documents')d={files:[]};
  else if(p==='/api/storage')d={files:applied?1:0,bytes:206096};
  else throw Error('Unexpected endpoint '+url);
  return {ok:true,status:200,json:async()=>d};
 };
 w.eval(['workspace.js','app.js','city.js'].map(f=>fs.readFileSync(path.join(root,'static',f),'utf8')).join('\n')+"\nwindow.prepareDl=function(){state.hiddenGraphCompanies.add('ДЛ');state.liveOnly=true;state.includeImports=false;importsState.token='test';importsState.jobId=null;importsState.route={origin:'Санкт-Петербург',destination:'Москва'};};");
 await until(()=>$('matrixBody').rows.length===29);
 assert.equal($('graphLegend').querySelector('[data-company="ДЛ"]').disabled,true);
 // Previous UI filters must not hide an explicitly applied document.
 w.prepareDl();
 $('importCompany').innerHTML='<option>ДЛ</option>';$('importConfirmed').checked=true;$('importDialog').showModal();
 await w.eval('applyImport()');
 assert.equal(applied,true);assert.match($('importMessage').textContent,/применён/);
 const legend=$('graphLegend').querySelector('[data-company="ДЛ"]');
 assert.equal(legend.disabled,false);assert.equal(legend.classList.contains('hidden-series'),false);
 assert.match($('matrixBody').textContent,/610 ₽/);assert.match($('rateChart').textContent,/610/);
 $('graphScopeSelect').value='large';$('graphScopeSelect').dispatchEvent(new w.Event('change'));
 assert.match($('rateChart').textContent,/14[,.]9/);assert.match($('matrixBody').textContent,/14[,.]9 ₽\/кг/);
 assert.ok(Number($('rateChart').querySelector('svg').getAttribute('viewBox').split(' ')[2])<=375);
 assert.deepEqual(errors,[]);w.close();console.log('PASS 66: actual DL PDF -> API -> apply feedback -> visible table and both chart modes at 375px');
})().catch(e=>{console.error(e);process.exit(1)});
