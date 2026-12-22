/* ---------- narrow screens: the file list slides over from ☰ ---------- */
(()=>{
 const side=$('#side'),btn=$('#side-toggle'),narrow=matchMedia('(max-width: 820px)'),scrim=el('div',{class:'side-scrim'});
 document.body.append(scrim);
 const isOpen=()=>document.body.classList.contains('side-open');
 const set=(open,focus)=>{
  open=open&&narrow.matches;
  document.body.classList.toggle('side-open',open);btn.setAttribute('aria-expanded',String(open));
  for(const e of [$('#view'),$('#bar')])e.inert=open;
  if(!open&&focus)btn.focus();
 };
 btn.onclick=()=>set(!isOpen());
 scrim.onclick=()=>set(false,true);
 side.addEventListener('click',e=>{if(e.target.closest('.nv')&&!e.target.closest('input'))set(false)});
 narrow.addEventListener('change',()=>set(false));
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&isOpen())set(false,true)});
})();
