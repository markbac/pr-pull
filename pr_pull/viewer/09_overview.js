const tbl=(heads,rows)=>el('table',{class:'it'},el('tr',{},heads.map(h=>Array.isArray(h)?el('th',{title:h[1]},h[0]):el('th',{},h))),...rows);
const sgn=(a,d)=>'+'+a+' −'+d;
function overview(m){
 const p=D.pr,S=D.stats||{},ch=S.churn||{},cx=S.complexity||{},git=S.git&&S.git.files||{};
 m.append(el('h2',{},'#'+p.id+' '+p.title),
  el('div',{class:'mut'},p.status+' · '+p.author+' · '+p.source+' → '+p.target+' · repo '+p.repo));
 if(p.reviewers&&p.reviewers.length)m.append(el('p',{},el('b',{},prov().reviewers_label+': '),p.reviewers.map(r=>r.n+(r.req?' (required)':'')+': '+r.vote).join(' · ')));
 m.append(el('p',{style:'white-space:pre-wrap'},p.description||'(no description)'));
 reviewPanels(m);
 checklistPanel(m);
 const files=Object.keys(ch);
 if(D.analysis){
  const it=latestId(),fs=D.analysis.findings.filter(f=>inIter(f,it)),c=k=>fs.filter(f=>f.sev===k).length;
  const cats=new Map();fs.forEach(f=>{const k=cat(f);const e=cats.get(k)||{all:0,nw:0};e.all++;if(f.status==='new')e.nw++;cats.set(k,e)});
  m.append(el('h3',{},'Static analysis, latest '+prov().iter),el('p',{},fs.length+' findings ('+c('error')+' high, '+c('warning')+' medium, '+c('note')+' low), '+fs.filter(f=>f.status==='new').length+' new in this '+prov().request+'. ',baselineCounts(it)?'Compared with the baseline: '+baselineCounts(it)+'. ':''),
   cats.size?tbl(['Category','Findings','New in this '+prov().request],[...cats].sort().map(([k,e])=>el('tr',{},el('td',{},k),el('td',{},String(e.all)),el('td',{},String(e.nw))))):null,
   el('button',{onclick:()=>{st.file=-3;render()}},'Open the Analysis page'));
 }
 if(files.length){
  const ids=D.iterations.map(i=>i.id);
  const rows=files.sort((x,y)=>ch[y].rework-ch[x].rework||(ch[y].add+ch[y].del)-(ch[x].add+ch[x].del)).map(f=>{
   const c=ch[f],g=git[f],fi=D.files.findIndex(x=>x.path===f);
   return el('tr',{},el('td',{},fileLink(f,()=>{st.file=fi;st.from=0;st.to=latestId();render()})),
    el('td',{},sgn(c.add,c.del)),
    ...ids.map(i=>{const r=c.iters.find(x=>x.i===i);return el('td',{},r?(r.add||r.del?sgn(r.add,r.del):'-')+(r.ws?' (ws '+r.ws+')':''):'')}),
    el('td',{},String(c.rework)),
    el('td',{},g?String(g.commits):'n/a'),el('td',{},g?String(g.authors):''),el('td',{},g?g.last:''));
  });
  m.append(el('h3',{},'Churn per file'),el('p',{class:'mut'},'Lines added and removed against the previous '+prov().iter+' ('+prov().iter+' 1 is against the original). Rework is the total changed after '+prov().iter+' 1. The last three columns are commits, authors and last change on '+p.target+(S.git?' in the last '+S.git.days+' days':' (not available)')+'.'),
   tbl(['File','Total',...ids.map(i=>prov().iter_short+' '+i),['Rework','Lines changed again after the '+prov().iter+' that first touched the file'],['Commits','Commits to this file on the target branch'],'Authors','Last'],rows));
 }
 const cf=Object.keys(cx);
 if(cf.length)m.append(el('h3',{},'Complexity (approximate)'),el('p',{class:'mut'},'Cyclomatic complexity estimated from decision points. In brackets is the value in the original, if the function already existed.'),
  tbl(['File','Functions','Longest','Max complexity','Most complex functions'],cf.sort((x,y)=>cx[y].maxCc-cx[x].maxCc).map(f=>el('tr',{},el('td',{},f),el('td',{},cx[f].functions+(cx[f].was!==cx[f].functions?' (was '+cx[f].was+')':'')),el('td',{},cx[f].maxLen+' lines'),el('td',{},String(cx[f].maxCc)),
   el('td',{},cx[f].top.map(t=>t.name+' '+t.cc+(t.was!=null&&t.was!==t.cc?' ('+t.was+')':'')).join(', '))))));
 const how=D.iterations.some(i=>i.found);
 m.append(el('h3',{},cap(prov().iters)),
  el('table',{class:'it'},el('tr',{},['#','Date','Commit','Description',...(how?['Found by']:[])].map(h=>el('th',{},h))),
   D.iterations.map(i=>el('tr',{},el('td',{},String(i.id)),el('td',{},i.date),el('td',{},i.commit),el('td',{},i.desc+(i.missing?' (no longer available on GitHub)':'')),how?el('td',{},i.found):null))),
  ...(how?[el('p',{class:'mut'},'GitHub does not list pushes. "force-push" and "CI run" mark a pushed head; "commit" means no push information was found, so the commit is listed on its own.')]:[]));
 const g=D.threads.filter(t=>t.path==='(general)');
 m.append(el('h3',{},'General comments ('+g.length+')'),g.map(t=>commentBlock(t,false)),
  drafts.filter(d=>d.kind==='new'&&!d.path).map(d=>draftView(d,false)),
  el('h3',{},'New general comment'),
  editor({placeholder:'Comment on the '+prov().request+' as a whole',onAdd:text=>addDraft({kind:'new',path:null,text})}));
}
function draftsView(m){
 m.append(el('h3',{},'Drafts ('+drafts.length+')'));
 if(!drafts.length){m.append(el('p',{class:'mut'},'Nothing drafted yet. Use Reply on a thread, or click a line number on the right-hand side of a diff.'));return}
 drafts.forEach(d=>m.append(draftView(d,true)));
 if(D.live)livePanel(m);
 m.append(el('button',{class:'primary',onclick:downloadSummary},'Download review summary (.md)'),el('button',{onclick:exportDrafts},'Export drafts-'+D.pr.id+'.json'),
  el('button',{class:'danger',onclick:()=>{if(confirm('Remove all drafts?')){drafts=[];persist();render()}}},'Clear all'),
  ...(D.live?[]:[el('p',{class:'mut'},'Then run: python pr_pull.py '+D.pr.id+' --post drafts-'+D.pr.id+'.json (it shows everything and asks before posting).')]));
}
