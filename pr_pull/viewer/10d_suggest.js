/* ---------- suggested review comments (rule based, nothing leaves this page) ---------- */
const SUGKEY=KEY+'-sug';
let sug={dismissed:{},added:{}};try{sug=Object.assign(sug,JSON.parse(localStorage.getItem(SUGKEY)||'{}'))}catch(e){}
const saveSug=()=>{try{localStorage.setItem(SUGKEY,JSON.stringify(sug))}catch(e){}};
const SUG_RULES=[
 {k:'todo',t:'Unfinished marker',cm:true,re:/\b(TODO|FIXME|XXX|HACK)\b/,text:'This adds a TODO or FIXME marker. Is there a work item for it, and should it be dealt with before this is merged?'},
 {k:'hardcoded',t:'Hard-coded address',re:/https?:\/\/[^\s"')]+|\b\d{1,3}(?:\.\d{1,3}){3}\b/,text:'This hard-codes a URL or IP address. Should it come from configuration so it can differ between environments?'},
 {k:'commented',t:'Commented-out code',cm:true,re:/^\s*\/\/\s*(?:[\w.>\[\]*&-]+\s*(?:\([^)]*\)|=[^=].*)\s*;|\}|\{|if\s*\(|for\s*\(|while\s*\(|return\b.*;)\s*$/,text:'This looks like commented-out code. Can it be removed? Version control keeps the history.'},
 {k:'debug',t:'Debug output',lang:'c',re:/\b(printf|puts|OutputDebugString)\s*\(/,text:'Is this debug output meant to stay? If so, should it go through the project logging so it can be switched off in release builds?'},
 {k:'alloc',t:'Dynamic allocation',lang:'c',re:/\b(malloc|calloc|realloc)\s*\(/,text:'This allocates memory dynamically. Is that allowed on this target, and is the result checked for NULL and freed on every path?'},
 {k:'debug',t:'Debug output',lang:'py',re:/^\s*print\s*\(/,text:'Is this print meant to stay? If so, should it use the logging module so the level can be controlled?'}];
const langOfPath=p=>cLike(p)?'c':/\.py$/i.test(p)?'py':'';
/* Pure: added lines [{n,s}] of one file in, suggestions out. */
function lineRules(path,added){
 const out=[],lang=langOfPath(path),count={};
 for(const{n,s}of added){
  const t=s.trim();if(!t)continue;
  const isComment=/^(\/\/|\/\*|\*|#)/.test(t);
  for(const r of SUG_RULES){
   if(r.lang&&r.lang!==lang)continue;
   if(isComment&&!r.cm)continue;
   if(!r.re.test(s))continue;
   const key=r.k;count[key]=(count[key]||0)+1;
   if(count[key]<=8)out.push({kind:r.k,path,line:n,title:r.t,text:r.text,code:t.slice(0,160)});
  }
 }
 return out;
}
const addedCache=new Map();
function addedFor(f){
 if(addedCache.has(f.path))return addedCache.get(f.path);
 let out=[];
 if(!f.binary){
  const a=contentAt(f,0),b=contentAt(f,latestId());
  if(b!=null&&a!==b){
   const la=lines(a),lb=lines(b);
   if(la.length*lb.length<4e6)out=diff(la,lb,true,cLike(f.path)?sameTokens:null).filter(o=>o.t==='+'&&!o.rf).map(o=>({n:o.b,s:o.s}));
  }
 }
 addedCache.set(f.path,out);return out;
}
const PROTO=/^\s*(?:extern\s+)?[A-Za-z_][\w\s*]*[\s*]\w+\s*\([^;{]*\)\s*;/;
// Metric limits that a comparison with the target branch says this PR made worse, in functions it changed.
function worsenedMetrics(){
 const num=n=>String(Math.round(n*100)/100);
 return (D.analysis?D.analysis.findings:[]).filter(q=>q.metric&&q.func&&q.status==='worsened'&&inIter(q,latestId())).flatMap(q=>{
  const f=D.files.find(x=>x.path===q.path);if(!f)return[];
  // Comment on a changed line: GitHub refuses comments on lines outside the diff.
  const at=q.end?addedFor(f).find(o=>o.n>=q.line&&o.n<=q.end):{n:q.line,s:''};
  return at?[{kind:'metric',path:f.path,line:at.n,code:at.s.trim().slice(0,160),sub:q.metric,func:q.func,title:'Metric got worse',
   text:q.func+'(): '+(q.desc||q.msg)+', and this '+prov().request+' made it worse'+(q.value!=null&&q.limit!=null?' (it is now '+num(q.value)+', the limit is '+num(q.limit)+')':'')+'. Could it be simplified or split up?'}]:[];
 });
}
function structural(){
 const out=worsenedMetrics(),S=D.stats||{},ch=S.churn||{},cx=S.complexity||{},L=latestId();
 const said=new Set(out.filter(s=>s.sub==='cyclomatic_complexity').map(s=>s.path+'|'+s.func));
 D.files.forEach(f=>{
  const c=ch[f.path],x=cx[f.path];
  if(f.binary)return;
  if(c&&f.change==='edit'&&c.add===0&&c.del===0&&contentAt(f,0)!==contentAt(f,L))
   out.push({kind:'format',path:f.path,line:null,title:'Formatting-only change',text:'This file only has formatting changes (spacing, blank lines or line breaks). Could it be left out of this '+prov().request+' so the history and blame stay clean?'});
  if(x)(x.top||[]).forEach(t=>{if(t.cc>=15&&(t.was==null||t.cc>t.was)&&!said.has(f.path+'|'+t.name))out.push({kind:'complexity',path:f.path,line:null,title:'Complex function',text:t.name+'() has a cyclomatic complexity of '+t.cc+(t.was!=null?' (it was '+t.was+')':'')+'. Could it be split up, and is every branch covered by a test?'})});
  if(c&&c.rework>=40)out.push({kind:'rework',path:f.path,line:null,title:'Heavily reworked',text:'About '+c.rework+' lines in this file were changed again after the '+prov().iter+' that first touched them. Has the latest '+prov().iter+' been checked against the earlier comments?'});
  if(/\.(h|hpp)$/i.test(f.path)&&f.change==='edit'){
   const a=contentAt(f,0),b=contentAt(f,L);
   if(a!=null&&b!=null&&lines(a).length*lines(b).length<4e6&&diff(lines(a),lines(b),true).some(o=>o.t!==' '&&PROTO.test(o.s)))
    out.push({kind:'api',path:f.path,line:null,title:'Public declaration changed',text:'A function declaration in this header changed. Have all callers, the documentation and any other targets that include it been checked?'});
  }
 });
 D.threads.filter(t=>isOpenThread(t)&&t.path!=='(general)'&&t.line&&t.side!=='left'&&t.iter<L).forEach(t=>{
  const f=D.files.find(x=>x.path===t.path);if(!f||f.binary)return;
  const a=contentAt(f,t.iter),b=contentAt(f,L);if(a==null||b==null)return;
  const la=lines(a),lb=lines(b);if(la.length*lb.length>=4e6)return;
  const hit=diff(la,lb,true).some(o=>o.t==='-'&&o.a>=t.line&&o.a<=endOf(t));
  if(!hit)out.push({kind:'thread',path:t.path,line:null,title:'Comment may not be addressed',text:'Thread #'+t.id+': the lines it refers to have not changed since '+itLabel(t.iter)+'. Was it answered in the thread, or does it still need a change?'});
 });
 const codeRe=/\.(c|h|cc|cpp|hpp|py|js|ts|java|cs|go|rs)$/i,testRe=/(^|[\/_.-])(tests?|unittests?|spec)([\/_.-]|$)/i;
 const code=D.files.filter(f=>codeRe.test(f.path)&&!testRe.test(f.path)),tests=D.files.filter(f=>testRe.test(f.path));
 if(code.length&&!tests.length)out.push({kind:'tests',path:null,line:null,title:'No tests changed',text:'No test files changed in this '+prov().request+'. Is the new behaviour covered somewhere, or is a test worth adding?'});
 const lines2=Object.values(ch).reduce((n,c)=>n+c.add+c.del,0);
 if(lines2>1000)out.push({kind:'size',path:null,line:null,title:'Large '+prov().request,text:'This '+prov().request+' changes about '+lines2+' lines. Could it be split into smaller reviews, or reviewed in stages?'});
 return out;
}
let sugCache=null;
function sugAll(){
 if(sugCache)return sugCache;
 const out=[];
 D.files.forEach(f=>{if(f.change!=='delete')out.push(...lineRules(f.path,addedFor(f)))});
 out.push(...structural());
 out.forEach(s=>{s.id=[s.kind,s.path||'',s.line||'',s.text.length,...(s.sub?[s.sub]:[])].join('|')});
 return sugCache=out;
}
const sugOpen=()=>sugAll().filter(s=>!sug.dismissed[s.id]&&!sug.added[s.id]);
function sugCard(s){
 const ta=el('textarea',{rows:'2'});ta.value=s.text;
 const f=s.path?D.files.find(x=>x.path===s.path):null;
 const done=!!sug.added[s.id],gone=!!sug.dismissed[s.id];
 return el('div',{class:'sug'+(done||gone?' done':'')},
  el('div',{},el('span',{class:'pill'},s.title),' ',s.line?el('span',{class:'mut'},'line '+s.line):null,
   s.code?el('div',{},el('code',{class:'code'},s.code)):null),
  ta,
  el('div',{},
   done?el('span',{class:'mut'},'Added to drafts. '):el('button',{class:'primary',onclick:()=>{
    const t=ta.value.trim();if(!t)return;
    sug.added[s.id]=1;saveSug();
    addDraft(s.path?{kind:'new',path:s.path,line:s.line,endOffset:s.line?Math.max(2,(s.code||'').length+1):undefined,iter:latestId(),tid:f&&f.tid,text:t}:{kind:'new',path:null,text:t});
   }},'Add to drafts'),
   f&&s.line?el('button',{onclick:()=>{st.file=D.files.indexOf(f);st.tab='diff';st.from=0;st.to=latestId();st.focus={side:'b',line:s.line};render()}},'Go to code'):null,
   f&&!s.line?el('button',{onclick:()=>{st.file=D.files.indexOf(f);st.tab='diff';st.from=0;st.to=latestId();render()}},'Open file'):null,
   gone?el('button',{onclick:()=>{delete sug.dismissed[s.id];saveSug();render()}},'Restore'):done?null:el('button',{onclick:()=>{sug.dismissed[s.id]=1;saveSug();render()}},'Dismiss')));
}
const SUG_KINDS={todo:'Unfinished markers',hardcoded:'Hard-coded addresses',commented:'Commented-out code',debug:'Debug output',alloc:'Dynamic allocation',format:'Formatting-only changes',complexity:'Complex functions',metric:'Metrics that got worse',rework:'Heavily reworked files',api:'Public declarations',thread:'Comments possibly not addressed',tests:'Missing tests',size:'PR size'};
const sugKindLabel=k=>k==='size'?prov().request+' size':(SUG_KINDS[k]||k);
let sugKind='all',sugShowDone=false;
function suggestView(m){
 m.append(el('h2',{},'Suggested comments'),
  el('p',{class:'mut'},'Rule-based hints from the code in this '+prov().request+' (added lines, complexity, worsened metrics, churn and open threads). Nothing is sent anywhere. They are prompts to look, not verdicts: edit the wording, then add to drafts, or dismiss.'));
 const all=sugAll(),shown=all.filter(s=>(sugKind==='all'||s.kind===sugKind)&&(sugShowDone||(!sug.dismissed[s.id]&&!sug.added[s.id])));
 const kinds=[...new Set(all.map(s=>s.kind))];
 const sel=el('select',{onchange:e=>{sugKind=e.target.value;render()}},el('option',{value:'all'},'All kinds ('+all.length+')'),...kinds.map(k=>el('option',{value:k,...(k===sugKind?{selected:''}:{})},sugKindLabel(k)+' ('+all.filter(s=>s.kind===k).length+')')));
 const cb=el('input',{type:'checkbox',...(sugShowDone?{checked:''}:{}),onchange:e=>{sugShowDone=e.target.checked;render()}});
 m.append(el('div',{class:'filters'},el('label',{},'Show ',sel),el('label',{},cb,' Include dismissed and added'),el('span',{class:'mut'},sugOpen().length+' open')));
 if(!shown.length)m.append(el('p',{},all.length?'Nothing left to look at here.':'Nothing to suggest for this '+prov().request+'.'));
 let cur=null;
 shown.sort((a,b)=>(a.path||'').localeCompare(b.path||'')||(a.line||0)-(b.line||0)).forEach(s=>{
  const key=s.path||'Whole '+prov().request;
  if(key!==cur){cur=key;m.append(el('h4',{class:'fh'},key))}
  m.append(sugCard(s));
 });
}
