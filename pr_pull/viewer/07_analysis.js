/* ---------- static analysis findings ---------- */
const cat=f=>{if(f.category&&!f.standard)return f.category;const r=f.rule||'';if(/^MISRA/i.test(r))return 'MISRA';if(/^CERT/i.test(r))return 'CERT';if(/^AUTOSAR/i.test(r))return 'AUTOSAR';if(f.tool==='C-STAT')return 'C-STAT other';return f.standard||f.tool||'Build and compiler'};
const showOk=f=>st.show==='all'||(st.show==='worsened'?f.status==='worsened':!f.status||f.status==='new'||(st.show==='changed'&&(f.status==='changed'||f.status==='worsened')));
const sevOk=f=>(st.anf.cat==='all'||cat(f)===st.anf.cat)&&showOk(f)&&(st.anf.sev==='all'||(st.anf.sev==='error'?f.sev==='error':f.sev!=='note'));
const hasStatus=()=>!!D.analysis&&D.analysis.findings.some(f=>f.status);
const SHOW=()=>[['all','All findings'],['new','New in this '+prov().request],['changed','New and changed'],['worsened','Worsened']];
// A tool that compared with a baseline knows better than the changed lines what this PR introduced.
const introduced=(f,onChangedLine)=>f.baseline?f.status!=='unchanged':onChangedLine(f);
const resolvedIn=to=>D.analysis?(D.analysis.resolved||[]).filter(f=>inIter(f,to)):[];
function baselineCounts(to){
 const fs=D.analysis.findings.filter(f=>f.baseline&&inIter(f,to)),gone=resolvedIn(to).length,n=s=>fs.filter(f=>f.status===s).length;
 return fs.length||gone?n('new')+' new, '+n('worsened')+' worsened, '+gone+' resolved':'';
}
function prepAnalysis(){if(D.analysis)D.analysis.findings.forEach((f,i)=>{f.id=i})}
function anIter(to){
 let b=null;
 for(const x of D.analysis.builds)if(x.iter!=null&&x.iter<=to&&(b===null||x.iter>b))b=x.iter;
 return b;
}
const inIter=(f,to)=>f.local?f.iter===to:f.iter===anIter(to);
function findingsFor(path,to){
 if(!D.analysis)return[];
 return D.analysis.findings.filter(f=>f.path===path&&f.line&&inIter(f,to));
}
const chCache=new Map();
function changedLines(fo,to){
 const key=fo.path+'@'+to+'@'+st.ws+st.rf;
 let s=chCache.get(key);
 if(!s){s=new Set();for(const o of diff(lines(contentAt(fo,0)),lines(contentAt(fo,to)),st.ws,st.rf&&cLike(fo.path)?sameTokens:null))if(o.t==='+'&&!o.rf)s.add(o.b);chCache.set(key,s)}
 return s;
}
function commentOnFinding(fd,slot){
 const fo=D.files.find(x=>x.path===fd.path);
 const last=fo?(lines(contentAt(fo,fd.iter))[fd.line-1]||''):'';
 const head='Static analysis'+(fd.rule?' ['+fd.rule+']':'')+': '+fd.msg;
 const val=fd.suggestion?(head+'\n\nSuggestion: '+fd.suggestion+'\n'):(head+'\n\n');
 slot.replaceChildren(editor({value:val,placeholder:'Comment',
  onAdd:text=>addDraft({kind:'new',path:fd.path,line:fd.line,endOffset:Math.max(2,last.length+1),iter:fd.iter,tid:fo&&fo.tid,text})}));
}
function findingMeta(fd){
 const about=[fd.desc&&fd.msg.includes(fd.desc)?'':fd.desc,fd.standard&&fd.category?fd.standard+' ('+fd.category+')':fd.standard,...(fd.cwe||[]),fd.func?'in '+fd.func:''].filter(Boolean).join(' · ');
 return [about||fd.help?el('div',{class:'mut'},about,about&&fd.help?' · ':'',fd.help?el('a',{href:fd.help,target:'_blank',rel:'noopener'},'Rule help'):null):null,
  ...(fd.places||[]).map(p=>el('div',{class:'mut'},'Also: '+(p.path||p.raw)+(p.line?':'+p.line:'')+(p.msg?' '+p.msg:'')))];
}
function findingBlock(fd,withGoto){
 const slot=el('div');
 return el('div',{class:'finding '+fd.sev,...(withGoto?{}:{id:'fd-'+fd.id})},
  sevBadge(fd.sev),fd.status?el('span',{class:'mut'},' ('+fd.status+') '):null,' ',fd.rule?el('code',{},fd.rule):null,' ',fd.msg,
  ...findingMeta(fd),
  fd.suggestion?el('div',{class:'mut'},'Suggestion: ',fd.suggestion):null,
  el('div',{class:'mut'},(fd.tool?fd.tool+' · ':'')+fd.src+' · '+(fd.local?'local check':'build '+fd.build)+' · '+itLabel(fd.iter)),
  withGoto&&fd.path?el('button',{onclick:()=>goToFinding(fd)},'Go to code'):null,
  fd.path&&fd.line?el('button',{onclick:()=>commentOnFinding(fd,slot)},'Comment'):null,slot);
}
function goToFinding(fd){
 st.file=D.files.findIndex(x=>x.path===fd.path);st.from=0;st.to=fd.iter;st.an='all';
 render();
 const n=document.getElementById('fd-'+fd.id);
 if(n){n.scrollIntoView({block:'center'});n.classList.add('flash')}
}
function analysisView(m){
 const a=D.analysis,cs=D.live&&D.live.cstdcheck;
 m.append(el('h3',{},'Static analysis'));
 if(cs&&cs.available){
  if(cs.disabled){
   m.append(el('p',{class:'mut'},'C standards check is disabled by '+cs.disabled+'.'));
  }else{
   const btn=el('button',{class:cs.ran?'':'primary',onclick:()=>runCstdcheck(btn,false)},cs.ran?'Re-run C standards check':'Run C standards check');
   const note=cs.ran?('cstdcheck: '+cs.count+' finding'+(cs.count===1?'':'s')+(cs.source?' ('+cs.source+')':''))
    :'Check .c and .h files against C coding standards (.cstdcheck.yml, .pr_pull.json, or defaults).';
   m.append(el('div',{style:'display:flex;gap:10px;align-items:center;margin:6px 0 10px'},btn,el('span',{class:'mut'},note)));
  }
 }
 if(!a){m.append(el('p',{},'No analysis data. Run with --analysis'+(cs&&cs.available&&!cs.disabled?', or click Run C standards check above.':'.')));return}
 m.append(...a.builds.map(b=>el('div',{class:'mut'},'Build ',el('a',{href:b.url,target:'_blank',rel:'noopener'},b.number||String(b.id)),' ('+b.pipeline+') '+b.result+' · '+(b.iter!=null?itLabel(b.iter):prov().iter+' unknown'),...(b.codelens||[]).map(r=>el('div',{},r)))));
 const iters=[...new Set([...a.builds.filter(b=>b.iter!=null).map(b=>b.iter),...a.findings.filter(f=>f.local).map(f=>f.iter)])].sort((x,y)=>x-y);
 if(st.anf.iter==null||!iters.includes(st.anf.iter))st.anf.iter=iters.length?iters[iters.length-1]:null;
 const list=el('div'),sum=el('p',{class:'mut'});
 const text=el('input',{type:'search',placeholder:'Filter by file, rule or text',style:'width:240px'});text.value=st.anf.text;
 const sel=(opts,val,fn)=>{const s=el('select',{},opts.map(([v,l])=>el('option',{value:String(v)},l)));s.value=String(val);s.onchange=()=>{fn(s.value);refill()};return s};
 const chk=(label,val,fn)=>{const c=el('input',{type:'checkbox'});c.checked=val;c.onchange=()=>{fn(c.checked);refill()};return el('label',{},c,' '+label)};
 text.oninput=()=>{st.anf.text=text.value;refill()};
 // Filters for what only some reports have: shown when there is something to choose.
 const all=[...a.findings,...(a.resolved||[])],stds=[...new Set(all.map(f=>f.standard).filter(Boolean))].sort();
 const cwes=[...new Set(all.flatMap(f=>f.cwe||[]))].sort((x,y)=>x.slice(4)-y.slice(4));
 if(!stds.includes(st.anf.std))st.anf.std='all';
 if(!cwes.includes(st.anf.cwe))st.anf.cwe='all';
 const pick=(key,every,names)=>names.length?sel([['all',every],...names.map(n=>[n,n])],st.anf[key],v=>{st.anf[key]=v}):null;
 m.append(el('div',{class:'filters'},el('label',{},cap(prov().iter)+' ',sel(iters.map(i=>[i,itLabel(i)]),st.anf.iter,v=>{st.anf.iter=+v})),
  text,pick('std','All standards',stds),pick('cwe','All CWEs',cwes),
  stds.length||cwes.length?el('label',{},'Group by ',sel([['file','File'],['standard','Standard'],['cwe','CWE']],st.anf.group,v=>{st.anf.group=v})):null,
  chk(a.findings.some(f=>f.baseline)?'Only findings introduced by this '+prov().request:'Only lines changed by this '+prov().request,st.anf.changed,v=>{st.anf.changed=v}),
  chk('Only files in this '+prov().request,st.anf.inPr,v=>{st.anf.inPr=v})),sum,list);
 function refill(){
  list.replaceChildren();
  const q=st.anf.text.toLowerCase();
  const matches=f=>(!q||((f.path||f.raw)+' '+f.rule+' '+f.msg).toLowerCase().includes(q))&&
   (st.anf.std==='all'||f.standard===st.anf.std)&&(st.anf.cwe==='all'||(f.cwe||[]).includes(st.anf.cwe));
  const onChanged=f=>{const fo=D.files.find(x=>x.path===f.path);return fo&&f.line&&changedLines(fo,f.iter).has(f.line)};
  const fs=a.findings.filter(f=>inIter(f,st.anf.iter)&&sevOk(f)&&(!st.anf.inPr||f.path)&&matches(f)&&
   (!st.anf.changed||introduced(f,onChanged)));
  const c=s=>fs.filter(f=>f.sev===s).length;const CAP=300;
  sum.textContent=fs.length+' shown ('+c('error')+' errors, '+c('warning')+' warnings, '+c('note')+' notes) of '+a.findings.filter(f=>inIter(f,st.anf.iter)).length+' for this '+prov().iter;
  const groups=new Map();
  fs.sort((x,y)=>((x.path||x.raw)<(y.path||y.raw)?-1:(x.path||x.raw)>(y.path||y.raw)?1:(x.line||0)-(y.line||0)));
  if(fs.length>CAP)list.append(el('p',{class:'mut'},'Showing the first '+CAP+'. Narrow the filters to see the rest.'));
  fs.length=Math.min(fs.length,CAP);
  const by=st.anf.group,inFile=f=>f.path||f.raw||'(no file)';
  const keys=f=>by==='standard'?[f.standard||'(no standard)']:by==='cwe'?(f.cwe||['(no CWE)']):[inFile(f)];
  for(const f of fs)for(const k of keys(f)){if(!groups.has(k))groups.set(k,[]);groups.get(k).push(f)}
  if(by!=='file'){const g=[...groups].sort(([x],[y])=>(x[0]==='(')-(y[0]==='(')||x.localeCompare(y,undefined,{numeric:true}));groups.clear();g.forEach(([k,v])=>groups.set(k,v))}
  for(const[k,g]of groups)list.append(el('h4',{class:'fh'},k+(by!=='file'||g[0].path?'':' (not in this '+prov().request+')')),...g.map(f=>el('div',{},el('span',{class:'mut'},(by==='file'?'':inFile(f)+(f.line?', ':''))+(f.line?'line '+f.line:'')),findingBlock(f,true))));
  if(!fs.length)list.append(el('p',{class:'mut'},'Nothing matches these filters.'));
  const gone=resolvedIn(st.anf.iter).filter(matches),goneBy=new Map();
  for(const f of gone.slice(0,CAP)){const k=f.path||f.raw||'(no file)';if(!goneBy.has(k))goneBy.set(k,[]);goneBy.get(k).push(f)}
  if(gone.length)list.append(el('h3',{},'Resolved by this '+prov().request+' ('+gone.length+')'),
   el('p',{class:'mut'},'In the baseline but not in this '+prov().iter+'. The status, severity, category and checkbox filters do not apply here.'+(gone.length>CAP?' Showing the first '+CAP+'.':'')));
  for(const[k,g]of goneBy)list.append(el('h4',{class:'fh'},k),...g.map(f=>el('div',{class:'finding '+f.sev},sevBadge(f.sev),' ',f.rule?el('code',{},f.rule):null,' ',f.msg,...findingMeta(f))));
 }
 refill();
}

