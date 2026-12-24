/* ---------- checklist, risky areas, notes and the exported summary ---------- */
const CHKKEY=KEY+'-chk',TPLKEY='adopr-checklist-template';
const DEFAULT_ITEMS=[
 ['desc','Description explains what changed and why'],['tests','Tests added or updated'],['docs','Documentation updated'],
 ['build','Build and static analysis clean'],['secrets','No secrets, keys or credentials added'],
 ['risk','Risky areas looked at'],['threads','Comment threads resolved or answered'],['scope','No unrelated changes']];
let chk={done:{},notes:'',items:null};
try{chk=Object.assign(chk,JSON.parse(localStorage.getItem(CHKKEY)||'{}'))}catch(e){}
if(!chk.items){try{chk.items=JSON.parse(localStorage.getItem(TPLKEY)||'null')}catch(e){}}
if(!chk.items)chk.items=DEFAULT_ITEMS.map(([id,t])=>({id,t}));
const saveChk=()=>{try{localStorage.setItem(CHKKEY,JSON.stringify(chk))}catch(e){}};

const RISK=[
 [/(crypto|cert|secret|passw|credential|keystore|(^|[\/_.-])keys?([\/_.-]|$)|auth)/i,'security related'],
 [/(boot|startup|linker|\.ld$|\.icf$|\.lds$|scatter)/i,'boot or linker'],
 [/(cmake|makefile|\.mk$|azure-pipelines|\.ya?ml$|dockerfile|\.gradle|package\.json|requirements.*\.txt)/i,'build or pipeline'],
 [/(config|settings|\.ini$|\.cfg$|\.env)/i,'configuration']];
const SECRET=[[/-----BEGIN [A-Z ]*PRIVATE KEY-----/,'private key block'],[/(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*["'][^"'\s]{4,}["']/i,'hard-coded credential']];
// The 2024 CWE Top 25, the edition CodeLens reports against.
const TOP25=new Set([79,787,89,352,22,125,78,416,862,434,94,20,77,287,269,502,200,863,918,119,476,798,190,400,306].map(n=>'CWE-'+n));
let riskCache=null;
function riskyFiles(){
 if(riskCache)return riskCache;
 const out=[];
 D.files.forEach(f=>{
  const why=[];
  for(const[re,l]of RISK)if(re.test(f.path))why.push(l);
  if(f.change==='delete')why.push('file deleted');
  if(!f.binary){
   const add=addedFor(f).map(o=>o.s).join('\n');
   if(add)for(const[re,l]of SECRET)if(re.test(add))why.push(l+' added');
  }
  const weak=D.analysis?D.analysis.findings.filter(q=>q.path===f.path&&inIter(q,latestId())&&q.status!=='unchanged').flatMap(q=>q.cwe||[]).filter(c=>TOP25.has(c)):[];
  if(weak.length)why.push('security weakness ('+[...new Set(weak)].join(', ')+')');
  if(why.length)out.push({f,why:[...new Set(why)],secret:why.some(w=>/added$/.test(w))});
 });
 return riskCache=out;
}
function autoHint(id){
 const files=D.files,ch=(D.stats&&D.stats.churn)||{};
 if(id==='desc'){const n=(D.pr.description||'').trim().length;return n<40?'Description is '+(n?'short ('+n+' characters)':'empty'):null}
 if(id==='tests'){const n=files.filter(f=>/(^|[\/_.-])(tests?|unittests?|spec)([\/_.-]|$)/i.test(f.path)).length;return n?n+' changed file'+(n>1?'s look':' looks')+' like tests':'No changed file looks like a test'}
 if(id==='docs'){const n=files.filter(f=>/\.(md|rst|txt|adoc)$|(^|\/)docs?\//i.test(f.path)).length;return n?n+' documentation file'+(n>1?'s':'')+' changed':'No documentation files changed'}
 if(id==='build'){if(!D.analysis)return 'No analysis loaded';const fs=D.analysis.findings.filter(f=>inIter(f,latestId()));const nw=fs.filter(f=>f.status==='new').length,hi=fs.filter(f=>f.status==='new'&&f.sev==='error').length;return nw+' new finding'+(nw===1?'':'s')+(hi?', '+hi+' high severity':'')}
 if(id==='secrets'){const s=riskyFiles().filter(r=>r.secret);return s.length?'Possible secrets in '+s.map(r=>r.f.path).join(', '):'No secret-like text found in added lines (a simple scan, not a guarantee)'}
 if(id==='risk'){const n=riskyFiles().length;return n?n+' file'+(n>1?'s':'')+' flagged below':'None flagged'}
 if(id==='threads'){const n=D.threads.filter(isOpenThread).length;return n+' '+prov().open_label+' thread'+(n===1?'':'s')}
 if(id==='scope'){const big=Object.entries(ch).filter(([,c])=>c.add+c.del>=300).length;return big?big+' file'+(big>1?'s':'')+' with 300+ changed lines':null}
 return null;
}
function checklistPanel(m){
 const left=D.files.filter(f=>revState(f)!=='yes');
 m.append(el('h3',{},'Review checklist'),el('p',{class:'mut'},'Ticks and notes are kept in this browser for this '+prov().request+'. Hints are automatic and only advise.'));
 const ul=el('ul',{class:'chk'});
 chk.items.forEach(it=>{
  const h=autoHint(it.id);
  ul.append(el('li',{},el('label',{},el('input',{type:'checkbox',...(chk.done[it.id]?{checked:''}:{}),onclick:e=>{chk.done[it.id]=e.target.checked;saveChk()}}),' '+it.t),
   chk.items.length>0?el('button',{class:'danger',title:'Remove this item',style:'margin-left:8px;padding:0 7px',onclick:()=>{chk.items=chk.items.filter(x=>x!==it);delete chk.done[it.id];saveChk();render()}},'×'):null,
   h?el('div',{class:'hint'},h):null));
 });
 m.append(ul);
 const add=el('input',{type:'text',placeholder:'Add your own item',style:'width:260px'});
 const addIt=()=>{const t=add.value.trim();if(!t)return;chk.items.push({id:'c'+Date.now(),t});saveChk();render()};
 add.onkeydown=e=>{if(e.key==='Enter')addIt()};
 m.append(el('div',{},add,el('button',{onclick:addIt},'Add'),
  el('button',{title:'Use this list for every '+prov().request+' you open in this browser',onclick:()=>{try{localStorage.setItem(TPLKEY,JSON.stringify(chk.items));flash('Saved as your default checklist.')}catch(e){flash('Could not save.',true)}}},'Save as my default'),
  el('button',{onclick:()=>{chk.items=DEFAULT_ITEMS.map(([id,t])=>({id,t}));saveChk();render()}},'Reset list')));
 const rk=riskyFiles();
 m.append(el('h4',{},'Risky areas'));
 m.append(rk.length?tbl(['File','Why'],rk.map(r=>el('tr',{},el('td',{},fileLink(r.f.path,()=>{st.file=D.files.indexOf(r.f);st.tab='diff';st.from=0;st.to=latestId();render()})),el('td',{},r.why.join(', '))))):el('p',{class:'mut'},'No file names, added lines or findings matched the risk patterns.'));
 m.append(el('h4',{},'Still to review ('+left.length+')'));
 m.append(left.length?el('p',{},...left.slice(0,25).flatMap((f,i)=>[i?', ':'',el('a',{href:'#',title:f.path,onclick:e=>{e.preventDefault();st.file=D.files.indexOf(f);st.tab='diff';render()}},splitPath(f.path)[1])]),left.length>25?' and '+(left.length-25)+' more':''):el('p',{},'Every file is ticked as reviewed.'));
 const ta=el('textarea',{class:'notes',rows:'4',placeholder:'Your review notes (included in the exported summary)'});ta.value=chk.notes||'';ta.oninput=()=>{chk.notes=ta.value;saveChk()};
 m.append(el('h4',{},'Notes'),ta,el('div',{style:'margin-top:6px'},el('button',{class:'primary',onclick:downloadSummary},'Download summary (.md)'),el('button',{onclick:copySummary},'Copy summary')));
}
const mdc=s=>String(s==null?'':s).replace(/\|/g,'\\|').replace(/\r?\n/g,' ');
const clip=(s,n)=>{s=String(s||'').replace(/\s+/g,' ').trim();return s.length>n?s.slice(0,n-1)+'...':s};
function analyserSummaryText(){
 const ab=D.about;if(!ab||!ab.analysers)return '';
 const ran=ab.analysers.filter(a=>a.status==='ran');
 const parts=[];
 if(ab.cstdcheck_ran||(D.live&&D.live.cstdcheck&&D.live.cstdcheck.ran))parts.push('cstdcheck (built-in)');
 ran.forEach(a=>parts.push(a.name+' '+(a.version||'unknown')));
 return parts.join(', ');
}
function summaryMd(){
 const p=D.pr,P=prov(),ch=(D.stats&&D.stats.churn)||{},L=[];
 const rv=D.files.filter(f=>revState(f)==='yes').length;
 const ab=D.about||{};
 const toolLine=D.tool?'- Produced by pr_pull '+D.tool.version+' ('+D.tool.date+')'+(ab.python?', Python '+ab.python:''):'';
 const anLine=analyserSummaryText();
 L.push('# Review summary: '+P.request+' '+p.id+' '+p.title,'');
 L.push('- Repository: '+p.repo,'- Author: '+p.author,'- Branches: '+p.source+' -> '+p.target,'- Status: '+p.status,
  '- '+cap(P.iters)+': '+D.iterations.length+' (reviewing up to '+P.iter+' '+latestId()+')','- Date of summary: '+new Date().toISOString().slice(0,10),
  '- Files reviewed: '+rv+' of '+D.files.length);
 if(toolLine)L.push(toolLine);
 if(anLine)L.push('- Local analysers: '+anLine);
 L.push('');
 L.push('## Checklist','');chk.items.forEach(it=>{const h=autoHint(it.id);L.push('- ['+(chk.done[it.id]?'x':' ')+'] '+it.t+(h?' ('+h+')':''))});L.push('');
 if((chk.notes||'').trim())L.push('## Notes','',chk.notes.trim(),'');
 const rk=riskyFiles();if(rk.length){L.push('## Risky areas','');rk.forEach(r=>L.push('- '+r.f.path+': '+r.why.join(', ')));L.push('')}
 const act=D.threads.filter(isOpenThread);
 L.push('## Open comment threads ('+act.length+')','');
 act.forEach(t=>{const c=t.comments[0]||{};L.push('- '+(t.path==='(general)'?'General':t.path+(t.line?':'+t.line:''))+' (#'+t.id+', '+(c.a||'')+'): '+clip(c.t,200))});if(!act.length)L.push('- None');L.push('');
 if(drafts.length){L.push('## My draft comments ('+drafts.length+')','');drafts.forEach(d=>L.push('- '+(d.kind==='reply'?'Reply to #'+d.threadId:(d.path||'General')+(d.line?':'+d.line:''))+': '+clip(d.text,300)));L.push('')}
 if(D.analysis){const fs=D.analysis.findings.filter(f=>inIter(f,latestId())&&f.status==='new').sort((a,b)=>({error:0,warning:1,note:2}[a.sev]-({error:0,warning:1,note:2}[b.sev])));
  L.push('## New static analysis findings ('+fs.length+')','');fs.slice(0,30).forEach(f=>L.push('- '+f.sev+' '+(f.path||'(no file)')+(f.line?':'+f.line:'')+' '+(f.rule||'')+' '+clip(f.msg,160)));
  if(fs.length>30)L.push('- and '+(fs.length-30)+' more');if(!fs.length)L.push('- None');
  if(baselineCounts(latestId()))L.push('- Compared with the baseline: '+baselineCounts(latestId()));L.push('')}
 L.push('## Files','','| File | Change | Lines | Reviewed | Threads | '+cap(P.open_label)+' |','| --- | --- | --- | --- | --- | --- |');
 D.files.forEach(f=>{const c=ch[f.path],ts=threadsFor(f.path);L.push('| '+mdc(f.path)+' | '+f.change+' | '+(c?'+'+c.add+' -'+c.del:'')+' | '+(revState(f)==='yes'?'yes':revState(f)==='stale'?'changed since':'no')+' | '+ts.length+' | '+ts.filter(isOpenThread).length+' |')});
 return L.join('\n')+'\n';
}
function downloadSummary(){
 const blob=new Blob([summaryMd()],{type:'text/markdown'});
 const a=el('a',{href:URL.createObjectURL(blob),download:'review-'+D.pr.id+'.md'});document.body.append(a);a.click();a.remove();
}
async function copySummary(){try{await navigator.clipboard.writeText(summaryMd());flash('Summary copied.')}catch(e){flash('Copy was blocked, use Download instead.',true)}}
