/* ---------- render ---------- */
function render(){
 $('#from').value=st.from;$('#to').value=st.to;$('#split').checked=st.split;$('#full').checked=st.full;$('#ws').checked=st.ws;$('#rf').checked=st.rf;$('#wd').checked=st.wd;if($('#an'))$('#an').value=st.an;if($('#show'))$('#show').value=st.show;if($('#sev'))$('#sev').value=st.anf.sev;if($('#cat'))$('#cat').value=st.anf.cat;
 $('#bar').classList.toggle('idle',st.file<0);$('#cmp').title=st.file<0?'These controls apply when a file is open':'';
 if($('#ansum'))$('#ansum').textContent='Analysis · '+(st.an==='off'?'hidden':({error:'High',warning:'High+medium',all:'All'})[st.anf.sev])+' ▾';
 $('#hd-drafts').textContent='Drafts ('+drafts.length+')';$('#hd-drafts').className=drafts.length?'pri':'';
 if($('#hd-about'))$('#hd-about').classList.toggle('on',st.file===-6);
 const top=$('#top'),nav=$('#files'),cs=D.live&&D.live.cstdcheck;
 top.replaceChildren(...[el('div',{class:'nv'+(st.file===-1?' sel':''),onclick:()=>{st.file=-1;render()}},'Overview'),
  (D.analysis||(cs&&cs.available))?el('div',{class:'nv'+(st.file===-3?' sel':''),onclick:()=>{st.file=-3;render()}},'Analysis ',el('span',{class:'mut'},'('+(D.analysis?D.analysis.findings.length:0)+')')):null,
  el('div',{class:'nv'+(st.file===-5?' sel':''),onclick:()=>{st.file=-5;render()}},'Suggestions ',el('span',{class:'mut'},'('+sugOpen().length+')')),
  el('div',{class:'nv'+(st.file===-4?' sel':''),onclick:()=>{st.file=-4;render()}},'Search ',el('span',{class:'mut'},'(/)')),
  el('div',{class:'nv'+(st.file===-2?' sel':''),onclick:()=>{st.file=-2;render()}},'Drafts ',el('span',{class:'mut'},'('+drafts.length+')'))].filter(Boolean));
 const rv=D.files.filter(f=>revState(f)==='yes').length;
 $('#prog').textContent=rv+' of '+D.files.length+' files reviewed';
 $('#pb').style.width=(D.files.length?100*rv/D.files.length:0)+'%';
 nav.replaceChildren();
 const vis=visibleFiles();
 vis.forEach(i=>{
  const f=D.files[i],[dir,name]=splitPath(f.path);
  const nf=D.analysis?findingsFor(f.path,latestId()).filter(sevOk).length:0,n=threadsFor(f.path).length,act=threadsFor(f.path).filter(isOpenThread).length,rs=revState(f);
  nav.append(el('div',{class:'nv'+(i===st.file?' sel':''),onclick:()=>{st.file=i;st.tab='diff';render()}},
   el('input',{type:'checkbox',class:'rvc',title:'Tick when you have reviewed this file',...(rs==='yes'?{checked:''}:{}),onclick:e=>{e.stopPropagation();toggleRev(f)}}),
   el('span',{class:'bg'},n?el('span',{class:'badge',title:act+' '+prov().open_label+' of '+n+' comment threads'},'💬'+act+'/'+n):null,nf?el('span',{class:'badge',title:nf+' static analysis findings'},nf+'⚠'):null,
    rs==='yes'?el('span',{class:'rev',title:'Reviewed'},'✔'):rs==='stale'?el('span',{class:'stale',title:'Changed since you reviewed it'},'↻'):null),
   el('div',{class:'fn'},el('span',{class:'kind '+f.change,title:f.change},f.change==='add'?'A':f.change==='delete'?'D':'M'),name),
   el('div',{class:'dir'},dir||'/')));
 });
 if(!vis.length)nav.append(el('p',{class:'mut',style:'padding:8px 10px'},'No files match.'));
 const m=$('#view');m.replaceChildren();chgIx=-1;
 if(st.file===-1){overview(m);return}
 if(st.file===-2){draftsView(m);return}
 if(st.file===-3){analysisView(m);return}
 if(st.file===-4){searchView(m);return}
 if(st.file===-5){suggestView(m);return}
 if(st.file===-6){aboutView(m);return}
 const f=D.files[st.file],pos=vis.indexOf(st.file);
 const rs=revState(f);
 const slot=el('div');
 m.append(el('div',{class:'tb'},
  el('button',{onclick:()=>openFileEditor(f,slot),title:'Comment on the whole file or a line range. You can also click a line number on the right-hand side of the diff.'},'+ Comment'),
  el('button',{onclick:()=>stepFile(-1),title:'Previous file (k)'},'◀ Prev file'),el('button',{onclick:()=>stepFile(1),title:'Next file (j)'},'Next file ▶'),
  el('span',{class:'mut'},pos>=0?(pos+1)+' of '+vis.length:''),
  el('span',{class:'sp'}),
  st.tab==='diff'?[el('button',{onclick:()=>gotoChange(-1),title:'Previous change (p)'},'▲ Prev change'),el('button',{onclick:()=>gotoChange(1),title:'Next change (n)'},'▼ Next change')]:null,
  el('button',{class:st.tab==='diff'?'on':'',onclick:()=>{st.tab='diff';render()}},'Diff'),
  el('button',{class:st.tab==='hist'?'on':'',onclick:()=>{st.tab='hist';render()}},'History'),
  el('button',{class:rs==='yes'?'on':'',onclick:()=>toggleRev(f),title:'Mark as reviewed (r)'},rs==='yes'?'✔ Reviewed':rs==='stale'?'↻ Changed since reviewed':'Mark reviewed')));
 const [dir,name]=splitPath(f.path);
 const sc=D.stats&&D.stats.churn&&D.stats.churn[f.path],sx=D.stats&&D.stats.complexity&&D.stats.complexity[f.path],sg=D.stats&&D.stats.git&&D.stats.git.files[f.path];
 const pill=(t,title)=>el('span',{class:'pill',title},t);
 m.append(el('h3',{style:'margin-top:4px'},name,el('span',{class:'mut',style:'font-weight:400'},'  '+dir)),
  el('div',{class:'meta'},pill(st.tab==='diff'?itLabel(st.from)+' → '+itLabel(st.to):'This '+prov().request+' and the target branch'),
   ...(sc?[pill(sgn(sc.add,sc.del)+' lines','Whitespace ignored'),pill('rework '+sc.rework,'Lines changed again after the '+prov().iter+' that first touched the file')]:[]),
   ...(sx?[pill(sx.functions+' functions, max complexity '+sx.maxCc,'Approximate cyclomatic complexity')]:[]),
   ...(sg?[pill(sg.commits+' commits by '+sg.authors+' on '+D.stats.git.branch,'In the last '+D.stats.git.days+' days')]:[])));
 if(st.tab==='hist'){historyView(m,f);return}
 m.append(slot);
 drafts.filter(d=>d.kind==='new'&&d.path===f.path&&!d.line).forEach(d=>m.append(draftView(d,false)));
 if(f.binary){m.append(el('p',{},'Binary file, no diff shown.'));return}
 const a=contentAt(f,st.from),b=contentAt(f,st.to);
 m.append(a===b?el('p',{},'No changes between these versions.'):diffView(f,a,b));
 if(D.analysis){
  const fl=findingsFor(f.path,st.to).filter(sevOk).sort((x,y)=>x.line-y.line),it=anIter(st.to);
  const c=s=>fl.filter(x=>x.sev===s).length;
  m.append(el('details',{style:'margin-top:14px',...(fl.length&&fl.length<=5?{open:''}:{})},el('summary',{},el('b',{},'Static analysis: '+fl.length+' finding'+(fl.length===1?'':'s')+' in this file'),el('span',{class:'mut'},fl.length?' ('+c('error')+' high, '+c('warning')+' medium, '+c('note')+' low) · '+(it==null?'':itLabel(it)+' build'):(it==null?' · no build matches this '+prov().iter:' · none match the current filters'))),...fl.slice(0,100).map(x=>el('div',{},el('span',{class:'mut'},'line '+x.line),findingBlock(x,true)))));
 }
 const fr=document.getElementById('focus-row');if(fr){fr.scrollIntoView({block:'center'});fr.classList.add('rowflash')}
 const ts=threadsFor(f.path);
 m.append(el('h3',{},'Comments on this file ('+ts.length+')'));
 ts.forEach(t=>m.append(commentBlock(t,false),el('button',{onclick:()=>jump(t)},'Show in diff')));
}
function syncAnalysisMenu(){
 const P=prov(),cs=D.live&&D.live.cstdcheck;
 if(D.analysis&&!$('#ansum')){
  const noa=$('#no-analysis');if(noa)noa.remove();
  const menu=el('details',{class:'menu'},el('summary',{id:'ansum',title:'Where static analysis findings appear, and which'},'Analysis'),
   el('div',{class:'pop'},
    el('label',{},'Placement ',el('select',{id:'an',title:'Where to place findings in the diff'},[['changed','on changed lines'],['all','on all lines'],['off','nowhere']].map(([v,l])=>el('option',{value:v},l)))),
    el('label',{},'Severity ',el('select',{id:'sev'},[['error','High'],['warning','High and medium'],['all','All incl. low']].map(([v,l])=>el('option',{value:v},l)))),
    el('label',{},'Category ',el('select',{id:'cat'})),
    ...(hasStatus()?[el('label',{},'Status ',el('select',{id:'show',title:'New in this '+P.request+', changed, or already there'},SHOW().map(([v,l])=>el('option',{value:v},l))))]:[])));
  $('#hacts').prepend(menu);
  $('#sev').onchange=e=>{st.anf.sev=e.target.value;render()};
  $('#cat').onchange=e=>{st.anf.cat=e.target.value;render()};
  if($('#show'))$('#show').onchange=e=>{st.show=e.target.value;render()};
  $('#an').onchange=e=>{st.an=e.target.value;render()};
 }else if(D.analysis&&$('#ansum')&&hasStatus()&&!$('#show')){
  const pop=$('#ansum').nextElementSibling;
  if(pop){pop.append(el('label',{},'Status ',el('select',{id:'show',title:'New in this '+P.request+', changed, or already there'},SHOW().map(([v,l])=>el('option',{value:v},l)))));$('#show').onchange=e=>{st.show=e.target.value;render()}}
 }
 const hb=$('#hd-cstd');
 if(cs&&cs.available&&!cs.ran&&!cs.disabled){
  if(!hb){
   const btn=el('button',{id:'hd-cstd',title:'Run C coding standards check on .c and .h files',onclick:()=>runCstdcheck(btn,true)},'C standards');
   const draftsBtn=$('#hd-drafts');
   if(draftsBtn)draftsBtn.before(btn);else $('#hacts').prepend(btn);
  }
 }else if(hb){hb.remove()}
}
function init(){
 const P=prov();
 document.title=P.request+' '+D.pr.id+' review';
 if($('#help-search'))$('#help-search').textContent='search the '+P.request;
 $('#title').textContent='#'+D.pr.id+' '+D.pr.title;
 $('#sub').textContent=D.pr.status+' · '+D.pr.author+' · '+D.pr.source+' → '+D.pr.target+(D.tool?' · pr_pull v'+D.tool.version+' ('+D.tool.date+')':'');
 const lat=()=>latestId(),prevId=()=>D.iterations.length>1?D.iterations[D.iterations.length-2].id:0;
 const chip=(id,label,title)=>el('label',{class:'chip',title},el('input',{type:'checkbox',id}),label);
 $('#bar').append(
  el('div',{class:'cmp',id:'cmp'},el('span',{class:'gl'},'Compare'),el('select',{id:'from'}),'→',el('select',{id:'to'}),
   el('button',{onclick:()=>{st.from=0;st.to=lat();render()},title:'Original code against the latest '+P.iter},'Whole '+P.request),
   el('button',{onclick:()=>{st.from=prevId();st.to=lat();render()},title:'Only what the latest '+P.iter+' changed'},'Latest '+P.iter)),
  el('div',{class:'chips'},
   chip('split',' Side by side','Two columns, or one column of +/- lines'),
   chip('ws',' Ignore whitespace','Hide changes that only affect spacing, blank lines and line endings'),
   chip('rf',' Ignore reformatting','Treat code that only moves between lines, such as a split initialiser, as unchanged (C-like files)'),
   chip('wd',' Word highlights','Mark the words that changed inside a changed line'),
   chip('full',' Whole file','Show every line, not just changes and context')),
  el('span',{class:'sp'}),
  ...(D.analysis?[]:[el('span',{id:'no-analysis',class:'mut',title:P.build_hint},'No static analysis')]));
 $('#hacts').append(...[D.live?el('label',{class:'chip',title:'Every minute, check the server for new pushes, comments and '+P.changes_label+' and offer to pull them'},el('input',{type:'checkbox',id:'watch'}),' Watch server'):null,
  D.live?el('button',{onclick:refreshNow,title:'Pull any new pushes, comments, '+P.changes_label+' and builds from the server now'},'Pull updates'):null,
  el('button',{id:'hd-about',onclick:()=>{st.file=-6;render()},title:'About pr_pull, tool versions, config sources and analysers'},'About'),
  el('button',{onclick:()=>$('#help').classList.toggle('on'),title:'Viewer help and keyboard shortcuts (?)'},'?'),D.live?el('button',{class:'danger',onclick:quit},'Quit server'):null].filter(Boolean));
 if($('#help-close'))$('#help-close').onclick=()=>$('#help').classList.remove('on');
 if($('#help-about'))$('#help-about').onclick=e=>{e.preventDefault();$('#help').classList.remove('on');st.file=-6;render()};
 document.addEventListener('click',e=>document.querySelectorAll('details.menu[open]').forEach(d=>{if(!d.contains(e.target))d.removeAttribute('open')}));
 prepAnalysis();
 syncAnalysisMenu();
 fillSelects();
 $('#hd-drafts').onclick=()=>{st.file=-2;render()};
 $('#from').onchange=e=>{st.from=+e.target.value;render()};
 $('#to').onchange=e=>{st.to=+e.target.value;render()};
 $('#split').onchange=e=>{st.split=e.target.checked;render()};
 $('#ws').onchange=e=>{st.ws=e.target.checked;render()};
 $('#rf').onchange=e=>{st.rf=e.target.checked;render()};
 $('#wd').onchange=e=>{st.wd=e.target.checked;render()};
 $('#full').onchange=e=>{st.full=e.target.checked;render()};
 $('#q').oninput=e=>{st.q=e.target.value.toLowerCase();render()};
 $('#hrev').onchange=e=>{st.hideRev=e.target.checked;render()};
 document.addEventListener('keydown',e=>{
  if(e.ctrlKey||e.metaKey||e.altKey)return;
  const t=e.target.tagName;if(t==='TEXTAREA'||t==='SELECT'||(t==='INPUT'&&!/^(checkbox|radio|button)$/.test(e.target.type)))return;
  if(e.key==='j')stepFile(1);else if(e.key==='k')stepFile(-1);else if(e.key==='n')gotoChange(1);else if(e.key==='p')gotoChange(-1);
  else if(e.key==='r'&&st.file>=0)toggleRev(D.files[st.file]);else if(e.key==='/'){e.preventDefault();st.file=-4;render();const q=$('#sq');if(q)q.focus()}else if(e.key==='?')$('#help').classList.toggle('on');else if(e.key==='Escape')$('#help').classList.remove('on');
 });
 if(D.live)watchInit();
 render();
}
init();
