let D=JSON.parse(document.getElementById('data').textContent);
const el=(tag,props={},...kids)=>{const e=document.createElement(tag);for(const[k,v]of Object.entries(props)){if(k==='onclick')e.onclick=v;else if(k==='oninput')e.oninput=v;else if(k==='class')e.className=v;else e.setAttribute(k,v)}for(const c of kids.flat())if(c!=null)e.append(c);return e};
const $=s=>document.querySelector(s);
const SEVL={error:'High',warning:'Medium',note:'Low'};
const sevBadge=s=>el('span',{class:'sevb '+s},SEVL[s]||s);
const latestId=()=>D.iterations.length?D.iterations[D.iterations.length-1].id:0;
const st={file:-1,from:0,to:latestId(),split:true,full:false,ws:true,rf:true,wd:true,tab:'diff',q:'',hideRev:false,an:'changed',show:'all',anf:{cat:'all',sev:'warning',text:'',inPr:true,changed:true,iter:null}}; // file: -1 overview, -2 drafts, -3 analysis
const itLabel=i=>i===0?'Original (base)':'Iteration '+i;
const endOf=t=>t.endLine||t.line;
const threadsFor=p=>D.threads.filter(t=>t.path===p);
const contentAt=(f,id)=>{let r=null;for(const v of f.versions)if(v.i<=id)r=v.t;return r};
const lines=s=>s==null?[]:s.replace(/\r\n/g,'\n').split('\n').filter((x,i,a)=>!(i===a.length-1&&x===''));

