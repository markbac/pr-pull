/* ---------- search across the PR ---------- */
const SQ={q:'',scope:'new',cs:false,re:false};
function searchHits(){
 const out=[],q=SQ.q;if(!q)return{out,err:null};
 let re;try{re=SQ.re?new RegExp(q,SQ.cs?'g':'gi'):new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),SQ.cs?'g':'gi')}catch(e){return{out,err:'Not a valid pattern: '+e.message}}
 const LIM=500;
 const add=h=>{if(out.length<LIM)out.push(h)};
 if(SQ.scope==='new'||SQ.scope==='old'||SQ.scope==='both'){
  D.files.forEach(f=>{
   if(f.binary)return;
   const sides=[];if(SQ.scope!=='old')sides.push(['b',contentAt(f,latestId())]);if(SQ.scope!=='new')sides.push(['a',contentAt(f,0)]);
   sides.forEach(([side,txt])=>{
    if(txt==null)return;
    lines(txt).forEach((s,i)=>{re.lastIndex=0;if(re.test(s))add({kind:'code',f,side,line:i+1,text:s})});
   });
  });
 }
 if(SQ.scope==='comments'){
  D.threads.forEach(t=>t.comments.forEach(c=>{re.lastIndex=0;if(re.test(c.t)||re.test(c.a)){add({kind:'thread',t,c})}}));
  drafts.forEach(d=>{re.lastIndex=0;if(re.test(d.text||''))add({kind:'draft',d})});
 }
 return{out,err:null,re,capped:out.length>=LIM};
}
function openHit(h){
 if(h.kind==='code'){
  st.file=D.files.indexOf(h.f);st.tab='diff';
  if(h.side==='b'){st.from=0;st.to=latestId()}else{st.from=0;st.to=latestId()}
  st.focus={side:h.side,line:h.line};render();
 }else if(h.kind==='thread'){
  if(h.t.path==='(general)'){st.file=-1;render()}else{st.file=D.files.findIndex(f=>f.path===h.t.path);st.tab='diff';if(st.file<0){st.file=-1;render();return}jump(h.t)}
 }else{st.file=-2;render()}
}
function markIn(text,re){
 const out=[];let last=0,m;re.lastIndex=0;
 while((m=re.exec(text))&&m[0]!==''){out.push(text.slice(last,m.index),el('mark',{class:'sr'},m[0]));last=m.index+m[0].length;if(out.length>40)break}
 out.push(text.slice(last));return out;
}
function searchView(m){
 const q=el('input',{type:'search',id:'sq',placeholder:'Search the '+prov().request,style:'width:320px'});q.value=SQ.q;
 const sc=el('select',{},[['new','Code, latest '+prov().iter],['old','Code, original'],['both','Code, both'],['comments','Comments and drafts']].map(([v,l])=>el('option',{value:v,...(SQ.scope===v?{selected:''}:{})},l)));
 const cs=el('input',{type:'checkbox',...(SQ.cs?{checked:''}:{})}),re=el('input',{type:'checkbox',...(SQ.re?{checked:''}:{})});
 const res=el('div');
 const run=()=>{
  SQ.q=q.value;SQ.scope=sc.value;SQ.cs=cs.checked;SQ.re=re.checked;
  const r=searchHits();res.replaceChildren();
  if(r.err){res.append(el('p',{class:'fail'},r.err));return}
  if(!SQ.q){return}
  const files=new Set(r.out.map(h=>h.f?h.f.path:h.t?h.t.path:'drafts'));
  res.append(el('p',{class:'mut'},r.out.length+(r.capped?'+':'')+' match'+(r.out.length===1?'':'es')+' in '+files.size+' place'+(files.size===1?'':'s')+(r.capped?'. Showing the first 500, narrow the search.':'')));
  let cur=null;
  r.out.forEach(h=>{
   const key=h.f?h.f.path:h.t?h.t.path:'Drafts';
   if(key!==cur){cur=key;res.append(el('h4',{class:'fh'},key))}
   if(h.kind==='code')res.append(el('div',{class:'hit',onclick:()=>openHit(h)},el('span',{class:'mut ln'},(h.side==='a'?'orig ':'')+'line '+h.line),el('code',{},...markIn(h.text.trim().slice(0,300),r.re))));
   else if(h.kind==='thread')res.append(el('div',{class:'hit',onclick:()=>openHit(h)},el('span',{class:'mut'},'#'+h.t.id+' '+h.c.a+'  '),...markIn(clip(h.c.t,300),r.re)));
   else res.append(el('div',{class:'hit',onclick:()=>openHit(h)},el('span',{class:'mut'},'draft  '),...markIn(clip(h.d.text,300),r.re)));
  });
  if(!r.out.length)res.append(el('p',{},'Nothing found.'));
 };
 q.onkeydown=e=>{if(e.key==='Enter')run()};sc.onchange=run;cs.onchange=run;re.onchange=run;
 m.append(el('h2',{},'Search'),el('div',{},q,' ',sc,' ',el('label',{},cs,' Match case'),' ',el('label',{},re,' Pattern (regex)'),' ',el('button',{class:'primary',onclick:run},'Search')),
  el('p',{class:'mut'},'Searches the files of this '+prov().request+', not the whole repository. Click a result to open it.'),res);
 if(SQ.q)run();
}
