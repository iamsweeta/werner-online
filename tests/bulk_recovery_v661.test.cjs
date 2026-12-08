const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'..'),pause=ms=>new Promise(r=>setTimeout(r,ms));
async function until(f){for(let i=0;i<500;i++){if(f())return;await pause(5);}throw Error('UI timeout');}
(async()=>{
 const dom=new JSDOM(fs.readFileSync(path.join(root,'static/index.html'),'utf8'),{url:'http://localhost:8423',runScripts:'outside-only'}),w=dom.window,$=id=>w.document.getElementById(id);
 w.AbortController=AbortController;
 let clock=Date.now(),enabled=false,calls=0,activeRequests=0,maxActive=0,posts=0;
 const times=[],realTimeout=w.setTimeout.bind(w);w.Date.now=()=>clock;
 w.setTimeout=(fn,ms,...a)=>realTimeout(()=>{clock+=ms;fn(...a);},ms>=5000&&ms!==20000?1:ms);
 const profile={id:'w100',weight_kg:100,range_weight:'до 100 кг',label:'до 100 кг'};
 const job={job_id:'seven-hour-job',status:'done',total_routes:254,completed_routes:254,total_checks:4318,completed_checks:4318,companies:['Werner'],outcomes:{complete:4318},percent:100,recent:[],poll_after_ms:10000};
 w.fetch=async(url,request={})=>{
  const p=new URL(url,w.location.href).pathname;let d;
  if(request.method==='POST')posts++;
  if(p==='/api/options')d={route_view:true,origins:['Москва'],destinations:['Казань'],all_origins:['Москва','Казань'],selected_origin:'Москва',selected_destination:'Казань',companies:[{id:'Werner',label:'Werner'}],profiles:[profile],integrations:[]};
  else if(p==='/api/route-view')d={comparison:{origin:'Москва',destination:'Казань',profile_id:'w100',items:[],range_weight:'до 100 кг'},matrix:{profiles:[]}};
  else if(p==='/api/active-collect'||p==='/api/bulk')d={status:'idle'};
  else if(p==='/api/bulk/plan')d={routes:254,companies:17,checks:4318,export_parts:1};
  else if(p==='/api/bulk/history')d={jobs:[{...job,scope:'reference',created_at:'2026-12-04T10:00:00Z'}]};
  else if(p==='/api/price-documents'||p==='/api/route-documents')d={files:[]};
  else if(p==='/api/storage')d={files:0,bytes:0};
  else if(p==='/api/bulk/seven-hour-job'){
   assert.ok(enabled);calls++;times.push(clock);activeRequests++;maxActive=Math.max(maxActive,activeRequests);
   await pause(2);activeRequests--;
   if(calls<=6)return {ok:false,status:429,headers:{get:()=>calls===1?'120':null},json:async()=>({})};
   if(calls===7)return {ok:false,status:502,headers:{get:()=>null},json:async()=>({})};
   d={...job,export_status:'ready',download_url:'/api/bulk/seven-hour-job/download'};
  }else throw Error('Unexpected '+url);
  return {ok:true,status:200,json:async()=>d};
 };
 w.eval(['workspace.js','app.js','city.js'].map(f=>fs.readFileSync(path.join(root,'static',f),'utf8')).join('\n')+'\nwindow.beginRecovery=async function(){state.workspace="bulk";await loadBulkHistory();document.querySelector("[data-history-job]").click();monitorBulk("seven-hour-job");};');
 await until(()=>!$('bulkStartButton').disabled);enabled=true;
 w.beginRecovery();
 await until(()=>calls>=8&&$('bulkDownload').hasAttribute('href'));
 assert.equal(maxActive,1,'one monitor per job even when started twice');
 assert.equal(calls,8,'six 429 and one 502 recover without abandoning the saved job');
 assert.ok(times[1]-times[0]>=120000,'Retry-After 120 seconds is honored');
 assert.ok(times[2]-times[1]>=60000,'missing Retry-After uses at least a minute');
 assert.equal($('bulkDownload').getAttribute('href'),'/api/bulk/seven-hour-job/download');
 assert.equal(posts,1,'only initial route-plan POST, no repeated collection or export');
 assert.doesNotMatch($('bulkStatus').textContent,/Обновите страницу для подключения/);
 w.close();console.log('PASS 66.1: six HTTP 429 + 502, Retry-After/backoff, one monitor, ready download restored without new collection');
})().catch(e=>{console.error(e);process.exit(1)});
