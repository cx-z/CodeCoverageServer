const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {test}=require('node:test');
const vm=require('node:vm');
const source=readFileSync(new URL('../../ioscoverage/web/static/memory.js',`file://${__filename}`),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const summary={valid_points:2,valid_seconds:1,footprint:{peak_bytes:100,warning:{total_seconds:0},limit:{total_seconds:0}},rss:{peak_bytes:120}};
const cycle=id=>({id,project:'Project '+id,platform:'ios',started:1,ended:2,attempt_count:1,round_count:1,
  active_attempts:0,status:'complete',result:'success_recomputed',summary,analysis_seconds:1,
  thresholds:{warning_bytes:2e9,limit_bytes:2.5e9},curve:{points:[],gaps:[]},attempts:[{id:'execution-'+id,started:1,ended:2,result:'success_recomputed'}]});

async function page(initial=[cycle('a'),cycle('b')]) {
  const elements=new Map(),requests=[];
  let now=Date.now(),poll;
  class PageDate extends Date {static now(){return now;}}
  function element(tag) {
    return {tag,children:[],hidden:true,open:false,value:'',
      append(...items){for(const item of items){item.parent=this;this.children.push(item);}},
      replaceChildren(...items){this.children=[];this.append(...items);},
      insertBefore(item,before){item.parent=this;const index=this.children.indexOf(before);if(index<0)this.children.push(item);else this.children.splice(index,0,item);},
      remove(){this.parent.children=this.parent.children.filter(item=>item!==this);},
      setAttribute(name,value){this[name]=value;},scrollIntoView(){}};
  }
  const document={hidden:false,createElement:element,addEventListener(){},getElementById(id){
    if(!elements.has(id))elements.set(id,element('div'));return elements.get(id);
  }};
  document.getElementById('overview-window').value='1800';
  const context=vm.createContext({document,URLSearchParams,Date:PageDate,setInterval(callback){poll=callback;},
    FormData:class {constructor(form){this.entries=form.entries||[];}[Symbol.iterator](){return this.entries[Symbol.iterator]();}},
    window:{MemoryCharts:{render(){},bytes:value=>value==null?'Unavailable':String(value),stamp:value=>String(value)}},
    fetch(url){return new Promise(resolve=>requests.push({url,resolve(value){resolve({ok:true,json:async()=>value});}}));}
  });
  vm.runInContext(source,context);
  assert.match(requests[0].url,/view=cycles/);
  requests.shift().resolve({cycles:initial,total:initial.length});await flush();
  return {document,requests,$:id=>document.getElementById(id),poll(){now+=6000;poll();}};
}

test('newer Cycle selection wins when requests finish out of order',async()=>{
  const p=await page();
  const rows=p.$('tasks').children;
  rows[0].taskButton.onclick();const older=p.requests.shift();
  rows[1].taskButton.onclick();const newer=p.requests.shift();
  assert.equal(p.$('execution-details').hidden,true);
  newer.resolve(cycle('b'));await flush();
  older.resolve(cycle('a'));await flush();
  assert.equal(p.$('cycle-heading').textContent,'Project b');
  assert.equal(p.$('execution-details').open,false);
  assert.equal(p.$('execution-details').hidden,false);
});

test('changing filters invalidates a pending Cycle and hides its controls',async()=>{
  const p=await page();
  p.$('tasks').children[0].taskButton.onclick();const pending=p.requests.shift();
  p.$('filters').onsubmit({preventDefault(){},target:{entries:[['project','Elsewhere']]}});
  pending.resolve(cycle('a'));await flush();
  assert.equal(p.$('cycle-detail').hidden,true);
  assert.match(p.requests[0].url,/project=Elsewhere/);
});

test('execution drilldown keeps the original task API and export identity',async()=>{
  const p=await page();
  p.$('tasks').children[0].taskButton.onclick();p.requests.shift().resolve(cycle('a'));await flush();
  p.$('execution-details').open=true;
  p.$('execution-picker').onchange({target:{value:'execution-a'}});
  assert.match(p.requests[0].url,/\/tasks\/execution-a\?stage_offset=0$/);
  assert.match(p.requests[1].url,/\/tasks\/execution-a\/curve$/);
  p.requests.shift().resolve({id:'execution-a',project:'Project a',started:1,ended:2,status:'complete',summary,stages:[]});
  p.requests.shift().resolve({points:[],gaps:[],main_context:{points:[]}});await flush();
  assert.equal(p.$('detail-content').hidden,false);
  assert.ok(p.$('exports').children.every(link=>link.href.includes('/tasks/execution-a/export')));
  assert.equal(p.$('diagnostic-submit').disabled,true);
});

test('interrupted execution never appears Analyzing or enables diagnostics',async()=>{
  const stopped={...cycle('a'),result:null,ended:null,observed_until:2,unknown_attempts:1,
    observation_state:'interrupted',status:'degraded'};
  const p=await page([stopped]);
  const result=p.$('tasks').children[0].cellsList[1].children[0].textContent;
  assert.equal(result,'Observation interrupted');
  p.$('tasks').children[0].taskButton.onclick();p.requests.shift().resolve(stopped);await flush();
  assert.match(p.$('cycle-status').textContent,/execution end unknown/);
  p.$('execution-details').open=true;
  p.$('execution-picker').onchange({target:{value:'execution-a'}});
  p.requests.shift().resolve({id:'execution-a',project:'Project a',started:1,ended:null,
    status:'interrupted',observation_state:'interrupted',summary,stages:[]});
  p.requests.shift().resolve({points:[],gaps:[],main_context:{points:[]}});await flush();
  assert.match(p.$('detail-status').textContent,/execution end unknown/);
  assert.equal(p.$('diagnostic-submit').disabled,true);
});

test('old unknown history does not hide the latest completed result',async()=>{
  const p=await page([{...cycle('a'),unknown_attempts:1,ended:null,observed_until:2}]);
  const result=p.$('tasks').children[0].cellsList[1].children[0].textContent;
  assert.equal(result,'Completed');
});

test('archived Cycle replaces the latest outcome and reopening restores it on polling',async()=>{
  const archived={...cycle('a'),cycle_status:'archived',result:'current_build_not_found',
    attempts:[{id:'execution-a',started:1,ended:2,result:'current_build_not_found'}]};
  const p=await page([archived,cycle('b')]);
  const cells=p.$('tasks').children[0].cellsList;
  assert.equal(cells[1].children[0].textContent,'Archived');
  assert.equal(cells[1].children[1].textContent,'iOS / LLVM');
  assert.equal(p.$('tasks').children[1].cellsList[1].children[0].textContent,'Completed');
  p.$('tasks').children[0].taskButton.onclick();p.requests.shift().resolve(archived);await flush();
  assert.match(p.$('execution-picker').children[1].textContent,/current build not found/);
  p.poll();p.requests.shift().resolve({cycles:[{...archived,cycle_status:'active'}],total:1});await flush();
  assert.equal(cells[1].children[0].textContent,'current build not found');
  assert.equal(cells[1].children[1].textContent,'iOS / LLVM · latest execution');
});

test('polling updates execution text from live to interrupted without changing its identity',async()=>{
  const live={...cycle('a'),result:null,ended:null,active_attempts:1,observation_state:'recording',
    attempts:[{id:'execution-a',started:1,ended:null,result:null,generation:3,observation_state:'recording'}]};
  const stopped={...live,active_attempts:0,unknown_attempts:1,observation_state:'interrupted',
    attempts:[{...live.attempts[0],observation_state:'interrupted'}]};
  const p=await page([live]);
  p.$('tasks').children[0].taskButton.onclick();p.requests.shift().resolve(live);await flush();
  const picker=p.$('execution-picker');
  assert.match(picker.children[1].textContent,/Live observation/);
  picker.value='execution-a';picker.onchange({target:picker});
  // The execution disclosure stays closed, so this poll only reloads the Cycle.
  p.poll();p.requests.shift().resolve({cycles:[stopped],total:1});await flush();
  assert.match(p.requests[0].url,/\/cycles\/a\?/);
  p.requests.shift().resolve(stopped);await flush();
  assert.match(p.$('cycle-status').textContent,/execution end unknown/);
  assert.match(picker.children[1].textContent,/Observation interrupted/);
  assert.doesNotMatch(picker.children[1].textContent,/Live observation/);
  assert.equal(picker.value,'execution-a');
});
