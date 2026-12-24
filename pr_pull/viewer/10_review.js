/* ---------- review progress, navigation, history ---------- */
const REVKEY=KEY+'-rev';
let rev={};try{rev=JSON.parse(localStorage.getItem(REVKEY)||'{}')}catch(e){}
const saveRev=()=>{try{localStorage.setItem(REVKEY,JSON.stringify(rev))}catch(e){}};
const lastChange=f=>f.versions.reduce((a,v)=>Math.max(a,v.i),0);
const revState=f=>rev[f.path]==null?'no':rev[f.path]>=lastChange(f)?'yes':'stale';
function toggleRev(f){if(revState(f)==='yes')delete rev[f.path];else rev[f.path]=lastChange(f);saveRev();render()}
const splitPath=p=>{const i=p.lastIndexOf('/');return[p.slice(0,i+1),p.slice(i+1)]};
const fileLink=(path,go)=>{const[d,n]=splitPath(path);return el('a',{href:'#',class:'fl',title:path,onclick:e=>{e.preventDefault();go()}},el('span',{class:'dir'},d),el('b',{},n))};
const visibleFiles=()=>D.files.map((f,i)=>i).filter(i=>{const f=D.files[i];return(!st.q||f.path.toLowerCase().includes(st.q))&&!(st.hideRev&&revState(f)==='yes'&&i!==st.file)});
function stepFile(d){
 const v=visibleFiles();if(!v.length)return;
 const at=v.indexOf(st.file);
 st.file=at<0?(d>0?v[0]:v[v.length-1]):v[Math.max(0,Math.min(v.length-1,at+d))];
 st.tab='diff';render();
}
let chgIx=-1;
function changeRows(){
 const t=document.querySelector('#view table.d');if(!t)return[];
 const out=[];let prev=false;
 [...t.rows].forEach(r=>{const c=r.classList.contains('add')||r.classList.contains('del')||!!r.querySelector('td.add,td.del');if(c&&!prev)out.push(r);prev=c});
 return out;
}
function gotoChange(d){
 const g=changeRows();if(!g.length)return;
 chgIx=chgIx<0?(d>0?0:g.length-1):(chgIx+d+g.length)%g.length;
 g[chgIx].scrollIntoView({block:'center'});g[chgIx].classList.add('rowflash');
 setTimeout(()=>g[chgIx]&&g[chgIx].classList.remove('rowflash'),1200);
}
function historyView(m,f){
 const g=D.stats&&D.stats.git,fl=g&&g.files[f.path];
 m.append(el('h4',{},'In this '+prov().request));
 const its=D.iterations.filter(i=>f.versions.some(v=>v.i===i.id));
 m.append(its.length?tbl([cap(prov().iter),'Date','Commit','Description',''],its.map(i=>{
  const k=D.iterations.findIndex(x=>x.id===i.id);
  return el('tr',{},el('td',{},String(i.id)),el('td',{},i.date),el('td',{},i.commit),el('td',{},i.desc),
   el('td',{},el('button',{onclick:()=>{st.tab='diff';st.to=i.id;st.from=k>0?D.iterations[k-1].id:0;render()}},'Show these changes')));
 })):el('p',{class:'mut'},'This file did not change in any '+prov().iter+'.'));
 m.append(el('h4',{},g?'On '+g.branch+', last '+g.days+' days':'On the target branch'));
 if(!g){m.append(el('p',{class:'mut'},'Git history is not available (the server refused the request, or this run had no version data).'));return}
 if(!fl){m.append(el('p',{class:'mut'},'History is only fetched for the first 40 files. Use the link below.'))}
 else if(!fl.log.length)m.append(el('p',{class:'mut'},'No commits to this file on '+g.branch+' in that period (it may be new in this '+prov().request+').'));
 else{
  const out=el('div');
  m.append(tbl(['Date','Author','Message','Commit',...(D.live?['']:[])],fl.log.map(c=>el('tr',{},
   el('td',{},c.d),el('td',{},c.a),el('td',{},c.m),
   el('td',{},el('a',{href:commitUrl(g,c.id),target:'_blank',rel:'noopener'},c.id.slice(0,8))),
   ...(D.live?[el('td',{},el('button',{onclick:async()=>{
     try{const r=await call('/api/fileat',{path:f.path,commit:c.id});
      out.replaceChildren(el('h4',{},'Commit '+c.id.slice(0,8)+' → this '+prov().request+', '+itLabel(latestId())),
       r.text==null?el('p',{},'File missing or binary at that commit.'):(r.text===contentAt(f,latestId())?el('p',{},'Identical to the '+prov().request+'.'):diffView(f,r.text,contentAt(f,latestId()))));
      out.scrollIntoView({block:'start'})}catch(e){flash(e.message,true)}}},'Diff against '+prov().request))]:[])))),out);
  if(fl.commits>fl.log.length)m.append(el('p',{class:'mut'},'Showing the latest '+fl.log.length+' of '+fl.commits+'.'));
 }
 m.append(el('p',{},el('a',{href:historyUrl(g,f.path),target:'_blank',rel:'noopener'},'Open the full history in '+prov().label)));
}

/* ---------- overview extras ---------- */
function reviewPanels(m){
 const S=D.stats||{},ch=S.churn||{},cx=S.complexity||{},git=S.git&&S.git.files||{};
 const files=D.files,rv=files.filter(f=>revState(f)==='yes').length;
 const tot=Object.values(ch).reduce((a,c)=>({a:a.a+c.add,d:a.d+c.del}),{a:0,d:0}),lines=tot.a+tot.d;
 const size=lines<=100?'Small':lines<=400?'Medium':lines<=1000?'Large':'Very large';
 const act=D.threads.filter(isOpenThread).length;
 const fs=D.analysis?D.analysis.findings.filter(f=>inIter(f,latestId())):[];
 const card=(n,l,cls)=>el('div',{class:'card'+(cls?' '+cls:'')},el('b',{},String(n)),l);
 m.append(el('h3',{},'At a glance'),el('div',{class:'cards'},
  card(files.length,'files changed'),card(sgn(tot.a,tot.d),'lines, whitespace ignored'),card(size,prov().request+' size'),
  card(D.iterations.length,prov().iters),card(act+'/'+D.threads.length,prov().open_label+' / all threads',act?'warn':null),
  D.analysis?card(fs.filter(f=>f.status==='new').length+(fs.some(f=>!f.status)?'+':''),'new findings',fs.some(f=>f.status==='new'&&f.sev==='error')?'bad':fs.some(f=>f.status==='new')?'warn':null):null,
  card(sugOpen().length,'suggested comments',null),card(rv+'/'+files.length,'files reviewed',rv===files.length&&files.length?'good':null)));
 // file types
 const ext=new Map();files.forEach(f=>{const e=(f.path.match(/\.[^./]+$/)||['(none)'])[0].toLowerCase();const c=ch[f.path]||{add:0,del:0};const o=ext.get(e)||{n:0,a:0,d:0};o.n++;o.a+=c.add;o.d+=c.del;ext.set(e,o)});
 const tests=files.filter(f=>/(^|[\/_.-])(tests?|unittests?|spec)([\/_.-]|$)/i.test(f.path)).length;
 m.append(el('h3',{},'What changed'),
  tbl(['Type','Files','Lines'],[...ext].sort((x,y)=>y[1].a+y[1].d-x[1].a-x[1].d).map(([e,o])=>el('tr',{},el('td',{},e),el('td',{},String(o.n)),el('td',{},sgn(o.a,o.d))))),
  el('p',{class:'mut'},tests?tests+' of the changed files look like tests.':'None of the changed files look like tests. Worth checking whether this change is covered.'));
 // review activity
 const by=new Map(),stat=new Map();
 D.threads.forEach(t=>{stat.set(t.status,(stat.get(t.status)||0)+1);t.comments.forEach(c=>by.set(c.a,(by.get(c.a)||0)+1))});
 const commented=new Set(D.threads.filter(t=>t.path!=='(general)').map(t=>t.path));
 const quiet=files.filter(f=>!commented.has(f.path)).length;
 const ageDays=D.pr.created?Math.max(0,Math.round((Date.now()-Date.parse(D.pr.created))/864e5)):null;
 const gaps=D.iterations.slice(1).map((i,k)=>{const h=(Date.parse(i.date.replace(' ','T'))-Date.parse(D.iterations[k].date.replace(' ','T')))/36e5;return prov().iter+' '+i.id+' after '+(h<48?Math.round(h)+' h':Math.round(h/24)+' days')});
 m.append(el('h3',{},'Review activity'),el('p',{},
  [...stat].map(([k,v])=>v+' '+k).join(', ')||'No comment threads yet',
  '. ',quiet+' of '+files.length+' files have no comments. ',
  ageDays!=null&&prov().open_pr_states.includes(D.pr.status)?'Open for '+ageDays+' day'+(ageDays===1?'':'s')+'. ':'',
  gaps.length?'Updates: '+gaps.join(', ')+'.':''),
  by.size?el('p',{class:'mut'},'Comments by person: '+[...by].sort((x,y)=>y[1]-x[1]).map(([a,n])=>a+' '+n).join(', ')):null);
 // where to look first
 const rows=files.map(f=>{
  const c=ch[f.path],x=cx[f.path],g=git[f.path],why=[];let score=0;
  const nw=fs.filter(q=>q.path===f.path&&q.status==='new').length;
  const hi=fs.filter(q=>q.path===f.path&&q.sev==='error'&&q.status!=='unchanged').length;
  const wr=fs.filter(q=>q.path===f.path&&q.status==='worsened').length;
  const mt=fs.filter(q=>q.path===f.path&&q.metric&&q.status!=='unchanged').length;
  const at=threadsFor(f.path).filter(isOpenThread).length;
  if(nw){why.push(nw+' new finding'+(nw>1?'s':''));score+=5*nw}
  if(wr){why.push(wr+' worsened finding'+(wr>1?'s':''));score+=5*wr}
  if(mt){why.push(mt+' metric limit'+(mt>1?'s':'')+' exceeded');score+=3*mt}
  if(hi){why.push(hi+' high severity');score+=3*hi}
  if(at){why.push(at+' '+prov().open_label+' thread'+(at>1?'s':''));score+=2*at}
  if(c&&c.rework>=20){why.push(c.rework+' lines reworked');score+=c.rework/20}
  if(c&&c.add+c.del>=100){why.push('large change');score+=(c.add+c.del)/50}
  if(x&&x.maxCc>=15){why.push('complex function (cc '+x.maxCc+')');score+=x.maxCc/5}
  if(g&&g.commits>=10){why.push('busy file ('+g.commits+' commits)');score+=g.commits/3}
  return{f,why,score}}).filter(r=>r.why.length).sort((a,b)=>b.score-a.score).slice(0,10);
 if(rows.length)m.append(el('h3',{},'Where to look first'),el('p',{class:'mut'},'A rough ranking from new and worsened findings, metric limits, high severity, '+prov().open_label+' threads, rework, size, complexity and how busy the file is on the target branch.'),
  tbl(['File','Why'],rows.map(r=>el('tr',{},el('td',{},fileLink(r.f.path,()=>{st.file=D.files.indexOf(r.f);st.tab='diff';st.from=0;st.to=latestId();render()})),el('td',{},r.why.join(', '))))));
}

