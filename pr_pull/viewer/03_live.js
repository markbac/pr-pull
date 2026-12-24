/* ---------- live mode (python pr_pull.py N --serve) ---------- */
function flash(text,err){
 const m=$('#msg');m.textContent=text;m.className=err?'err':'ok';m.style.display='block';
 clearTimeout(flash.t);flash.t=setTimeout(()=>{m.style.display='none'},10000);
}
async function call(path,body){
 let r;
 try{r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Token':D.live.token},body:JSON.stringify(body||{})})}
 catch(e){throw new Error('The local server is not running any more.')}
 const j=await r.json().catch(()=>({}));
 if(!r.ok)throw new Error(j.error||('HTTP '+r.status));
 return j;
}
function describe(d){
 if(d.kind==='reply'){const t=D.threads.find(x=>x.id===d.threadId);return 'Reply to thread #'+d.threadId+(t?' on '+t.path+(t.line?' line '+t.line:''):'')+(d.status?', set status: '+d.status:'')}
 return d.path?'New comment on '+d.path+(d.line?' line '+d.line+(d.endLine?'-'+d.endLine:''):' (whole file)')+' ('+itLabel(d.iter)+')':'New general comment on the '+prov().request;
}
function fillSelects(){
 if($('#cat')){const n=new Map();D.analysis.findings.forEach(f=>n.set(cat(f),(n.get(cat(f))||0)+1));if(!n.has(st.anf.cat))st.anf.cat='all';$('#cat').replaceChildren(el('option',{value:'all'},'All categories'),...[...n].sort().map(([c,k])=>el('option',{value:c},c+' ('+k+')')))}
 const opts=withBase=>[...(withBase?[0]:[]),...D.iterations.map(i=>i.id)].map(i=>el('option',{value:String(i)},itLabel(i)));
 $('#from').replaceChildren(...opts(true));$('#to').replaceChildren(...opts(false));
}
function setData(nd){
 const wasLatest=st.to===latestId();
 D=nd;prepAnalysis();sugCache=riskCache=null;addedCache.clear();
 if(typeof syncAnalysisMenu==='function')syncAnalysisMenu();
 if(wasLatest||!D.iterations.some(i=>i.id===st.to))st.to=latestId();
 if(st.from!==0&&!D.iterations.some(i=>i.id===st.from))st.from=0;
 if(st.file>=D.files.length)st.file=-1;
 fillSelects();render();
}
async function runCstdcheck(btn,openAnalysis){
 if(btn){btn.disabled=true;btn.textContent='Checking C standards...'}
 try{
  const nd=await call('/api/cstdcheck');
  if(openAnalysis)st.file=-3;
  setData(nd);
  const cs=nd.live&&nd.live.cstdcheck;
  if(cs&&cs.disabled){
   flash('C standards check is disabled by '+cs.disabled+'.',true);
   return;
  }
  const n=cs?cs.count:0;
  flash('C standards check complete: '+n+' finding'+(n===1?'':'s')+(cs&&cs.source?' ('+cs.source+')':'')+'.');
 }catch(e){flash(e.message,true);if(btn){btn.disabled=false;btn.textContent='Run C standards check'}}
}
async function quit(){
 if(!confirm('Stop the local server? Unposted drafts stay saved in this browser.'))return;
 try{await call('/api/quit')}catch(e){}
 document.body.replaceChildren(el('p',{style:'padding:20px'},'Server stopped. You can close this tab.'));
}
async function refreshNow(){
 try{
  const nd=await call('/api/refresh');setData(nd);
  const got=(nd.live&&nd.live.pulled)||[];
  $('#upd').style.display='none';
  flash(got.length?'Pulled from the server: '+got.join(', ')+'.':'Already up to date.');
 }catch(e){flash(e.message,true)}
}
/* Quietly ask the server whether the PR has moved on, and offer to pull. */
let seenKey='';
function showUpdates(items){
 const b=$('#upd');
 if(!items.length){b.style.display='none';return}
 b.replaceChildren(el('span',{},'New on the server: '+items.join(', ')+'. '),
  el('button',{class:'primary',onclick:refreshNow},'Pull now'),
  el('button',{onclick:()=>{seenKey=items.join('|');b.style.display='none'}},'Dismiss'));
 b.style.display='flex';
}
async function checkServer(manual){
 try{
  const r=await call('/api/changes'),key=r.items.join('|');
  if(manual||key!==seenKey)showUpdates(r.items);
  if(!r.items.length)seenKey='';
 }catch(e){}
}
const WATCHKEY='adopr-watch';
let watchTimer=null;
function watchSet(on){
 clearInterval(watchTimer);watchTimer=null;
 try{localStorage.setItem(WATCHKEY,on?'1':'0')}catch(e){}
 if(on){watchTimer=setInterval(()=>{if(document.visibilityState==='visible')checkServer(false)},60000);checkServer(false)}
}
function watchInit(){
 let on=true;try{on=localStorage.getItem(WATCHKEY)!=='0'}catch(e){}
 const box=$('#watch');box.checked=on;box.onchange=()=>watchSet(box.checked);
 document.addEventListener('visibilitychange',()=>{if(box.checked&&document.visibilityState==='visible')checkServer(false)});
 watchSet(on);
}
function livePanel(m){
 const P=prov();
 if(!D.live.hasWriteToken){
  const tok=el('input',{type:'password',placeholder:(P.separate_write_token?'Write token':'Access token'),style:'width:320px',autocomplete:'off'});
  const rem=el('input',{type:'checkbox'});
  m.append(el('div',{class:'ed'},el('p',{},P.token_hint),tok,' ',el('label',{},rem,' Remember on this computer'),' ',
   el('button',{onclick:async()=>{try{await call('/api/token',{token:tok.value,remember:rem.checked});D.live.hasWriteToken=true;flash('Token accepted.');render()}catch(e){flash(e.message,true)}}},'Use token')));
  return;
 }
 m.append(el('button',{class:'primary',onclick:()=>confirmPost(m)},'Review and post '+drafts.length+' to #'+D.pr.id),el('button',{onclick:()=>{D.live.hasWriteToken=false;render()}},'Use a different token'));
}
function confirmPost(m){
 const box=el('div',{class:'draft'},el('b',{},'About to post to #'+D.pr.id+' ('+D.pr.repo+') as the owner of the '+(prov().separate_write_token?'write ':'')+'token:'),
  el('ol',{},drafts.map(d=>el('li',{},describe(d),d.text?el('div',{class:'ct'},d.text):null))),
  el('button',{class:'primary',onclick:doPost},'Post now'),el('button',{onclick:render},'Cancel'));
 m.append(box);box.scrollIntoView();
}
async function doPost(){
 const batch=drafts.slice();
 try{
  const r=await call('/api/post',{drafts:batch.map(({error,...d})=>d)});
  const keep=[];
  batch.forEach((d,i)=>{const x=r.results[i];if(x.ok)return;d.error=x.error;if(x.partial)d.text='';keep.push(d)});
  drafts=keep;persist();
  setData(r.data);
  flash((batch.length-keep.length)+' posted'+(keep.length?', '+keep.length+' failed and kept in drafts':'.'),keep.length>0);
 }catch(e){flash(e.message,true)}
}

