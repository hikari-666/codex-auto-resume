'use strict';
const $ = (id) => document.getElementById(id);
const THEME_KEY = 'relay-display-theme-v1';
function configureTheme() {
  const selector = $('theme-select');
  if (!selector) return;
  const system = window.matchMedia?.('(prefers-color-scheme: dark)');
  const valid = value => ['light', 'dark'].includes(value) ? value : 'system';
  const load = () => { try { return valid(localStorage.getItem(THEME_KEY)); } catch { return 'system'; } };
  let preference = load();
  function render() {
    const dark = preference === 'dark' || (preference === 'system' && system?.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    $('browser-theme').setAttribute('content', dark ? '#182528' : '#12695c');
    selector.value = preference;
  }
  selector.addEventListener('change', () => {
    preference = valid(selector.value);
    render();
    try { localStorage.setItem(THEME_KEY, preference); } catch {}
  });
  system?.addEventListener?.('change', render);
  window.addEventListener('storage', event => {
    if (event.key === THEME_KEY || event.key === null) { preference = load(); render(); }
  });
  render();
}
configureTheme();
let token = sessionStorage.getItem('relay-token') || '';
const fragment = new URLSearchParams(location.hash.slice(1));
if (fragment.has('token')) {
  token = fragment.get('token');
  sessionStorage.setItem('relay-token', token);
  history.replaceState(null, '', location.pathname);
}
let connected = false;
let authGeneration = 0;
let threads = [];
let threadsLoadedAt = 0;
let threadsRequest = null;
let checked = null;
let selectedStop = null;
let reading = false;
let quota = null;
let lastQuotaFetch = 0;
let starting = false;
let checkGeneration = 0;
let pickerGeneration = 0;
let showAllThreads = false;
let lastWatchRead = 0;
let watchGeneration = 0;
let refreshGeneration = 0;
const MUTATION_KEY = 'relay-unconfirmed-web-action-v1';
const MUTATION_LOCK = 'relay-web-mutation-v1';
const START_FOLLOW_MS = [1000, 2000, 4000];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const assessments = new Map();
const taskStates = {running:'任务执行中', quota_limited:'因额度暂停', needs_attention:'需要你处理',
  idle:'本轮已结束', empty:'空对话', interrupted:'已手动停止', other_failure:'其他错误',
  unsupported:'暂不支持', unknown:'状态未知', connecting:'等待连接', archived:'已归档'};
const states = {
  waiting_resume: ['额度已恢复 · 稍后续跑', 'warning'],
  starting: ['启动中', 'muted'], watching: ['托管中 · 正在执行', ''], waiting_quota: ['托管中 · 等待额度', 'warning'],
  waiting_connection: ['托管中 · 等待连接', 'warning'], needs_attention: ['需要你处理', 'warning'],
  resumed: ['已发送续跑', ''], stopped: ['已停止', 'muted'], paused: ['手动停止', 'muted'],
  uncertain: ['结果未确认', 'danger'], blocked: ['需要检查', 'warning'],
  budget: ['达到次数上限', 'muted'], changed: ['任务已变化', 'warning'], retrying: ['连接重试中', 'warning']
};
function node(tag, cls, text) { const el = document.createElement(tag); if (cls) el.className = cls; if (text !== undefined) el.textContent = text; return el; }
function notice(text, warning = false) { $('notice').textContent = text; $('notice').className = warning ? 'notice warning' : 'notice'; $('notice').hidden = !text; }
function busy(button, value, label) { button.disabled = value; button.setAttribute('aria-busy', String(value)); button.textContent = label; }
function timeLabel(value) { return new Date(value * 1000).toLocaleString('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false}); }
function pendingMutation() {
  try {
    const raw=localStorage.getItem(MUTATION_KEY);
    if(raw===null) return null;
    const value=JSON.parse(raw);
    if(!value || !['start','stop'].includes(value.action) || !UUID.test(value.threadId) || !Number.isFinite(value.createdAt)) throw new Error('invalid intent');
    return value;
  } catch { return {invalid:true}; } // Corrupt/unavailable storage is never permission to resend.
}
function mutationUnavailable() {
  if(!navigator.locks?.request) return '当前浏览器不支持安全的跨标签互斥：只读，不能开启或停止监控。';
  try {
    const key=MUTATION_KEY+'-storage-probe';localStorage.setItem(key,'1');localStorage.removeItem(key);
  } catch { return '浏览器存储不可用：只读，不能开启或停止监控。'; }
  return '';
}
function renderMutation() {
  const pending=pendingMutation(), unavailable=mutationUnavailable();
  $('mutation-warning').hidden=!pending && !unavailable;
  $('mutation-description').textContent=unavailable || (pending ? '上次开启或停止操作的结果尚未确认。刷新、重连和其他标签页都不会自动重试。请在本机核对监控记录和正在处理的请求。' : '');
  $('acknowledge-mutation').disabled=!pending || !!unavailable || !connected || !$('confirm-mutation-review').checked || lastWatchRead <= (pending.createdAt || 0);
  $('start-button').disabled=starting || !!pending || !!unavailable;
  $('confirm-stop').disabled=!!pending || !!unavailable;
}
async function acknowledgeMutation() {
  const pending=pendingMutation();
  if(!pending || mutationUnavailable() || !connected || !$('confirm-mutation-review').checked || lastWatchRead <= (pending.createdAt || 0)) { renderMutation(); return; }
  const generation=authGeneration;
  try {
    await navigator.locks.request(MUTATION_LOCK,{ifAvailable:true},async lock=>{
      if(generation!==authGeneration || !connected || !$('confirm-mutation-review').checked || lastWatchRead <= (pending.createdAt || 0))return;
      if(!lock) throw new Error('仍有标签页正在发送请求，不能解除保护。');
      const current=pendingMutation();
      if(JSON.stringify(current)!==JSON.stringify(pending)) throw new Error('待核对的操作已变化，请重新刷新。');
      localStorage.removeItem(MUTATION_KEY);
      $('confirm-mutation-review').checked=false;
      notice('已按你的人工核对解除保护；没有发送或重试任何操作。');
    });
  } catch(e) { notice(e.message,true); }
  renderMutation();
}
async function mutate(action,data) {
  const generation=authGeneration;
  const unavailable=mutationUnavailable();
  if(unavailable) throw new Error(unavailable);
  return navigator.locks.request(MUTATION_LOCK,{ifAvailable:true},async lock=>{
    if(generation!==authGeneration) throw new Error('连接已变化，没有发送此操作。');
    if(!lock || pendingMutation()) throw new Error('上一次操作尚未确认，请先核对监控记录。');
    // Persist before dispatch, while holding the same origin-wide Web Lock.
    localStorage.setItem(MUTATION_KEY,JSON.stringify({action,threadId:data.threadId,createdAt:Date.now()}));
    $('confirm-mutation-review').checked=false;renderMutation();
    try {
      const result=await api(action,data);
      if(!result || (action==='start' ? result.threadId!==data.threadId || !Object.hasOwn(states,result.status) : result.stopped!==data.threadId)) throw new Error('操作响应与任务或状态不匹配，结果尚未确认。');
      if(action==='start' && result.status==='starting' && (!Number.isSafeInteger(result.pid) || result.pid<=0)) throw new Error('未确认本次监控进程，请刷新记录。');
      localStorage.removeItem(MUTATION_KEY);
      return result;
    } catch(e) {
      if([400,401,403,404,413,415].includes(e.status)) localStorage.removeItem(MUTATION_KEY);
      throw e;
    } finally { renderMutation(); }
  });
}
function connectedUI(value) {
  connected = value;
  $('connection-state').textContent = value ? '控制台已连接' : '尚未连接';
  $('connection-state').className = `connection-state${value ? ' connected' : ''}`;
  $('login-panel').hidden = value;
  $('refresh').disabled = !value;
  $('choose-task').disabled = !value;
  $('disconnect').hidden = !value;
  renderMutation();
}
function forget() {
  authGeneration += 1;
  refreshGeneration += 1; reading=false; lastWatchRead=0;
  token = ''; sessionStorage.removeItem('relay-token'); connectedUI(false);
  const loginButton=$('login-form').querySelector('button');if(loginButton)busy(loginButton,false,'连接');
  quota = null; threads = []; threadsLoadedAt = 0; threadsRequest = null; checked = null; lastQuotaFetch = 0; assessments.clear();
  if ($('task-dialog').open) $('task-dialog').close();
  if ($('stop-dialog').open) $('stop-dialog').close();
  $('watch-list').replaceChildren(node('p', 'empty-state', '已断开页面。后台监控不会因此停止；请重新连接后查看或停止。'));
  $('watch-updated').textContent = '监控状态未知';
  $('nav-count').textContent = '—'; $('task-count').textContent = '—';
  for (const key of ['primary','secondary']) { $(key+'-percent').textContent = '—'; $(key+'-bar').value = 0; $(key+'-reset').textContent = '重置时间待读取'; $(key+'-clock').textContent = '—'; }
  $('quota-updated').textContent = '尚未连接'; $('quota-reason').textContent = '连接后读取真实额度';
  renderDesktopStatus(null);
}
async function api(path, data) {
  const generation = authGeneration;
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),70000);
  try {
  const response = await fetch(`/api/${path}`, {
    signal:controller.signal,
    method: data === undefined ? 'GET' : 'POST', cache: 'no-store',
    headers: {'X-Resume-Token': token, ...(data === undefined ? {} : {'Content-Type':'application/json'})},
    ...(data === undefined ? {} : {body: JSON.stringify(data)})
  });
  const result = await response.json();
  if (generation !== authGeneration) throw new Error('连接已变化，请重新读取。');
  if (response.status === 401) { forget(); $('login-error').textContent = result.error; }
  if (!response.ok) { const error=new Error(result.error || '服务暂时不可用，请稍后刷新。');error.status=response.status;throw error; }
  return result;
  } finally { clearTimeout(timeout); }
}
function loadThreads() {
  const generation=authGeneration;
  // Cache display metadata only; checking and starting a task still use live requests.
  if(threadsLoadedAt && Date.now()-threadsLoadedAt<15000) return Promise.resolve(threads);
  if(threadsRequest?.generation===generation) return threadsRequest.promise;
  const request={generation};
  request.promise=api('threads').then(rows=>{
    if(generation!==authGeneration) throw new Error('连接已变化，请重新读取。');
    if(!Array.isArray(rows)) throw new Error('本地对话列表格式不正确，请重新读取。');
    threads=rows; threadsLoadedAt=Date.now(); return rows;
  }).finally(()=>{if(threadsRequest===request) threadsRequest=null;});
  threadsRequest=request;
  return request.promise;
}
function renderDesktopStatus(value) {
  const status=value?.ipc;
  const live=status==='connected' || status==='app_tools';
  $('desktop-status').className=status && !live ? 'notice warning' : 'notice';
  $('desktop-state').textContent=status==='app_tools' ? '新版 App 通道已连接 · 仍需逐任务检查' : status==='connected' ? '桌面通道已连接 · 仍需逐任务检查' : status==='unavailable' ? '原对话自动续跑暂不可用' : '原对话自动续跑 · 待检查';
  const reason=value?.ipcReason || (live ? '桌面握手成功，仍须核验所选任务的实时状态。' : '桌面通道尚未确认可用。');
  $('desktop-reason').textContent=value ? `${reason} 额度可读取不代表可以自动续跑；发送前仍须核验所选任务、排队状态和额度。仍可查看任务列表和停止已有监控。` : '连接控制台后检查桌面通道；额度可读取不代表可以自动续跑。';
}
function renderQuota(value) {
  quota = value;
  const app=value.app || {};
  $('version').textContent = [`App ${app.version || '版本未知'}`, app.build ? `build ${app.build}` : app.cliVersion ? `CLI ${app.cliVersion}` : ''].filter(Boolean).join(' · ');
  $('quota-updated').textContent = `${timeLabel(value.checkedAt)} 读取`;
  $('quota-reason').textContent = value.quotaReason || value.reason;
  renderDesktopStatus(value);
  for (const key of ['primary','secondary']) {
    const window = value[key];
    if (!window || !Number.isFinite(window.usedPercent) || window.usedPercent < 0 || window.usedPercent > 100) {
      $(key+'-percent').textContent = '—'; $(key+'-bar').value = 0;
      $(key+'-reset').textContent = '窗口数据不可用'; continue;
    }
    const remaining = Math.max(0, Math.min(100, 100-window.usedPercent));
    $(key+'-percent').textContent = `${Math.round(remaining)}%`;
    $(key+'-bar').value = remaining;
    $(key+'-reset').textContent = Number.isFinite(window.resetsAt) ? `${timeLabel(window.resetsAt)} 重置` : '重置时间未知';
  }
  clocks();
}
function clocks() {
  for (const key of ['primary','secondary']) {
    const reset = quota?.[key]?.resetsAt;
    if (!Number.isFinite(reset)) { $(key+'-clock').textContent = '—'; continue; }
    const seconds = Math.ceil(reset - Date.now()/1000);
    if (seconds <= 0) { $(key+'-clock').textContent = '已到时间，等待重查'; continue; }
    const days = Math.floor(seconds/86400), hours = Math.floor((seconds%86400)/3600), minutes = Math.floor((seconds%3600)/60);
    $(key+'-clock').textContent = days > 0 ? `约 ${days}天 ${hours}时` : `${String(hours).padStart(2,'0')}:${String(minutes).padStart(2,'0')}:${String(seconds%60).padStart(2,'0')}`;
  }
}
function titleFor(id) { return threads.find(t=>t.id===id)?.title || '对话标题暂不可用'; }
function renderWatches(rows,readStarted=Date.now()) {
  if(!Array.isArray(rows) || rows.some(r=>!r || !UUID.test(r.thread_id) || ![0,1,false,true].includes(r.enabled))) throw new Error('监控记录格式不正确，不能确认状态。');
  lastWatchRead=Math.max(lastWatchRead,readStarted);renderMutation();
  $('watch-error').textContent = '';
  $('task-count').textContent = rows.length;
  $('nav-count').textContent = rows.filter(r=>r.enabled).length;
  $('watch-updated').textContent = `监控记录更新于 ${new Date().toLocaleTimeString('zh-CN')} · 页面打开时每 15 秒刷新`;
  if (!rows.length) {
    const empty = node('div','empty-state');
    const symbol = node('div','relay-symbol'); symbol.setAttribute('aria-hidden','true'); symbol.append(node('span'),node('i'),node('span'));
    empty.append(symbol,node('h3','','还没有监控任务'),node('p','','选择一个正在运行的长任务。若它因额度耗尽停止，续航会等待恢复。'),node('span','empty-note','不会接管其他任务 · 不会自动批准操作'));
    $('watch-list').replaceChildren(empty); return;
  }
  const cards = rows.map(row => {
    const card=node('article','watch-card'), main=node('div'), side=node('div','watch-side');
    main.append(node('h3','',titleFor(row.thread_id)),node('p','',row.reason));
    const meta=node('div','watch-meta'); meta.append(node('span','',`本次尝试 ${row.attempts} / ${row.max_resumes}`),node('span','',`状态写入 ${timeLabel(row.updated)}`));
    if (row.process === 'not_running') meta.append(node('span','error','监控进程已退出，请检查后重新开启'));
    main.append(meta);
    const state=row.status==='starting' && row.pid && row.process!=='not_running'
      ? ['托管中 · 后台核验','muted'] : states[row.status] || ['未知状态','warning'];
    side.append(node('span',`pill ${state[1]}`,state[0]));
    const button=node('button','button secondary',row.enabled ? '停止监控' : '检查任务');
    button.addEventListener('click',()=>row.enabled ? openStop(row) : openChooser(row.thread_id)); side.append(button); card.append(main,side); return card;
  });
  $('watch-list').replaceChildren(...cards);
}
async function refreshWatches(start=null, attempt=0) {
  if(!connected || document.hidden) return;
  const generation=authGeneration, request=++watchGeneration, readStarted=Date.now();
  const current=()=>generation===authGeneration && request===watchGeneration;
  try {
    const rows=await api('watches');
    if(!current()) return;
    renderWatches(rows,readStarted);
    // Follow startup on the local ledger only. Never resubmit a mutation or poll quota here.
    if(start && attempt<START_FOLLOW_MS.length && rows.some(r=>r.thread_id===start.threadId &&
        r.pid===start.pid && r.enabled && r.status==='starting' && r.process!=='not_running')) {
      setTimeout(()=>{ if(current()) refreshWatches(start,attempt+1); },START_FOLLOW_MS[attempt]);
    }
  } catch(e) {
    if(!current()) return;
    $('watch-error').textContent=`读取失败：${e.message}`;
    $('watch-updated').textContent='以下是上次读取的记录，不能代表当前状态。';
    for(const button of $('watch-list').querySelectorAll('button')) button.disabled=true;
  }
}
async function refresh(forceQuota=false) {
  if (!connected || reading || document.hidden) return;
  reading=true; busy($('refresh'),true,'读取中…');
  const generation=authGeneration, request=++refreshGeneration;
  const current=()=>generation===authGeneration && request===refreshGeneration;
  const jobs = [refreshWatches()];
  // A background tab should not read the account endpoint every minute; the
  // countdown is client-side, and an explicit refresh always forces a read.
  if(forceQuota || Date.now()-lastQuotaFetch>300000) {
    lastQuotaFetch=Date.now();
    jobs.push(api('quota').then(value=>{if(current())renderQuota(value);}).catch(e=>{ if(!current())return; $('quota-reason').textContent=`读取失败：${e.message}`; $('quota-updated').textContent='数据可能过期，请刷新'; renderDesktopStatus({ipc:'unknown',ipcReason:'本次检查未完成，桌面通道状态可能已变化，请刷新。'}); }));
  }
  await Promise.allSettled(jobs); if(current()){reading=false; busy($('refresh'),!connected,'刷新状态');}
}
async function login(event) {
  event?.preventDefault();
  const generation=++authGeneration;
  refreshGeneration+=1;reading=false;lastWatchRead=0;
  threads=[];threadsLoadedAt=0;threadsRequest=null;
  if(event) { token=$('token').value.trim(); sessionStorage.setItem('relay-token',token); }
  if(!token) return;
  const button=$('login-form').querySelector('button'); busy(button,true,'连接中…'); $('login-error').textContent='';
  try {
    const readStarted=Date.now();
    const rows=await api('watches'); if(generation!==authGeneration)return;
    connectedUI(true); $('token').value=''; renderWatches(rows,readStarted); notice('');
    await Promise.allSettled([refresh(true), loadThreads().then(()=>{if(generation===authGeneration) return refreshWatches();})]);
  } catch(e) { if(generation===authGeneration){$('login-error').textContent=e.message; connectedUI(false);} }
  finally { if(generation===authGeneration)busy(button,false,'连接'); }
}
function selectedId() { return $('thread-id').value.trim().toLowerCase(); }
function updateSelection() {
  const id=selectedId(), task=threads.find(t=>t.id===id);
  $('selected-task').hidden=!id;
  $('selected-title').textContent=task?.title || '手动输入的任务';
  $('check-button').hidden=!id;
  for(const button of $('thread-options').querySelectorAll('.thread-option')) {
    const selected=button.dataset.threadId===id;
    button.setAttribute('aria-pressed',String(selected));
    button.querySelector('.selection-marker').hidden=!selected;
    const assessment=assessments.get(button.dataset.threadId);
    const label=button.querySelector('.task-state');
    if(label) label.textContent=assessment ? `上次识别：${taskStates[assessment.taskState]||'状态未知'}` : '选中后识别状态';
  }
}
function renderThreads() {
  const term=$('search').value.trim().toLocaleLowerCase();
  const filtered=threads.filter(t=>($('show-archived').checked || !t.archived) && (t.title+' '+t.id).toLocaleLowerCase().includes(term));
  filtered.sort((a,b)=>(Number(b.updatedAt)||0)-(Number(a.updatedAt)||0));
  const matches=term || showAllThreads ? filtered : filtered.slice(0,10);
  $('thread-count').textContent=`已读取 ${threads.length} 个本地对话 · 当前显示 ${matches.length} / ${filtered.length} 个`;
  $('show-more-threads').hidden=Boolean(term) || filtered.length<=10;
  $('show-more-threads').textContent=showAllThreads ? '只看最近 10 个' : `显示全部 ${filtered.length} 个`;
  $('show-more-threads').setAttribute('aria-expanded',String(showAllThreads));
  const buttons=matches.map(t=>{
    const button=node('button','thread-option'); button.type='button'; button.dataset.threadId=t.id;
    const marker=node('span','selection-marker','已选中'); marker.hidden=true;
    button.append(node('strong','',t.title),node('span','task-state meta','选中后识别状态'),marker);
    if(t.archived) button.append(node('span','pill muted','已归档'));
    button.addEventListener('click',()=>{ if(starting) return; $('thread-id').value=t.id; updateSelection(); checkTask(); }); return button;
  });
  $('thread-options').replaceChildren(...(buttons.length ? buttons : [node('p','meta',term?'没有匹配的对话，请换个标题搜索。':'暂无本地对话，请先在 Codex 中开始一个任务。')]));
  updateSelection();
}
function invalidateCheck() {
  checkGeneration+=1;
  checked=null; $('start-form').hidden=true; $('check-result').hidden=true; $('confirm-start').checked=false; $('action-error').textContent='';
  busy($('check-button'),false,'检查任务');
}
async function openChooser(id='') {
  if(starting) { notice('开启请求仍在处理，请先等待结果并查看监控记录。',true); return; }
  const generation=++pickerGeneration, auth=authGeneration;
  pickerView(false);
  $('manual-selection').open=false;
  $('max-resumes').value='1';
  showAllThreads=false;
  $('thread-id').value=id; invalidateCheck(); updateSelection(); $('search').value=''; $('thread-error').textContent='';
  const hasList=threadsLoadedAt>0;
  if(hasList) {
    renderThreads();
    if(Date.now()-threadsLoadedAt>=15000) $('thread-count').textContent+=' · 上次列表，正在后台更新…';
  } else {
    $('thread-options').replaceChildren(node('p','meta','正在读取全部本地对话…'));
    $('thread-count').textContent='正在读取完整列表（包含后续分页）';
  }
  if(!$('task-dialog').open) $('task-dialog').showModal();
  try {
    await loadThreads();
    if(generation!==pickerGeneration || auth!==authGeneration || !$('task-dialog').open) return;
    renderThreads();
  } catch(e) {
    if(generation!==pickerGeneration || auth!==authGeneration || !$('task-dialog').open) return;
    $('thread-error').textContent=e.message+(hasList?' 正显示上次列表；选中后仍会重新检查任务。':'');
    if(hasList) { renderThreads(); $('thread-count').textContent+=' · 上次列表，更新失败'; }
    else $('thread-options').replaceChildren();
  }
}
function pickerView(details) {
  $('picker-browser').hidden=details;
  $('task-details').hidden=!details;
}
function backToList() {
  const button=node('button','button secondary back-to-list','返回对话列表');
  button.type='button';
  button.addEventListener('click',()=>{ if(starting) return; invalidateCheck(); pickerView(false); $('search').focus({preventScroll:true}); });
  return button;
}
async function checkTask(event) {
  event?.preventDefault();
  if(starting) return;
  const id=selectedId(); invalidateCheck(); updateSelection();
  if(!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(id)) {
    pickerView(false);
    $('action-error').textContent='请选择列表中的对话；使用高级选项时，请填写完整的会话编号。'; return;
  }
  const generation=checkGeneration;
  const stillSelected=()=>generation===checkGeneration && selectedId()===id && $('task-dialog').open;
  busy($('check-button'),true,'检查中…');
  pickerView(true);
  $('task-details').scrollTop=0;
  $('check-result').className='check-result';
  $('check-result').replaceChildren(backToList(),node('p','','正在识别任务状态…'));
  $('check-result').hidden=false;
  try {
    const result=await api(`check?threadId=${encodeURIComponent(id)}`);
    if(!stillSelected()) return;
    if(result.threadId!==id) throw new Error('检查结果与所选任务不一致，已取消。请重新检查。');
    checked=result; assessments.set(id,result); updateSelection();
    const canStart=canEnroll(result);
    $('check-result').className=`check-result${canStart?'':' blocked'}`;
    $('check-result').replaceChildren(backToList(),node('span','pill',taskStates[result.taskState]||'状态未知'),node('strong','',result.title||titleFor(id)),node('p','',result.reason||'无法确认任务状态，不能加入托管。'),node('p','meta',`${result.source==='live'?'App 实时状态':'所选对话历史'} · ${canStart?'可以加入托管':'无需或暂不能托管'}${result.connection==='unavailable'?' · 桌面通道不可用，不能保证在原对话自动续跑':''}`));
    if(result.source==='history' && canStart) $('check-result').append(node('p','meta','实时连接尚未恢复。历史记录只用于筛选；加入后会等待 App 恢复实时连接，重新核验实时状态与额度前不会发送消息。'));
    if(result.model) $('check-result').append(node('p','meta',`沿用模型：${result.model}`));
    if(result.ignoredInterruptedPickerRequests) $('check-result').append(node('p','meta',`已核实 ${result.ignoredInterruptedPickerRequests} 个旧轮次的文件夹选择请求属于已中断轮次；当前审批仍会阻止续跑。`));
    $('check-result').hidden=false; $('start-form').hidden=!canStart;
    $('check-result').scrollIntoView({block:'start'});
  } catch(e) {
    if(!stillSelected()) return;
    checked=null; $('start-form').hidden=true;
    $('check-result').className='check-result blocked';
    $('check-result').replaceChildren(backToList(),node('strong','','状态暂不可用：'+titleFor(id)),node('p','',e.message),node('p','meta','实时状态和历史记录均未能确认任务资格，或接口不兼容。此次没有开启监控或发送消息；已有托管不受本次检查影响。'));
    $('check-result').hidden=false;
    $('check-result').scrollIntoView({block:'start'});
  } finally { if(stillSelected()) busy($('check-button'),false,'重新检查'); }
}
function canEnroll(result) {
  return result?.canMonitor===true && ['running','quota_limited'].includes(result.taskState) && ['wait','resume'].includes(result.decision);
}
async function startTask(event) {
  event.preventDefault();
  if(!checked || checked.threadId!==selectedId() || !canEnroll(checked) || starting) return;
  starting=true; busy($('start-button'),true,'正在开启…'); $('action-error').textContent='';
  const generation=authGeneration;
  const data={threadId:checked.threadId,maxResumes:Number($('max-resumes').value),confirmed:$('confirm-start').checked};
  if($('limit-id').value.trim()) data.limitId=$('limit-id').value.trim();
  try {
    const result=await mutate('start',data); if(generation!==authGeneration)return; $('task-dialog').close();
    notice(result.status==='starting' ? '监控进程已启动，额度和任务状态将在后台核验。请以下方监控记录为准。'
      : `任务已提交监控，当前状态：${states[result.status][0]}。请以下方监控记录为准。`);
    refreshWatches(result.status==='starting' ? result : null);
  } catch(e) {
    if(generation!==authGeneration)return;
    $('action-error').textContent=e.message;
    // An uncertain HTTP outcome must never encourage a blind resubmit.
    checked=null; $('start-form').hidden=true; $('check-result').hidden=true;
    notice('开启结果需检查。请先刷新监控记录，再决定是否重新检查任务。',true); await refresh();
  } finally { starting=false; busy($('start-button'),false,'加入托管');renderMutation(); }
}
function openStop(row) { selectedStop=row.thread_id; $('stop-task').textContent=titleFor(row.thread_id); $('stop-error').textContent=''; $('stop-dialog').showModal();renderMutation(); }
async function stopTask() {
  if(!selectedStop) return;
  const generation=authGeneration, target=selectedStop;
  busy($('confirm-stop'),true,'正在停止…');
  try { await mutate('stop',{threadId:target}); if(generation!==authGeneration)return; $('stop-dialog').close(); notice('已停止后续自动续跑。正在执行的 Codex 任务不受影响。'); await refreshWatches(); }
  catch(e) { if(generation===authGeneration){$('stop-error').textContent=e.message;notice('停止结果需检查。请刷新记录并人工核对；不会自动重试。',true);} }
  finally { busy($('confirm-stop'),false,'停止监控');renderMutation(); }
}
for (const dialog of [$('task-dialog'), $('stop-dialog')]) {
  dialog.addEventListener('keydown', event=>{
    if(event.key==='Escape') { event.preventDefault(); dialog.close(); }
  });
}
$('login-form').addEventListener('submit',login);
$('refresh').addEventListener('click',()=>refresh(true));
$('choose-task').addEventListener('click',()=>openChooser());
$('close-dialog').addEventListener('click',()=>$('task-dialog').close());
$('search').addEventListener('input',renderThreads);
$('show-more-threads').addEventListener('click',()=>{showAllThreads=!showAllThreads;renderThreads();});
$('show-archived').addEventListener('change',renderThreads);
$('thread-id').addEventListener('input',()=>{ invalidateCheck(); updateSelection(); });
$('task-dialog').addEventListener('close',()=>{ pickerGeneration+=1; invalidateCheck(); });
$('check-form').addEventListener('submit',checkTask);
$('start-form').addEventListener('submit',startTask);
$('cancel-stop').addEventListener('click',()=>$('stop-dialog').close());
$('confirm-stop').addEventListener('click',stopTask);
$('disconnect').addEventListener('click',()=>{forget();notice('页面已断开，后台监控不受影响。');});
setInterval(()=>refresh(),15000); setInterval(clocks,1000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden) refresh(true);});
if(token) login();

$('confirm-mutation-review').addEventListener('change',renderMutation);
$('acknowledge-mutation').addEventListener('click',acknowledgeMutation);
$('refresh-mutation').addEventListener('click',()=>refresh());
window.addEventListener('storage',event=>{if(event.key===MUTATION_KEY || event.key===null){$('confirm-mutation-review').checked=false;renderMutation();}});
renderMutation();
