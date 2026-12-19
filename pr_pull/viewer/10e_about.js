/* ---------- About view: tool versions, config sources, analysers and docs ---------- */
function aboutView(m){
 const ab=D.about||{},cfg=ab.configs||{},docs=ab.docs||{};
 const ver=ab.version||(D.tool&&D.tool.version)||'unknown';
 const dt=ab.date||(D.tool&&D.tool.date)||'';
 const py=ab.python||'unknown';
 const provLabel=ab.provider||(prov()&&prov().label)||'unknown';
 const repo=ab.repo||(D.pr&&D.pr.repo)||'';
 const pulled=ab.pulled_at||'unknown';
 const cs=D.live&&D.live.cstdcheck;

 m.append(
  el('h2',{},'About pr_pull'),
  el('p',{class:'mut'},'Local code review tool for Azure DevOps Server, GitHub and GitLab pull/merge requests. Standard library Python only.'),
  el('div',{class:'cards'},
   el('div',{class:'card'},'pr_pull version',el('b',{},'v'+ver),dt),
   el('div',{class:'card'},'Python',el('b',{},py),'runtime'),
   el('div',{class:'card'},'Provider',el('b',{},provLabel),repo||'repository'),
   el('div',{class:'card'},'Snapshot pulled',el('b',{style:'font-size:15px'},pulled),'snapshot time')
  )
 );

 m.append(
  el('h3',{},'Configuration sources'),
  tbl(['Area','Active source'],[
   el('tr',{},el('td',{},'Pipeline static analysis'),el('td',{},cfg.analysis||'not loaded')),
   el('tr',{},el('td',{},'Local Python and Markdown checks'),el('td',{},cfg.local||'built-in defaults')),
   el('tr',{},el('td',{},'C coding standards (cstdcheck)'),el('td',{},cfg.cstdcheck||'not enabled'))
  ])
 );

 const cstdStatus=(cs&&cs.ran)||ab.cstdcheck_ran?'ran':(ab.cstdcheck_status||(cs&&cs.disabled?'disabled':(cs&&!cs.available?'not applicable':'not enabled')));
 const anRows=[
  el('tr',{},
   el('td',{},el('b',{},'Built-in checks')),
   el('td',{},el('span',{class:'st-pill ok'},'built-in')),
   el('td',{},'v'+ver),
   el('td',{},'Included'),
   el('td',{},'C, Python, Markdown and general review rules')
  ),
  el('tr',{},
   el('td',{},el('b',{},'cstdcheck')),
   el('td',{},el('span',{class:'st-pill '+(cstdStatus==='ran'?'ok':'mut-pill')},cstdStatus)),
   el('td',{},'v'+ver),
   el('td',{},'Included'),
   el('td',{},'C coding standards checker (opt-in)')
  )
 ];
 (ab.analysers||[]).forEach(a=>{
  const stCls=a.status==='ran'?'ok':(a.available?'avail':'mut-pill');
  const stTxt=a.status==='ran'?'ran':(a.available?'installed (not needed)':'not installed');
  const vTxt=a.available?(a.version||'unknown'):'-';
  anRows.push(el('tr',{},
   el('td',{},el('b',{},a.name)),
   el('td',{},el('span',{class:'st-pill '+stCls},stTxt)),
   el('td',{},vTxt),
   el('td',{},a.licence||''),
   el('td',{},a.purpose||'')
  ));
 });
 m.append(
  el('h3',{},'Local analysers'),
  el('p',{class:'mut'},'Optional external analysers are invoked as separate programs only (never imported into pr_pull). GPL-licensed tools (cppcheck, flawfinder) remain standalone executables.'),
  tbl(['Tool','Status','Version','Licence','Purpose'],anRows)
 );

 const ug=docs.user_guide||'https://github.com/markbac/pr-pull/blob/main/docs/user-guide.md';
 const arch=docs.architecture||'https://github.com/markbac/pr-pull/blob/main/docs/architecture.md';
 m.append(
  el('h3',{},'Documentation'),
  el('p',{},
   el('a',{href:ug,target:'_blank',rel:'noopener noreferrer'},'User guide (docs/user-guide.md)'),
   ' · ',
   el('a',{href:arch,target:'_blank',rel:'noopener noreferrer'},'Architecture (docs/architecture.md)')
  ),
  el('p',{class:'mut'},'Press ',el('kbd',{},'?'),' at any time for in-app help and keyboard shortcuts, or run ',el('code',{class:'code'},'python pr_pull.py --help'),' / ',el('code',{class:'code'},'--tools'),' on the command line.')
 );
}
