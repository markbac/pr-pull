let D=JSON.parse(document.getElementById('data').textContent);
const el=(tag,props={},...kids)=>{const e=document.createElement(tag);for(const[k,v]of Object.entries(props)){if(k==='onclick')e.onclick=v;else if(k==='oninput')e.oninput=v;else if(k==='class')e.className=v;else e.setAttribute(k,v)}for(const c of kids.flat())if(c!=null)e.append(c);return e};
const $=s=>document.querySelector(s);
const SEVL={error:'High',warning:'Medium',note:'Low'};
const sevBadge=s=>el('span',{class:'sevb '+s},SEVL[s]||s);
const latestId=()=>D.iterations.length?D.iterations[D.iterations.length-1].id:0;
const DEFAULT_PROV={name:'ado',label:'Azure DevOps',request:'PR',request_full:'Pull request',iter:'iteration',iters:'iterations',iter_short:'Iter',reviewers_label:'Reviewers',changes_label:'votes',open_status:'active',open_label:'active',statuses:[['fixed','Resolved'],['wontFix',"Won't fix"],['closed','Closed'],['byDesign','By design'],['active','Active'],['pending','Pending']],separate_write_token:true,history_url_style:'ado',open_pr_states:['active']};
const prov=()=>D.provider||DEFAULT_PROV;
const cap=s=>s?s[0].toUpperCase()+s.slice(1):'';
const isOpenThread=t=>t.status===prov().open_status;
const st={file:-1,from:0,to:latestId(),split:true,full:false,ws:true,rf:true,wd:true,tab:'diff',q:'',hideRev:false,an:'changed',show:'all',anf:{cat:'all',sev:'warning',text:'',inPr:true,changed:true,iter:null}}; // file: -1 overview, -2 drafts, -3 analysis
const itLabel=i=>i===0?'Original (base)':cap(prov().iter)+' '+i;
const commitUrl=(g,id)=>prov().history_url_style==='gitlab'?g.web+'/-/commit/'+id:g.web+'/commit/'+id;
const historyUrl=(g,path)=>{
 const s=prov().history_url_style,rel=path.replace(/^\/+/,'');
 if(s==='gitlab')return g.web+'/-/commits/'+encodeURIComponent(g.branch)+'/'+rel;
 if(s==='github')return g.web+'/commits/'+encodeURIComponent(g.branch)+'/'+rel;
 return g.web+'?path='+encodeURIComponent(path)+'&version=GB'+encodeURIComponent(g.branch)+'&_a=history';
};
const endOf=t=>t.endLine||t.line;
const threadsFor=p=>D.threads.filter(t=>t.path===p);
const contentAt=(f,id)=>{let r=null;for(const v of f.versions)if(v.i<=id)r=v.t;return r};
const lines=s=>s==null?[]:s.replace(/\r\n/g,'\n').split('\n').filter((x,i,a)=>!(i===a.length-1&&x===''));

