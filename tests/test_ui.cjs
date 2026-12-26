// No browser/account access. Execute the actual UI script with a minimal DOM to
// deterministically exercise overlapping requests; visual checks remain separate.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const A = '11111111-1111-4111-8111-111111111111';
const B = '22222222-2222-4222-8222-222222222222';
class Element {
  constructor() { this.children=[];this.listeners={};this.attrs={};this.dataset={};this.value='';this._text='';this.hidden=false;this.open=false; }
  set textContent(value) { this._text=String(value);this.children=[]; }
  get textContent() { return this._text + this.children.map(c=>c.textContent).join(' '); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this._text='';this.children=children; }
  setAttribute(key,value) { this.attrs[key]=value; }
  addEventListener(name,fn) { (this.listeners[name]??=[]).push(fn); }
  emit(name) { for(const fn of this.listeners[name]??[]) fn({preventDefault(){}}); }
  querySelectorAll(selector) { const all=this.children.flatMap(c=>[c,...c.querySelectorAll('*')]);return selector==='*'?all:all.filter(c=>c.className?.split(' ').includes(selector.slice(1))); }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
  showModal() { this.open=true; }
  scrollIntoView() { this.scrolled=true; }
  focus() { this.focused=true; }
  close() { this.open=false;this.emit('close'); }
}
function harness(shared = {}) {
  const elements=new Map(), pending=[], root=new Element(), windowListeners={};
  const media={matches:shared.prefersDark===true, addEventListener(name,cb){this[name]=cb;}};
  const storage=shared.storage || new Map();
  const locks=shared.locks || {held:false};
  const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const context=vm.createContext({
    document:{getElementById:el,createElement:()=>new Element(),addEventListener(){},documentElement:root,hidden:false},
    sessionStorage:{getItem(){return '';},setItem(){},removeItem(){}},
    localStorage:{getItem(key){return storage.get(key)||null;},setItem(key,value){storage.set(key,value);},removeItem(key){storage.delete(key);}},
    navigator:{locks:{async request(name,options,callback){(locks.calls??=[]).push({name,options});if(locks.held)return callback(null);locks.held=true;try{return await callback({name});}finally{locks.held=false;}}}},
    window:{matchMedia:()=>media,addEventListener(name,cb){(windowListeners[name]??=[]).push(cb);}},
    location:{hash:'',pathname:'/',protocol:'http:',host:'127.0.0.1:8765'},history:{replaceState(){}},
    URLSearchParams,console,setInterval(){},setTimeout(...args){const timer=setTimeout(...args);timer.unref();return timer;},clearTimeout,AbortController,
    fixture:[{id:A,title:'Task A'},{id:B,title:'Task B'}],
    fetch(url,options) { return new Promise((resolve,reject)=>pending.push({url,options,reject,reply(result,status=200){resolve({ok:status===200,status,json:async()=>result});}})); }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../codex_resume/static/app.js'),'utf8'),context);
  const run=code=>vm.runInContext(code,context);
  run('threads=fixture; renderThreads();'); el('task-dialog').open=true;
  return {el,pending,run,storage,locks,root,setSystem(dark){media.matches=dark;media.change?.();},sendStorage(key){for(const fn of windowListeners.storage??[])fn({key});},choose(id){el('thread-id').value=id;el('thread-id').emit('input');},result(id,decision='wait'){return {threadId:id,decision,title:id===A?'Task A':'Task B',reason:'test',model:'test-model',taskState:decision==='stop'?'idle':'running',canMonitor:decision!=='stop',source:'live'};}};
}

test('click selects exactly one row and synchronizes the UUID and title',async()=>{
  const h=harness(); const rows=h.el('thread-options').children;
  rows[0].emit('click');
  assert.equal(h.el('thread-id').value,A);
  assert.equal(h.el('selected-title').textContent,'Task A');
  assert.equal(rows[0].attrs['aria-pressed'],'true');
  assert.equal(rows[1].attrs['aria-pressed'],'false');
  assert.equal(rows[0].querySelector('.selection-marker').hidden,false);
  rows[1].emit('click');
  assert.equal(h.el('thread-id').value,B);
  assert.equal(h.el('selected-title').textContent,'Task B');
  assert.equal(rows[0].attrs['aria-pressed'],'false');
  assert.equal(rows[1].attrs['aria-pressed'],'true');
});

test('late failure for A cannot overwrite successful check for B',async()=>{
  const h=harness();h.choose(A);const old=h.run('checkTask()');
  h.choose(B);const current=h.run('checkTask()');
  h.pending[1].reply(h.result(B));await current;
  h.pending[0].reply({error:'old owner missing'},409);await old;
  assert.equal(h.el('start-form').hidden,false);
  assert.equal(h.el('action-error').textContent,'');
  assert.match(h.el('check-result').textContent,/Task B/);
  assert.doesNotMatch(h.el('check-result').textContent,/old owner missing/);
});

test('A to B to A ignores the first A response even though UUID matches again',async()=>{
  const h=harness();h.choose(A);const first=h.run('checkTask()');
  h.choose(B);h.choose(A);const latest=h.run('checkTask()');
  h.pending[1].reply(h.result(A,'stop'));await latest;
  h.pending[0].reply(h.result(A,'wait'));await first;
  assert.equal(h.el('start-form').hidden,true);
  assert.equal(h.run('checked.decision'),'stop');
});

test('an older finally cannot enable the button while the next check is pending',async()=>{
  const h=harness();h.choose(A);const first=h.run('checkTask()');
  h.choose(B);const next=h.run('checkTask()');
  h.pending[0].reply(h.result(A));await first;
  assert.equal(h.el('check-button').disabled,true);
  h.pending[1].reply(h.result(B));await next;
  assert.equal(h.el('check-button').disabled,false);
});

test('closing the picker invalidates the pending response',async()=>{
  const h=harness();h.choose(A);const request=h.run('checkTask()');
  h.el('task-dialog').close();
  h.pending[0].reply(h.result(A));await request;
  assert.equal(h.el('start-form').hidden,true);
  assert.equal(h.el('check-result').hidden,true);
  assert.equal(h.run('checked'),null);
});

test('failure identifies selected task and gives recovery guidance without enabling start',async()=>{
  const h=harness();h.choose(A);const request=h.run('checkTask()');
  h.pending[0].reply({error:'App owner unavailable'},409);await request;
  assert.match(h.el('check-result').textContent,/Task A/);
  assert.match(h.el('check-result').textContent,/历史/);
  assert.match(h.el('check-result').textContent,/没有开启监控或发送消息/);
  assert.equal(h.el('start-form').hidden,true);
});

test('unknown decision and mismatched thread response cannot enable start',async()=>{
  for(const result of [{threadId:A,decision:'unknown'},{threadId:B,decision:'wait'}]){
    const h=harness();h.choose(A);const request=h.run('checkTask()');
    h.pending[0].reply(result);await request;
    assert.equal(h.el('start-form').hidden,true);
  }
});

test('manual UUID edits update selection and invalidate prior successful check',async()=>{
  const h=harness();h.choose(A);const request=h.run('checkTask()');
  h.pending[0].reply(h.result(A));await request;
  h.choose(B.toUpperCase());
  assert.equal(h.el('selected-title').textContent,'Task B');
  assert.equal(h.run('selectedId()'),B);
  assert.equal(h.el('start-form').hidden,true);
  assert.equal(h.run('checked'),null);
});

test('only running or quota-limited selected tasks can be enrolled',async()=>{
  for(const taskState of ['idle','empty','needs_attention','interrupted','other_failure','unknown']){
    const h=harness();h.choose(A);const request=h.run('checkTask()');
    h.pending[0].reply({...h.result(A),taskState,canMonitor:false});await request;
    assert.equal(h.el('start-form').hidden,true,taskState);
  }
  for(const taskState of ['running','quota_limited']){
    const h=harness();h.choose(A);const request=h.run('checkTask()');
    h.pending[0].reply({...h.result(A),taskState,source:'history',connection:'waiting'});await request;
    assert.equal(h.el('start-form').hidden,false);
    assert.match(h.el('check-result').textContent,/重新核验实时状态/);
  }
});

test('decision alone without explicit eligibility cannot enable start',async()=>{
  const h=harness();h.choose(A);const request=h.run('checkTask()');
  h.pending[0].reply({threadId:A,decision:'wait',taskState:'running'});await request;
  assert.equal(h.el('start-form').hidden,true);
});

test('available usage does not imply desktop continuation and read-only access remains enabled',()=>{
  const h=harness();h.run('connectedUI(true)');
  h.run(`renderQuota({app:{version:'26.test',cliVersion:'cli-test'},ipc:'unavailable',ipcReason:'桌面接口未开放',quotaRead:'ok',ready:true,quotaReason:'额度可用',reason:'旧文案',checkedAt:1000,primary:{usedPercent:20,resetsAt:2000}})`);
  assert.equal(h.el('primary-percent').textContent,'80%');
  assert.equal(h.el('quota-reason').textContent,'额度可用');
  assert.match(h.el('desktop-state').textContent,/自动续跑暂不可用/);
  assert.match(h.el('desktop-reason').textContent,/桌面接口未开放/);
  assert.match(h.el('desktop-reason').textContent,/仍可查看任务列表和停止已有监控/);
  assert.equal(h.el('desktop-status').className,'notice warning');
  assert.equal(h.el('choose-task').disabled,false);
  assert.equal(h.el('confirm-stop').disabled,false);
  assert.equal(h.el('version').textContent,'App 26.test · CLI cli-test');
  h.run('forget()');
  assert.match(h.el('desktop-state').textContent,/待检查/);
  assert.doesNotMatch(h.el('desktop-reason').textContent,/桌面接口未开放/);
});

test('desktop handshake is shown as requiring an individual check rather than permission to send',()=>{
  const h=harness();
  h.run(`renderQuota({app:{version:'26.test',build:'42'},ipc:'connected',reason:'ok',checkedAt:1000})`);
  assert.match(h.el('desktop-state').textContent,/仍需逐任务检查/);
  assert.equal(h.el('desktop-status').className,'notice');
  assert.equal(h.el('version').textContent,'App 26.test · build 42');
  h.run(`renderQuota({app:{version:'26.new'},ipc:'app_tools',ipcReason:'新版桥可连接',checkedAt:1000})`);
  assert.match(h.el('desktop-state').textContent,/新版 App 通道已连接/);
  assert.equal(h.el('desktop-status').className,'notice');
  assert.match(h.el('desktop-reason').textContent,/新版桥可连接/);
  assert.doesNotMatch(h.el('desktop-reason').textContent,/codex queue/);
  h.run(`renderQuota({app:{version:'26.old'},reason:'older response',checkedAt:1000})`);
  assert.equal(h.el('version').textContent,'App 26.old');
  assert.match(h.el('desktop-state').textContent,/待检查/);
});

test('unavailable desktop transport still allows enrollment with a warning',async()=>{
  const h=harness();h.choose(A);const check=h.run('checkTask()');
  h.pending[0].reply({...h.result(A),source:'history',connection:'unavailable'});await check;
  assert.equal(h.el('start-form').hidden,false);
  assert.match(h.el('check-result').textContent,/桌面通道不可用/);
  assert.match(h.el('check-result').textContent,/可以加入托管/);
});

test('archived conversations remain searchable when requested',()=>{
  const h=harness();h.run('threads[1].archived=true;renderThreads();');
  assert.equal(h.el('thread-options').children.length,1);
  h.el('show-archived').checked=true;h.el('show-archived').emit('change');
  assert.equal(h.el('thread-options').children.length,2);
  h.el('search').value='Task B';h.el('search').emit('input');
  assert.equal(h.el('thread-options').children.length,1);
  assert.match(h.el('thread-options').textContent,/Task B/);
});

test('recent picker limits sorted rows but search and expand reach the full list',()=>{
  const h=harness();
  h.run(`threads=Array.from({length:13},(_,i)=>({id:'fixture-'+i,title:'Conversation '+i,updatedAt:i}));threads[12].archived=true;renderThreads();`);
  assert.equal(h.el('thread-options').children.length,10);
  assert.match(h.el('thread-options').children[0].textContent,/Conversation 11/);
  assert.equal(h.el('show-more-threads').hidden,false);
  assert.equal(h.el('show-more-threads').attrs['aria-expanded'],'false');
  h.el('show-more-threads').emit('click');
  assert.equal(h.el('thread-options').children.length,12);
  assert.equal(h.el('show-more-threads').attrs['aria-expanded'],'true');
  h.el('show-more-threads').emit('click');
  h.el('search').value='Conversation 0';h.el('search').emit('input');
  assert.equal(h.el('thread-options').children.length,1);
  assert.equal(h.el('thread-options').children[0].dataset.threadId,'fixture-0');
  assert.equal(h.el('show-more-threads').hidden,true);
  h.el('search').value='Conversation 12';h.el('search').emit('input');
  assert.doesNotMatch(h.el('thread-options').textContent,/Conversation 12/);
  h.el('show-archived').checked=true;h.el('show-archived').emit('change');
  assert.match(h.el('thread-options').textContent,/Conversation 12/);
});

test('reopening the picker restores the recent limit after expanding all',async()=>{
  const h=harness();
  const rows=Array.from({length:12},(_,i)=>({id:'fixture-'+i,title:'Conversation '+i,updatedAt:i}));
  const first=h.run('openChooser()');h.pending[0].reply(rows);await first;
  h.el('show-more-threads').emit('click');
  assert.equal(h.el('thread-options').children.length,12);
  h.el('task-dialog').close();
  const next=h.run('openChooser()');await next;
  assert.equal(h.pending.length,1);
  assert.equal(h.el('thread-options').children.length,10);
  assert.equal(h.el('show-more-threads').attrs['aria-expanded'],'false');
});

test('login and an opened picker share the same cold conversation request',async()=>{
  const h=harness();h.el('login-button').className='utton';h.el('login-form').append(h.el('login-button'));
  const login=h.run("token='fixture-token';login()");
  h.pending[0].reply([]);await new Promise(setImmediate);
  const picker=h.run('openChooser()');
  const requests=h.pending.filter(p=>p.url==='/api/threads');
  assert.equal(requests.length,1);
  requests[0].reply([{id:A,title:'Loaded once'}]);
  await picker;await new Promise(setImmediate);
  for(const p of h.pending.filter(p=>p.url!=='/api/threads'))p.reply(p.url==='/api/quota'?{app:{},ipc:'unavailable',checkedAt:1}:[]);
  await login;
  assert.match(h.el('thread-options').textContent,/Loaded once/);
  assert.equal(h.pending.filter(p=>p.url==='/api/threads').length,1);
});

test('fresh conversations including an empty list reopen without a network wait',async()=>{
  for(const rows of [[{id:A,title:'Cached task'}],[]]){
    const h=harness();const first=h.run('openChooser()');
    h.pending[0].reply(rows);await first;h.el('task-dialog').close();
    const next=h.run('openChooser()');
    assert.match(h.el('thread-options').textContent,rows.length?/Cached task/:/暂无本地对话/);
    assert.equal(h.pending.length,1);
    await next;
  }
});

test('an expired conversation list stays visible while a new list loads',async()=>{
  const h=harness();const first=h.run('openChooser()');
  h.pending[0].reply([{id:A,title:'Previous title'}]);await first;h.el('task-dialog').close();
  h.run('threadsLoadedAt=Date.now()-15001');
  const next=h.run('openChooser()');
  assert.match(h.el('thread-options').textContent,/Previous title/);
  assert.match(h.el('thread-count').textContent,/上次列表.*后台更新/);
  h.pending[1].reply([{id:B,title:'Updated title'}]);await next;
  assert.match(h.el('thread-options').textContent,/Updated title/);
  assert.doesNotMatch(h.el('thread-options').textContent,/Previous title/);
  assert.doesNotMatch(h.el('thread-count').textContent,/上次列表/);
});

test('failed list refresh preserves old rows without making them fresh',async()=>{
  const h=harness();const first=h.run('openChooser()');
  h.pending[0].reply([{id:A,title:'Still visible'}]);await first;h.el('task-dialog').close();
  h.run('threadsLoadedAt=Date.now()-15001');const previous=h.run('threadsLoadedAt');
  const next=h.run('openChooser()');h.pending[1].reject(new Error('offline'));await next;
  assert.match(h.el('thread-options').textContent,/Still visible/);
  assert.match(h.el('thread-error').textContent,/offline.*上次列表/);
  assert.doesNotMatch(h.el('thread-count').textContent,/正在后台更新/);
  assert.equal(h.run('threadsLoadedAt'),previous);
  const retry=h.run('openChooser()');assert.equal(h.pending.length,3);
  h.pending[2].reply([]);await retry;
});

test('late old-session list success or failure cannot clear a new in-flight request',async()=>{
  for(const failed of [false,true]){
    const h=harness();const old=h.run('loadThreads()').catch(error=>error);
    h.run("forget();token='new-session'");
    const current=h.run('loadThreads()');
    h.pending[0].reply(failed?{error:'old failure'}:[{id:A,title:'Old session'}],failed?401:200);
    await old;
    assert.equal(h.run('threadsLoadedAt'),0);
    assert.equal(h.run('threads.length'),0);
    assert.equal(h.run('loadThreads()'),current);
    assert.equal(h.pending.length,2);
    h.pending[1].reply([{id:B,title:'New session'}]);await current;
    assert.equal(h.run('threads[0].title'),'New session');
  }
});

test('closing a pending picker leaves its late result cached without changing the closed view',async()=>{
  const h=harness();const first=h.run('openChooser()');
  h.el('task-dialog').close();h.el('thread-options').textContent='Closed view';
  h.pending[0].reply([{id:A,title:'Late cached task'}]);await first;
  assert.equal(h.el('task-dialog').open,false);
  assert.equal(h.el('thread-options').textContent,'Closed view');
  await h.run('openChooser()');
  assert.match(h.el('thread-options').textContent,/Late cached task/);
  assert.equal(h.pending.length,1);
});

test('starting a new login invalidates both the display cache and an old in-flight read',async()=>{
  const h=harness();h.el('login-button').className='utton';h.el('login-form').append(h.el('login-button'));
  const loaded=h.run('loadThreads()');h.pending[0].reply([{id:A,title:'Previous login'}]);await loaded;
  h.run('threadsLoadedAt=Date.now()-15001');
  const old=h.run('loadThreads()').catch(error=>error);
  const login=h.run("token='new-login';login()");
  assert.equal(h.run('threadsLoadedAt'),0);assert.equal(h.run('threads.length'),0);
  assert.equal(h.run('threadsRequest'),null);
  h.pending[2].reply([]);await new Promise(setImmediate);
  h.pending[1].reply([{id:A,title:'Stale login'}]);await old;
  const current=h.pending.filter((p,i)=>i>2 && p.url==='/api/threads');
  assert.equal(current.length,1);current[0].reply([{id:B,title:'Current login'}]);
  await new Promise(setImmediate);
  for(const p of h.pending.filter((p,i)=>i>2 && p.url!=='/api/threads'))p.reply(p.url==='/api/quota'?{app:{},ipc:'unavailable',checkedAt:1}:[]);
  await login;assert.equal(h.run('threads[0].title'),'Current login');
});

test('ordinary task selection and watch cards do not display internal UUIDs',()=>{
  const h=harness();
  assert.doesNotMatch(h.el('thread-options').textContent,new RegExp(A));
  h.el('thread-options').children[0].emit('click');
  assert.equal(h.el('thread-id').value,A); // Still bound internally to the exact task.
  assert.equal(h.el('selected-title').textContent,'Task A');
  h.run(`renderWatches([{thread_id:'${A}',enabled:0,status:'stopped',reason:'done',attempts:0,max_resumes:3,updated:1000}])`);
  assert.doesNotMatch(h.el('watch-list').textContent,new RegExp(A));
  assert.match(h.el('watch-list').textContent,/Task A/);
});

test('opening the picker collapses manual entry and keeps check hidden until selection',async()=>{
  const h=harness();h.el('manual-selection').open=true;
  const request=h.run('openChooser()');
  assert.equal(h.el('manual-selection').open,false);
  assert.equal(h.el('check-button').hidden,true);
  h.pending[0].reply([{id:A,title:'Task A'}]);await request;
  h.el('thread-options').children[0].emit('click');
  assert.equal(h.el('check-button').hidden,false);
});

test('check result can return directly to search instead of scrolling the entire list',async()=>{
  const h=harness();h.choose(A);const request=h.run('checkTask()');
  h.pending[0].reply(h.result(A));await request;
  h.el('check-result').querySelector('.back-to-list').emit('click');
  assert.equal(h.el('picker-browser').hidden,false);
  assert.equal(h.el('task-details').hidden,true);
  assert.equal(h.el('search').focused,true);
});

test('returning to the fixed list invalidates an in-flight check without losing scroll position',async()=>{
  const h=harness();h.el('thread-options').scrollTop=400;h.choose(A);const request=h.run('checkTask()');
  assert.equal(h.el('picker-browser').hidden,true);
  assert.equal(h.el('task-details').hidden,false);
  h.el('check-result').querySelector('.back-to-list').emit('click');
  h.pending[0].reply(h.result(A));await request;
  assert.equal(h.el('picker-browser').hidden,false);
  assert.equal(h.el('task-details').hidden,true);
  assert.equal(h.el('thread-options').scrollTop,400);
  assert.equal(h.run('checked'),null);
});


function prepareStart(h) {
  h.choose(A);h.run(`checked={threadId:'${A}',canMonitor:true,taskState:'running',decision:'wait'}`);
  h.el('max-resumes').value='1';h.el('confirm-start').checked=true;
}
test('recovered quota waiting period is visible without issuing a request',()=>{
  const h=harness();
  h.run(`connected=true;renderWatches([{thread_id:'${A}',enabled:1,status:'waiting_resume'}])`);
  assert.match(h.el('watch-list').textContent,/额度已恢复.*稍后续跑/);
  assert.equal(h.pending.length,0);
});
test('a new enrollment resets the default budget to one and shows its own counter',async()=>{
  const h=harness();h.el('max-resumes').value='7';
  const request=h.run('openChooser()');
  assert.equal(h.el('max-resumes').value,'1');
  h.pending[0].reply([]);await request;
  h.run(`renderWatches([{thread_id:'${A}',enabled:1,status:'watching',attempts:0,max_resumes:1}])`);
  assert.match(h.el('watch-list').textContent,/本次尝试 0 \/ 1/);
  assert.doesNotMatch(h.el('watch-list').textContent,/累计尝试/);
});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test('acknowledged start closes before quota and follows only the same watcher using GET',async()=>{
  const h=harness();prepareStart(h);
  h.run('connected=true;globalThis.timers=[];setTimeout=(fn,ms)=>{if(ms<70000)timers.push({fn,ms});}');
  const request=h.run('startTask({preventDefault(){}})');await tick();
  assert.equal(h.el('task-dialog').open,true);
  assert.equal(h.el('start-button').disabled,true);
  h.pending[0].reply({threadId:A,status:'starting',pid:123});
  await request;
  assert.equal(h.el('task-dialog').open,false);
  assert.equal(h.run('starting'),false);
  assert.equal(h.run('pendingMutation()'),null);
  assert.match(h.el('notice').textContent,/后台核验/);
  const row={thread_id:A,enabled:1,status:'starting',pid:123};
  h.pending[1].reply([row]);await tick();
  assert.match(h.el('watch-list').textContent,/后台核验/);
  assert.equal(h.run('timers[0].ms'),1000);
  h.run('timers.shift().fn()');await tick();
  h.pending[2].reply([{...row,pid:456}]);await tick();
  assert.equal(h.run('timers.length'),0);
  assert.deepEqual(h.pending.map(p=>[p.options.method,p.url]),[
    ['POST','/api/start'],['GET','/api/watches'],['GET','/api/watches']]);
});

test('an in-flight quota refresh cannot delay or overwrite the new watcher list',async()=>{
  const h=harness();prepareStart(h);h.run('connected=true');
  const old=h.run('refresh(true)');
  const request=h.run('startTask({preventDefault(){}})');await tick();
  h.pending[2].reply({threadId:A,status:'starting',pid:123});await request;
  assert.equal(h.pending[3].url,'/api/watches');
  h.pending[3].reply([{thread_id:A,enabled:1,status:'watching',pid:123}]);await tick();
  const fresh=h.el('watch-list').textContent;
  assert.match(fresh,/正在执行/);
  h.pending[0].reply([]);h.pending[1].reply({app:{},ready:false});await old;
  assert.equal(h.el('watch-list').textContent,fresh);
});

test('POST success requires matching task and recognized start status',{timeout:2000},async()=>{
  for(const result of [{threadId:B,status:'watching'},{threadId:A,status:'invented'},{threadId:A,status:'starting'},{}]) {
    const h=harness();prepareStart(h);const request=h.run('startTask({preventDefault(){}})');
    await tick();h.pending[0].reply(result);await request;
    assert.doesNotMatch(h.el('notice').textContent,/任务已提交监控/);
    assert.ok(h.run('pendingMutation()'));
  }
  const h=harness();h.run(`openStop({thread_id:'${A}'})`);const request=h.run('stopTask()');
  await tick();h.pending[0].reply({});await request;
  assert.doesNotMatch(h.el('notice').textContent,/已停止后续/);
  assert.ok(h.run('pendingMutation()'));
});
test('stale login error cannot disconnect a newly authenticated session',{timeout:2000},async()=>{
  const h=harness();h.el('login-button').className='utton';h.el('login-form').append(h.el('login-button'));
  const old=h.run("token='old';login()");h.run('forget()');const newer=h.run("token='new';login()");
  h.pending[1].reply([]);await tick();assert.equal(h.run('connected'),true);
  h.pending[0].reply([]);await old;assert.equal(h.run('connected'),true);
  for(const p of h.pending.slice(2))p.reply(p.url.includes('quota')?{app:{},ready:false}:[]);
  await tick();for(const p of h.pending.slice(2))p.reply([]);await newer;
});
test('uncertain POST persists through reselect and new tab; simultaneous tabs cannot write',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);const first=h.run('startTask({preventDefault(){}})');await tick();
  const other=harness({storage:h.storage,locks:h.locks});prepareStart(other);
  await other.run('startTask({preventDefault(){}})');assert.equal(other.pending.length,0);
  h.pending[0].reject(new Error('lost connection'));await first;
  prepareStart(h);await h.run('startTask({preventDefault(){}})');assert.equal(h.pending.length,1);
  const reload=harness({storage:h.storage,locks:h.locks});prepareStart(reload);
  await reload.run('startTask({preventDefault(){}})');assert.equal(reload.pending.length,0);
});
test('confirmed rejection releases intent but storage failure prevents any POST',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);const first=h.run('startTask({preventDefault(){}})');await tick();
  h.pending[0].reply({error:'bad input'},400);await first;assert.equal(h.run('pendingMutation()'),null);
  prepareStart(h);h.run("localStorage.setItem=()=>{throw new Error('storage unavailable')}");
  await h.run('startTask({preventDefault(){}})');assert.equal(h.pending.length,1);
});
test('unlock requires fresh read and consent; cannot unlock another tab while request is active',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);const first=h.run('startTask({preventDefault(){}})');await tick();
  const other=harness({storage:h.storage,locks:h.locks});other.run('connected=true');other.el('confirm-mutation-review').checked=true;
  await other.run('acknowledgeMutation()');assert.ok(other.run('pendingMutation()'));
  other.run('lastWatchRead=Date.now()+1');await other.run('acknowledgeMutation()');assert.ok(other.run('pendingMutation()'));
  h.pending[0].reject(new Error('lost connection'));await first;
  other.el('confirm-mutation-review').checked=false;await other.run('acknowledgeMutation()');assert.ok(other.run('pendingMutation()'));
  other.el('confirm-mutation-review').checked=true;await other.run('acknowledgeMutation()');assert.equal(other.run('pendingMutation()'),null);
  assert.equal(other.pending.length,0);
});

test('same-origin mutation lock is identical across clients and always non-queueing',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);const first=h.run('startTask({preventDefault(){}})');await tick();
  const other=harness({storage:h.storage,locks:h.locks});prepareStart(other);await other.run('startTask({preventDefault(){}})');
  assert.equal(h.locks.calls.length,2);
  assert.equal(h.locks.calls[0].name,'relay-web-mutation-v1');
  for(const call of h.locks.calls){assert.equal(call.name,h.locks.calls[0].name);assert.equal(call.options.ifAvailable,true);}
  h.pending[0].reply({threadId:A,status:'watching'});await first;assert.equal(h.run('pendingMutation()'),null);
  other.run(`openStop({thread_id:'${A}'})`);const stop=other.run('stopTask()');await tick();
  other.pending[0].reply({stopped:A});await stop;assert.equal(other.run('pendingMutation()'),null);
  assert.match(other.el('notice').textContent,/已停止后续/);
});
test('unsupported Web Locks and unavailable storage visibly fail closed before any write',async()=>{
  for(const setup of ["navigator.locks=undefined","localStorage.setItem=()=>{throw new Error('unavailable')}"]){
    const h=harness();h.run(setup+';renderMutation()');
    assert.equal(h.el('mutation-warning').hidden,false);assert.match(h.el('mutation-description').textContent,/只读，不能开启或停止/);
    assert.equal(h.el('start-button').disabled,true);assert.equal(h.el('confirm-stop').disabled,true);
    prepareStart(h);await h.run('startTask({preventDefault(){}})');assert.equal(h.pending.length,0);
  }
});
test('CLI failure HTTP 409 remains uncertain and disconnect does not clear durable intent',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);const first=h.run('startTask({preventDefault(){}})');await tick();
  h.pending[0].reply({error:'watcher may have launched'},409);await first;
  assert.ok(h.run('pendingMutation()'));h.run('forget()');assert.ok(h.run('pendingMutation()'));
});
test('stale refresh failure cannot replace fresh records after reconnect',{timeout:2000},async()=>{
  const h=harness();h.run('connected=true');const old=h.run('refresh(true)');h.run('forget();connected=true');
  h.run(`renderWatches([{thread_id:'${A}',enabled:1,status:'watching'}])`);
  const fresh=h.el('watch-list').textContent;
  h.pending[0].reply({error:'old failure'},409);h.pending[1].reply({error:'old quota failure'},409);await old;
  assert.equal(h.el('watch-list').textContent,fresh);assert.equal(h.el('watch-error').textContent,'');
  assert.doesNotMatch(h.el('quota-reason').textContent,/old quota failure/);
});

test('old desktop status cannot replace a fresh disconnected-session check',{timeout:2000},async()=>{
  const h=harness();h.run('connected=true');const old=h.run('refresh(true)');
  h.run(`forget();connected=true;renderQuota({app:{version:'new'},ipc:'unavailable',ipcReason:'new unavailable',checkedAt:1000})`);
  h.pending[0].reply([]);
  h.pending[1].reply({app:{version:'old'},ipc:'connected',ipcReason:'old connected',checkedAt:900});await old;
  assert.match(h.el('desktop-state').textContent,/暂不可用/);
  assert.match(h.el('desktop-reason').textContent,/new unavailable/);
  assert.doesNotMatch(h.el('desktop-reason').textContent,/old connected/);
});

test('delayed Web Lock cannot dispatch an old task under a replacement connection',{timeout:2000},async()=>{
  const h=harness();prepareStart(h);
  h.run("token='old';navigator.locks.request=(name,opts,fn)=>new Promise((resolve,reject)=>{globalThis.releaseLock=()=>Promise.resolve(fn({name})).then(resolve,reject)})");
  const request=h.run('startTask({preventDefault(){}})');
  h.run("forget();token='new';releaseLock()");await request;
  assert.equal(h.pending.length,0);assert.equal(h.run('pendingMutation()'),null);
});
test('delayed unlock rechecks connection and withdrawn consent before removing intent',{timeout:2000},async()=>{
  for(const change of ['forget()',"$('confirm-mutation-review').checked=false"]){
    const h=harness();h.run(`localStorage.setItem(MUTATION_KEY,JSON.stringify({action:'start',threadId:'${A}',createdAt:1}));connected=true;lastWatchRead=2`);
    h.el('confirm-mutation-review').checked=true;
    h.run("navigator.locks.request=(name,opts,fn)=>new Promise((resolve,reject)=>{globalThis.releaseLock=()=>Promise.resolve(fn({name})).then(resolve,reject)})");
    const request=h.run('acknowledgeMutation()');h.run(change+';releaseLock()');await request;
    assert.ok(h.run('pendingMutation()'));assert.equal(h.pending.length,0);
  }
});

test('dashboard markup keeps control IDs unique and resolves local SVG and navigation targets',()=>{
  // The mock DOM creates missing controls on demand. Check the actual page too.
  const read=name=>fs.readFileSync(path.join(__dirname,'../codex_resume/static',name),'utf8');
  const html=read('index.html'), ids=[...html.matchAll(/\sid="([^"]+)"/g)].map(m=>m[1]);
  const targets=new Set(ids);
  assert.equal(targets.size,ids.length);
  for(const [,id] of read('app.js').matchAll(/\$\('([\w-]+)'\)/g)) assert.ok(targets.has(id),id);
  for(const [,id] of (html+read('style.css')).matchAll(/(?:href="|url\(["']?)#([\w-]+)/g))
    assert.ok(targets.has(id),id);
  for(const window of ['primary','secondary']) for(const field of ['percent','bar','reset','clock'])
    assert.ok(targets.has(window+'-'+field),window+'-'+field);
});

test('theme follows the system, while a manual choice survives reload and ignores system changes',()=>{
  const h=harness({prefersDark:true}), choice=h.el('theme-select');
  assert.equal(choice.value,'system'); assert.equal(h.root.dataset.theme,'dark');
  h.setSystem(false); assert.equal(h.root.dataset.theme,'light');
  choice.value='dark'; choice.emit('change');
  assert.equal(h.el('browser-theme').attrs.content,'#182528');
  h.setSystem(false); assert.equal(h.root.dataset.theme,'dark');
  const reloaded=harness({storage:h.storage});
  assert.equal(reloaded.el('theme-select').value,'dark'); assert.equal(reloaded.root.dataset.theme,'dark');
  reloaded.el('theme-select').value='system'; reloaded.el('theme-select').emit('change');
  assert.equal(reloaded.root.dataset.theme,'light');
  assert.equal(h.pending.length+reloaded.pending.length,0);
});

test('theme reacts to another tab and falls back safely for invalid stored choices',()=>{
  const key='relay-display-theme-v1', storage=new Map([[key,'invalid']]);
  const h=harness({storage,prefersDark:true});
  assert.equal(h.el('theme-select').value,'system');
  storage.set(key,'light'); h.sendStorage(key); assert.equal(h.root.dataset.theme,'light');
  storage.clear(); h.sendStorage(null); assert.equal(h.root.dataset.theme,'dark');
});
