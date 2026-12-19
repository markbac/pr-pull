/* ---------- drafts (kept in this browser, exported for --post) ---------- */
const KEY='adopr-'+D.pr.repo+'-'+D.pr.id;
let drafts=[];try{drafts=JSON.parse(localStorage.getItem(KEY)||'[]')}catch(e){}
const persist=()=>{try{localStorage.setItem(KEY,JSON.stringify(drafts))}catch(e){}};
const iterSha=id=>{const it=(D.iterations||[]).find(x=>x.id===id);return (it&&it.sha)||undefined};
const addDraft=d=>{if(d.kind==='new'&&d.path&&!d.commit&&d.iter){const s=iterSha(d.iter);if(s)d.commit=s}drafts.push(d);persist();render()};
const rmDraft=d=>{drafts=drafts.filter(x=>x!==d);persist();render()};
const STATUS=[['','No status change'],['fixed','Resolved'],['wontFix',"Won't fix"],['closed','Closed'],['byDesign','By design'],['active','Active'],['pending','Pending']];
function editor(o){
 const ta=el('textarea',{rows:'3',placeholder:o.placeholder||'Write a comment'});if(o.value)ta.value=o.value;
 const sel=o.status?el('select',{},STATUS.map(([v,l])=>el('option',{value:v},l))):null;
 const add=el('button',{class:'primary',onclick:()=>{const t=ta.value.trim(),s=sel?sel.value:'';if(!t&&!s)return;o.onAdd(t,s)}},'Add to drafts');
 return el('div',{class:'ed'},ta,el('div',{},sel?['Status: ',sel,' ']:null,add));
}
function draftView(d,editable){
 const head=d.kind==='reply'?'Draft reply to thread #'+d.threadId+(d.status?' · set status: '+d.status:''):
  'Draft comment'+(d.path?' on '+d.path+(d.line?' line '+d.line+(d.endLine?'-'+d.endLine:''):' (whole file)')+' ('+itLabel(d.iter)+')':' on the PR');
 let body;
 if(editable){body=el('textarea',{rows:'3',style:'width:100%'});body.value=d.text;body.oninput=()=>{d.text=body.value;persist()}}
 else body=el('div',{class:'ct'},d.text);
 return el('div',{class:'draft'},el('div',{class:'th mut'},head),body,d.error?el('div',{class:'fail'},'Failed: '+d.error):null,el('button',{class:'danger',onclick:()=>rmDraft(d)},'Remove'));
}
function exportDrafts(){
 const blob=new Blob([JSON.stringify({version:1,pr:D.pr.id,repo:D.pr.repo,drafts},null,2)],{type:'application/json'});
 const a=el('a',{href:URL.createObjectURL(blob),download:'drafts-'+D.pr.id+'.json'});
 document.body.append(a);a.click();a.remove();
}

