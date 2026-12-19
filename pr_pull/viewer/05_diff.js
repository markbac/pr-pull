/* ---------- diff ---------- */
/* Code that only moves between lines has the same tokens. Comments count as tokens, so changed comments are never hidden. */
const TOK=/\/\*[\s\S]*?\*\/|\/\/[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[A-Za-z_]\w*|\d[\w.]*|<<=|>>=|\.\.\.|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||[-+*\/%&|^]=|\S/g;
const sameTokens=(x,y)=>{const p=x.match(TOK),q=y.match(TOK);return !!p&&!!q&&p.length===q.length&&p.every((t,i)=>t===q[i])};
const cLike=p=>/\.(c|h|cc|cpp|cxx|hpp|hh|java|cs|js|ts|go|rs|kt|swift)$/i.test(p);
/* Core line diff on comparison keys: returns [[type,indexInA,indexInB]] with -1 where a side has no line. */
function lcsOps(ka,kb){
 let p=0;while(p<ka.length&&p<kb.length&&ka[p]===kb[p])p++;
 let ea=ka.length,eb=kb.length;while(ea>p&&eb>p&&ka[ea-1]===kb[eb-1]){ea--;eb--}
 const A=ka.slice(p,ea),B=kb.slice(p,eb),n=A.length,m=B.length,r=[];
 for(let k=0;k<p;k++)r.push([' ',k,k]);
 if(n*m>25e6){for(let i=0;i<n;i++)r.push(['-',p+i,-1]);for(let j=0;j<m;j++)r.push(['+',-1,p+j])}
 else{
  const w=m+1,L=new Uint32Array((n+1)*w);
  for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--)L[i*w+j]=A[i]===B[j]?L[(i+1)*w+j+1]+1:Math.max(L[(i+1)*w+j],L[i*w+j+1]);
  let i=0,j=0;
  while(i<n&&j<m){if(A[i]===B[j]){r.push([' ',p+i,p+j]);i++;j++}else if(L[(i+1)*w+j]>=L[i*w+j+1]){r.push(['-',p+i,-1]);i++}else{r.push(['+',-1,p+j]);j++}}
  while(i<n){r.push(['-',p+i,-1]);i++}while(j<m){r.push(['+',-1,p+j]);j++}
 }
 for(let k=0;k<ka.length-ea;k++)r.push([' ',ea+k,eb+k]);
 return r;
}
function diff(a,b,ign,same){
 const norm=ign?(x=>x.replace(/\s+/g,'')):(x=>x);
 let seq;
 if(!ign)seq=lcsOps(a.map(norm),b.map(norm));
 else{
  // Blank lines are whitespace too, so they take no part in the comparison and are never shown as changes.
  const ia=[],ib=[];a.forEach((x,i)=>{if(x.trim()!=='')ia.push(i)});b.forEach((x,j)=>{if(x.trim()!=='')ib.push(j)});
  const c=lcsOps(ia.map(i=>norm(a[i])),ib.map(j=>norm(b[j])));
  seq=[];let pa=0,pb=0;
  const gap=(ta,tb)=>{
   const na=ta-pa,nb=tb-pb,k=Math.min(na,nb);
   for(let u=0;u<k;u++)seq.push([' ',pa+u,pb+u]);
   for(let u=k;u<na;u++)seq.push(['x',pa+u,-1]);
   for(let u=k;u<nb;u++)seq.push([' ',-1,pb+u]);
   pa=ta;pb=tb;
  };
  for(const[t,i,j]of c){
   const oa=i>=0?ia[i]:pa,ob=j>=0?ib[j]:pb;
   gap(oa,ob);
   seq.push([t,i>=0?oa:-1,j>=0?ob:-1]);
   if(i>=0)pa=oa+1;if(j>=0)pb=ob+1;
  }
  gap(a.length,b.length);
 }
 const ops=[];let ai=1,bi=1;
 for(const[t,i,j]of seq){
  if(t==='x'){ai++;continue}
  if(t==='-'){ops.push({t,s:a[i],x:i,src:'a',a:ai++,b:null})}
  else if(t==='+'){ops.push({t,s:b[j],x:j,src:'b',a:null,b:bi++})}
  else if(i<0){ops.push({t,s:b[j],x:j,src:'b',a:null,b:bi++})}
  else{ops.push({t,s:b[j],x:j,src:'b',a:ai++,b:bi++})}
 }
  if(same)for(let i=0;i<ops.length;){
  if(ops[i].t===' '){i++;continue}
  let j=i;while(j<ops.length&&ops[j].t!==' ')j++;
  const run=ops.slice(i,j),d=run.filter(o=>o.t==='-'),n=run.filter(o=>o.t==='+');
  if(d.length&&n.length&&d.length<=200&&n.length<=200){
   const J=(x,i,k)=>x.slice(i,i+k).map(o=>o.s).join('\n');
   let p=0,q=0;
   while(p<d.length&&q<n.length){
    let hit=null;
    for(let t=2;t<=16&&!hit;t++)for(let k=1;k<t&&!hit;k++){const l=t-k;if(p+k<=d.length&&q+l<=n.length&&same(J(d,p,k),J(n,q,l)))hit=[k,l]}
    if(hit){for(let u=0;u<hit[0];u++)d[p+u].rf=true;for(let u=0;u<hit[1];u++)n[q+u].rf=true;p+=hit[0];q+=hit[1]}else{p++;q++}
   }
  }
  i=j;
 }
 return ops;
}
function pairs(ops){
 const rows=[];let i=0;
 while(i<ops.length){
  if(ops[i].t===' '){rows.push({l:ops[i],r:ops[i]});i++;continue}
  const d=[],a=[];while(i<ops.length&&ops[i].t!==' '){(ops[i].t==='-'?d:a).push(ops[i]);i++}
  for(let k=0;k<Math.max(d.length,a.length);k++)rows.push({l:d[k]||null,r:a[k]||null});
 }
 return rows;
}

/* Word-level marks inside a changed line. Returns character ranges for each side, or null if nothing is shared. */
const WT=/\w+|\s+|[^\w\s]/g;
function wordRanges(a,b,ws){
 if(a.length>600||b.length>600)return null;
 const x=a.match(WT)||[],y=b.match(WT)||[],n=x.length,m=y.length,w=m+1;
 const sp=s=>/^\s/.test(s),eq=(p,q)=>p===q||(ws&&sp(p)&&sp(q));
 const L=new Uint16Array((n+1)*w);
 for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--)L[i*w+j]=eq(x[i],y[j])?L[(i+1)*w+j+1]+1:Math.max(L[(i+1)*w+j],L[i*w+j+1]);
 const ma=new Uint8Array(n).fill(1),mb=new Uint8Array(m).fill(1);
 let i=0,j=0,shared=0;
 while(i<n&&j<m){if(eq(x[i],y[j])){ma[i]=0;mb[j]=0;shared++;i++;j++}else if(L[(i+1)*w+j]>=L[i*w+j+1])i++;else j++}
 if(!shared)return null;
 const rng=(t,mk)=>{const out=[];let pos=0;t.forEach((s,k)=>{const e=pos+s.length;if(mk[k]&&!(ws&&sp(s))){const l=out[out.length-1];if(l&&l[1]===pos)l[1]=e;else out.push([pos,e])}pos=e});return out};
 return{a:rng(x,ma),b:rng(y,mb)};
}
function wdNodes(c,t,pos,wr){
 const out=[];let i=0;
 while(i<t.length){
  const at=pos+i,r=wr.find(([s,e])=>at>=s&&at<e);let j;
  if(r){j=Math.min(t.length,r[1]-pos);out.push(el('span',{class:(c?c+' ':'')+'wd'},t.slice(i,j)))}
  else{const nx=wr.map(q=>q[0]).filter(s=>s>at)[0];j=nx==null?t.length:Math.min(t.length,nx-pos);const s=t.slice(i,j);out.push(c?el('span',{class:c},s):s)}
  i=j;
 }
 return out;
}
