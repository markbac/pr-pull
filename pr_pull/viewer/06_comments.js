/* ---------- views ---------- */
function commentBlock(t,inline){
 const slot=el('div');
 const box=el('div',{class:'thread',...(inline?{id:'t-'+t.id}:{})},
  el('div',{class:'th'},'#'+t.id+' · '+t.status+' · '+itLabel(t.iter)+(t.line?' · line '+t.line+(t.side==='left'?' (old side)':''):'')),
  t.comments.map(c=>el('div',{},el('b',{},c.a),' ',el('span',{class:'mut'},c.d),el('div',{class:'ct'},c.t))));
 drafts.filter(d=>d.kind==='reply'&&d.threadId===t.id).forEach(d=>box.append(draftView(d,false)));
 box.append(el('button',{onclick:()=>{slot.replaceChildren(editor({placeholder:'Reply to this thread',status:t.status!=='comment',onAdd:(text,status)=>addDraft({kind:'reply',threadId:t.id,text,status})}))}},'Reply'),slot);
 return box;
}
