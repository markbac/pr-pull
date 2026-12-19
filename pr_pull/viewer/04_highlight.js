/* ---------- syntax highlighting: C, Python, Markdown ---------- */
const KW=new Set('auto break case const continue default do else enum extern for goto if inline register restrict return sizeof static struct switch typedef union volatile while _Bool _Static_assert'.split(' '));
const TY=new Set('void char short int long float double signed unsigned bool size_t ssize_t ptrdiff_t FILE'.split(' '));
const CN=new Set(['NULL','true','false','TRUE','FALSE']);
const NUM=/(?:0[xX][0-9a-fA-F]+|0[bB][01]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[uUlLfF]*/y;
const IDR=/[A-Za-z_]\w*/y;
function tokenise(src){
 const out=[[]];let plain='';
 const put=(cls,txt)=>{txt.split('\n').forEach((p,i)=>{if(i>0)out.push([]);if(p)out[out.length-1].push([cls,p])})};
 const flush=()=>{if(plain){put('',plain);plain=''}};
 const emit=(cls,txt)=>{flush();put(cls,txt)};
 const n=src.length;let i=0;
 while(i<n){
  const c=src[i];
  if(c==='/'&&src[i+1]==='*'){let j=src.indexOf('*/',i+2);j=j<0?n:j+2;emit('tc',src.slice(i,j));i=j;continue}
  if(c==='/'&&src[i+1]==='/'){let j=src.indexOf('\n',i);if(j<0)j=n;emit('tc',src.slice(i,j));i=j;continue}
  if(c==='"'||c==="'"){let j=i+1;while(j<n&&src[j]!==c&&src[j]!=='\n'){if(src[j]==='\\')j++;j++}j=Math.min(j+1,n);emit('ts',src.slice(i,j));i=j;continue}
  if(c==='#'&&/^[ \t]*$/.test(src.slice(src.lastIndexOf('\n',i-1)+1,i))){
   const m=/#[ \t]*\w+/y;m.lastIndex=i;const r=m.exec(src);
   if(r){emit('tp',r[0]);i+=r[0].length;
    if(/include/.test(r[0])){const h=/[ \t]*<[^>\n]*>/y;h.lastIndex=i;const q=h.exec(src);if(q){emit('ts',q[0]);i+=q[0].length}}
    continue}
  }
  if(/[0-9]/.test(c)||(c==='.'&&/[0-9]/.test(src[i+1]||''))){NUM.lastIndex=i;const r=NUM.exec(src);if(r){emit('tn',r[0]);i+=r[0].length;continue}}
  if(/[A-Za-z_]/.test(c)){IDR.lastIndex=i;const w=IDR.exec(src)[0];i+=w.length;
   let cls='';if(KW.has(w))cls='tk';else if(TY.has(w)||/_t$/.test(w))cls='tt';else if(CN.has(w))cls='tn';else if(/^[ \t]*\(/.test(src.slice(i,i+40)))cls='tf';
   emit(cls,w);continue}
  plain+=c;i++;
 }
 flush();return out;
}
const PYKW=new Set('and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'.split(' '));
const PYTY=new Set('int str float bool list dict set tuple bytes bytearray frozenset complex object type'.split(' '));
const PYCN=new Set(['True','False','None']);
const PYNUM=/(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[jJ]?)/y;
const PYSTR=/(?:[rRbBuUfF]{1,2})?(?:'{3}|"{3}|'|")/y;
function tokenisePy(src){
 const out=[[]];let plain='';
 const put=(cls,txt)=>{txt.split('\n').forEach((p,i)=>{if(i>0)out.push([]);if(p)out[out.length-1].push([cls,p])})};
 const flush=()=>{if(plain){put('',plain);plain=''}};
 const emit=(cls,txt)=>{flush();put(cls,txt)};
 const n=src.length;let i=0,expect='';
 while(i<n){
  const c=src[i];
  if(c==='#'){let j=src.indexOf('\n',i);if(j<0)j=n;emit('tc',src.slice(i,j));i=j;continue}
  if(/['"rRbBuUfF]/.test(c)&&(i===0||!/\w/.test(src[i-1]))){
   PYSTR.lastIndex=i;const r=PYSTR.exec(src);
   if(r){const q=r[0].replace(/^[A-Za-z]+/,'');let j=i+r[0].length;
    if(q.length===3){while(j<n&&!src.startsWith(q,j)){if(src[j]==='\\')j++;j++}j=Math.min(j+3,n)}
    else{while(j<n&&src[j]!==q&&src[j]!=='\n'){if(src[j]==='\\')j++;j++}j=Math.min(j+1,n)}
    emit('ts',src.slice(i,j));i=j;continue}
  }
  if(c==='@'&&/^[ \t]*$/.test(src.slice(src.lastIndexOf('\n',i-1)+1,i))){const m=/@[\w.]+/y;m.lastIndex=i;const r=m.exec(src);if(r){emit('tp',r[0]);i+=r[0].length;continue}}
  if(/[0-9]/.test(c)||(c==='.'&&/[0-9]/.test(src[i+1]||''))){PYNUM.lastIndex=i;const r=PYNUM.exec(src);if(r){emit('tn',r[0]);i+=r[0].length;continue}}
  if(/[A-Za-z_]/.test(c)){IDR.lastIndex=i;const w=IDR.exec(src)[0];i+=w.length;
   let cls='';
   if(expect){cls=expect;expect=''}
   else if(PYKW.has(w)){cls='tk';if(w==='def')expect='tf';else if(w==='class')expect='tt'}
   else if(PYCN.has(w))cls='tn';else if(PYTY.has(w))cls='tt';else if(/^[ \t]*\(/.test(src.slice(i,i+40)))cls='tf';
   emit(cls,w);continue}
  plain+=c;i++;
 }
 flush();return out;
}
function mdInline(s,toks){
 const re=/`[^`]*`|\*\*[^*]+\*\*|__[^_]+__|\*[^*\s][^*]*\*|\[[^\]]*\]\([^)]*\)/g;let last=0,m;
 while((m=re.exec(s))){
  if(m.index>last)toks.push(['',s.slice(last,m.index)]);
  const t=m[0];
  if(t[0]==='`')toks.push(['ts',t]);
  else if(t[0]==='['){const k=t.indexOf('](');toks.push(['tf',t.slice(0,k+1)],['tc',t.slice(k+1)])}
  else toks.push(['tt',t]);
  last=re.lastIndex;
 }
 if(last<s.length)toks.push(['',s.slice(last)]);
}
function tokeniseMd(src){
 const out=[];let fence=false;
 for(const line of src.split('\n')){
  const toks=[];out.push(toks);
  if(/^\s*(```|~~~)/.test(line)){toks.push(['tp',line]);fence=!fence;continue}
  if(fence){if(line)toks.push(['ts',line]);continue}
  if(/^#{1,6}\s/.test(line)||/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)){toks.push(['tk',line]);continue}
  if(/^\s*>/.test(line)){toks.push(['tc',line]);continue}
  let rest=line;const m=/^(\s*(?:[-*+]|\d+[.)])\s+)/.exec(line);
  if(m){toks.push(['tp',m[1]]);rest=line.slice(m[1].length)}
  mdInline(rest,toks);
 }
 return out;
}
function langOf(path){
 const m=/\.([A-Za-z0-9]+)$/.exec(path);if(!m)return null;
 const e=m[1].toLowerCase();
 if(['c','h','cc','cpp','cxx','hpp'].includes(e))return ['c',tokenise];
 if(['py','pyw'].includes(e))return ['py',tokenisePy];
 if(['md','markdown'].includes(e))return ['md',tokeniseMd];
 return null;
}
const hlCache=new Map();
function hl(path,text){
 const lang=langOf(path);
 if(text==null||!lang)return null;
 const key=lang[0]+':'+text;
 let r=hlCache.get(key);
 if(!r){r=lang[1](text.replace(/\r\n/g,'\n'));if(r.length&&r[r.length-1].length===0)r.pop();hlCache.set(key,r)}
 return r;
}

