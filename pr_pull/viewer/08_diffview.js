function diffView(f,a,b){
 const ops=diff(lines(a),lines(b),st.ws,st.rf&&cLike(f.path)?sameTokens:null);
 const HA=hl(f.path,a),HB=hl(f.path,b);
 if(st.wd)for(const r of pairs(ops))if(r.l&&r.r&&r.l!==r.r&&r.l.t==='-'&&r.r.t==='+'&&!r.l.rf&&!r.r.rf){const w=wordRanges(r.l.s,r.r.s,st.ws);if(w){r.l.wr=w.a;r.r.wr=w.b}}
 const rows=st.split?pairs(ops):ops.map(o=>({l:o,r:o}));
 const th=threadsFor(f.path).filter(t=>t.iter===st.to&&t.line);
 const mine=drafts.filter(d=>d.kind==='new'&&d.path===f.path&&d.iter===st.to&&d.line);
 const dEnd=d=>d.endLine||d.line;
 const fnd=D.analysis&&st.an!=='off'?findingsFor(f.path,st.to).filter(sevOk):[];
 const focus=st.focus;st.focus=null;
 const fHit=(r,fd)=>!!(r.r&&r.r.b===fd.line&&(st.an==='all'||introduced(fd,()=>r.r.t==='+')));
 const numFor=(r,t)=>t.side==='left'?(r.l&&r.l.a):(r.r&&r.r.b);
 const hits=(r,t)=>{const n=numFor(r,t);return n!=null&&n>=t.line&&n<=endOf(t)};
 const changed=r=>st.split?r.l!==r.r:r.l.t!==' ';
 if(!rows.some(changed))return el('p',{},'Only whitespace or line endings differ between these versions.');
 const vis=new Uint8Array(rows.length);
 rows.forEach((r,i)=>{if(st.full||changed(r)||th.some(t=>hits(r,t))||mine.some(d=>r.r&&r.r.b===dEnd(d))||fnd.some(fd=>fHit(r,fd))||(focus&&(focus.side==='a'?r.l&&r.l.a===focus.line:r.r&&r.r.b===focus.line)))for(let k=Math.max(0,i-3);k<=Math.min(rows.length-1,i+3);k++)vis[k]=1});
 const span=st.split?4:3,tb=el('table',{class:'d'});let skip=0;
 const flush=()=>{if(skip){tb.append(el('tr',{class:'sep'},el('td',{colspan:span},skip+' unchanged lines')));skip=0}};
 const code=(o,cls,prefix)=>{
  const td=el('td',{class:cls||''});if(prefix)td.append(prefix);
  const line=o&&(o.src==='a'?HA:HB)&&(o.src==='a'?HA:HB)[o.x];
  const wr=o&&o.wr&&o.wr.length?o.wr:null;let pos=0;
  if(line)line.forEach(([c,t])=>{if(wr)td.append(...wdNodes(c,t,pos,wr));else td.append(c?el('span',{class:c},t):t);pos+=t.length});else if(o)td.append(...(wr?wdNodes('',o.s,0,wr):[o.s]));
  return td;
 };
 const newNum=(r)=>{
  const num=r.r&&r.r.b;
  const td=el('td',{class:'n'+(num!=null?' click':''),...(num!=null?{title:'Comment on this line'}:{})},num!=null?String(num):'');
  if(num!=null)td.onclick=()=>{
   if(td.parentNode._ed){td.parentNode._ed.remove();td.parentNode._ed=null;return}
   const tr=td.parentNode;
   const ed=el('tr',{},el('td',{colspan:span,class:'cm'},editor({placeholder:'Comment on line '+num+' of '+f.path,onAdd:text=>addDraft({kind:'new',path:f.path,line:num,endOffset:Math.max(2,(r.r.s||'').length+1),iter:st.to,tid:f.tid,text})})));
   tr.after(ed);tr._ed=ed;
  };
  return td;
 };
 rows.forEach((r,i)=>{
  if(!vis[i]){skip++;return}
  flush();
  let tr;
  if(st.split){
   const c=changed(r);
   tr=el('tr',{},el('td',{class:'n'},r.l&&r.l.a!=null?String(r.l.a):''),code(r.l,c&&r.l?(r.l.rf?'rf':'del'):''),newNum(r),code(r.r,c&&r.r?(r.r.rf?'rf':'add'):''));
  }else{
   const o=r.l;
   tr=el('tr',{class:o.rf?'rf':o.t==='+'?'add':o.t==='-'?'del':''},el('td',{class:'n'},o.a!=null?String(o.a):''),newNum(r),code(o,'',o.t===' '?'  ':o.t+' '));
  }
  if(focus&&(focus.side==='a'?r.l&&r.l.a===focus.line:r.r&&r.r.b===focus.line))tr.id='focus-row';
  tb.append(tr);
  const here=[...fnd.filter(fd=>fHit(r,fd)).map(fd=>findingBlock(fd)),...th.filter(t=>numFor(r,t)===endOf(t)).map(t=>commentBlock(t,true)),
   ...mine.filter(d=>r.r&&r.r.b===dEnd(d)).map(d=>draftView(d,false))];
  if(here.length)tb.append(el('tr',{},el('td',{colspan:span,class:'cm'},here)));
 });
 flush();
 const nrf=ops.filter(o=>o.rf&&o.t==='+').length;
 if(!nrf)return tb;
 return el('div',{},el('p',{class:'mut'},'Grey lines ('+nrf+' added) are the same code, only laid out differently (line breaks or spacing). Untick "Ignore reformatting" to show them as changes.'),tb);
}
function openFileEditor(f,slot){
 const a=el('input',{type:'number',min:'1',style:'width:70px',placeholder:'line'});
 const b=el('input',{type:'number',min:'1',style:'width:70px',placeholder:'to'});
 const ed=editor({placeholder:'Comment on the whole file, or on the lines above',onAdd:t=>{
  const l=parseInt(a.value,10)||null;let e=parseInt(b.value,10)||null;if(e&&(!l||e<=l))e=null;
  const last=lines(contentAt(f,st.to))[(e||l||1)-1]||'';
  addDraft({kind:'new',path:f.path,line:l,endLine:e,endOffset:Math.max(2,last.length+1),iter:st.to,tid:f.tid,text:t});
 }});
 slot.replaceChildren(el('div',{class:'ed'},'Lines (blank for the whole file): ',a,' to ',b,' in '+itLabel(st.to)+' ',ed));
}
function jump(t){
 const i=D.iterations.findIndex(x=>x.id===t.iter);
 st.to=t.iter;st.from=i>0?D.iterations[i-1].id:0;
 render();
 const n=document.getElementById('t-'+t.id);
 if(n){n.scrollIntoView({block:'center'});n.classList.add('flash')}
}
