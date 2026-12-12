// Offline UI regression checks. From the repository root, run node tests/test_ui_recovery.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = name => fs.readFileSync(path.join(__dirname, '..', 'web', name), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

class Element {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.events = {};
    this.classList = {toggle() {}};
    this.value = '';
  }
  addEventListener(type, callback) { this.events[type] = callback; }
  dispatchEvent(event) { this.events[event.type]?.(event); }
  querySelectorAll() { return []; }
  add(option) { this.append(option); }
  append(...children) { this.children.push(...children); }
  after() {}
  replaceChildren(...children) { this.children = children; }
}

function workspace() {
  const elements = {};
  const by = id => elements[id] ??= new Element();
  const document = new Element();
  document.body = new Element();
  document.getElementById = id => id === 'draftStorageWarning' ? null : by(id);
  document.createElement = () => new Element();
  const data = {};
  const localStorage = {
    setItem(key, value) { data[key] = value; },
    getItem(key) { return data[key]; },
    removeItem(key) { delete data[key]; }
  };
  const a = {id:'A', title:'A', pages:[], panels:[]};
  const b = {...a, id:'B', title:'B'};
  const run = {id:'s1', project_id:'A', status:'paused', target_panels:3, current_job_id:'j1'};
  const routes = {
    '/api/workspace':{projects:[a,b], starts:[run]},
    '/api/story/projects/A':a, '/api/story/projects/B':b,
    '/api/story/starts/s1':run, '/api/story/starts/s1/resume':run,
    '/api/story/projects/A/settings':{job_id:'j1'},
    '/api/story/jobs/j1':{id:'j1', project_id:'A', status:'failed', retryable:true, restartable:true}
  };
  const posts = [], calls = [];
  const api = async (url, method) => {
    calls.push(url);
    if (method === 'POST') posts.push(url);
    assert.ok(url in routes, 'Unexpected request ' + url);
    return routes[url];
  };
  const window = new Element();
  const context = vm.createContext({
    window, document, localStorage, api, Option:function(){}, Event, CustomEvent,
    location:{search:''}, URLSearchParams, setTimeout, clearTimeout
  });
  for (const file of ['middle.js','workspace.js']) vm.runInContext(read(file), context, {filename:file});
  const select = id => {
    by('storyProjects').value = id;
    return by('storyProjects').onchange();
  };
  return {by, window, routes, select, posts, calls, localStorage};
}

async function testSwitch() {
  const {by, window, routes, select, posts} = workspace();
  await settle();
  assert.equal(by('middleTitle').textContent, 'A');
  assert.equal(by('runResume').hidden, false);
  await window.ComicMiddle.trackJob({id:'j1',project_id:'A'});
  assert.equal(by('middleJobActions').hidden, false);

  const staleProject = deferred(), staleRaw = deferred();
  routes['/api/story/projects/A'] = staleProject.promise;
  routes['/api/story/jobs/j1/response'] = staleRaw.promise;
  window.events.focus();
  const pendingRaw = by('runRaw').onclick();
  await select('B');
  staleProject.resolve({id:'A',title:'old',pages:[],panels:[]});
  staleRaw.resolve({text:'A response'});
  await pendingRaw;
  await settle();
  assert.equal(by('middleTitle').textContent, 'B');
  assert.equal(by('runRawText').hidden, true);
  assert.equal(by('storyProgress').hidden, true);
  assert.equal(by('middleJobActions').hidden, true);
  await by('runResume').onclick();
  await by('middleRetry').onclick();
  assert.deepEqual(posts, []);

  await select('A');
  await settle();
  assert.equal(by('runResume').hidden, false);
  assert.equal(by('middleJobActions').hidden, false);
  await by('runResume').onclick();
  assert.deepEqual(posts, ['/api/story/starts/s1/resume']);
}

async function testLateJob() {
  const {window, routes, by} = workspace();
  await settle();
  const pending = deferred();
  routes['/api/story/jobs/j1'] = pending.promise;
  const tracked = window.ComicMiddle.trackJob({id:'j1',project_id:'A'});
  window.ComicMiddle.render(routes['/api/story/projects/B']);
  pending.resolve({id:'j1',project_id:'A',status:'complete'});
  await tracked;
  assert.equal(by('middleTitle').textContent, 'B');
}

async function testStorageFull() {
  const {by, window, localStorage, calls, posts, routes} = workspace();
  await settle();
  localStorage.setItem = () => { throw new Error('QuotaExceededError'); };
  localStorage.removeItem = () => { throw new Error('SecurityError'); };
  routes['/api/story/jobs/j1'] = {id:'j1',project_id:'A',kind:'settings',status:'complete'};
  assert.equal(await window.ComicMiddle.saveSettings({}, 'current-settings-A'), true);
  await settle();
  assert.deepEqual(posts, ['/api/story/projects/A/settings']);
  assert.equal(calls.filter(url => url === '/api/story/jobs/j1').length, 1);
  assert.equal(by('storyProjects').disabled, false);
  assert.equal(by('middleJobActions').hidden, true);
}

async function testUnknownRequest() {
  const html = read('image-editor.html');
  for (const m of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) new vm.Script(m[1]);
  const code = html.slice(html.indexOf('async function recoverJobs()'), html.indexOf('async function applyCandidate()'));
  let posts = 0, confirmations = 0, accepted = false, jobs = [], unavailable = false, stored;
  const state = {projectId:'A',pageId:'G',busy:false,history:[]};
  const button = {};
  const context = vm.createContext({
    state, window:{
      ImageCostUI:{confirm: async () => true},
      confirm: () => { confirmations++; return accepted; }
    },
    $: () => button, busy(value) { state.busy = value; },
    say() {}, saveDraft() { stored = JSON.stringify(state.pending); },
    renderPayload: () => ({}), editorPath: () => '/studio', inpaintEditor:null,
    isActive: job => job.status === 'running', renderHistory() {},
    clearTimeout, setTimeout,
    api: async (url, body) => {
      if (body) { posts++; throw Object.assign(new Error('offline'), {uncertain:true}); }
      if (unavailable) throw new Error('offline');
      if (url === '/api/story/jobs') return {jobs};
      if (url === '/api/story/jobs/j2') return jobs[0];
      throw new Error('Unexpected request ' + url);
    },
    refreshStudio: async () => {}
  });
  vm.runInContext(code, context);
  await context.generate();
  assert.equal(state.busy, true);
  assert.equal(JSON.parse(stored).job_id, null);
  unavailable = true;
  await context.checkProgress();
  assert.equal(confirmations, 0);
  unavailable = false;
  await context.checkProgress();
  assert.equal(confirmations, 1);
  assert.equal(state.busy, true);
  await context.generate();
  assert.equal(posts, 1);
  accepted = true;
  await context.checkProgress();
  assert.equal(confirmations, 2);
  assert.equal(stored, 'null');
  assert.equal(state.busy, false);
  assert.equal(posts, 1);

  // A server timestamp may include microseconds while JS stores only milliseconds.
  state.pending = {job_id:null, uncertain_since:'2026-01-01T12:30:00.123Z'};
  state.busy = true;
  jobs = [{id:'j2',project_id:'A',target_id:'G',kind:'studio_render',status:'complete',
    created:'2026-01-01T12:30:00.123567+00:00'}];
  await context.checkProgress();
  assert.equal(confirmations, 2);
  assert.equal(state.busy, false);
  assert.equal(posts, 1);
}

async function testImageQuote(){
  const window = {};
  const calls = [];
  const fetch = async (url, request) => {
    calls.push([url,JSON.parse(request.body)]);
    return {ok:true,json:async()=>({can_generate:true,width:832,height:1216,steps:23,
      image_key_id:'chosen',requires_confirmation:false})};
  };
  vm.runInNewContext(read('image_cost_ui.js'),{window,fetch});
  const job={project_id:'a',target_id:'g',retry_image_settings:{steps:23},saved_image_response:true};
  const local=await window.ImageCostUI.retryOptions(job,false);
  assert.deepEqual({...local},{restart:false});
  assert.equal(calls.length,0);
  const restart=await window.ImageCostUI.retryOptions(job,true);
  assert.deepEqual({...restart},{restart:true,image_key_id:'chosen',anlas_confirmed:false});
  assert.deepEqual(calls[0],['/api/story/projects/a/pages/g/image-cost',{image_settings:{steps:23}}]);
  const payload={anlas_confirmed:true,image_key_id:'prior'};
  await window.ImageCostUI.confirm({project_id:'a',page_id:'g',payload});
  assert.equal(payload.image_key_id,'chosen');
  assert.equal(payload.anlas_confirmed,undefined);
}

(async () => {
  for (const test of [testSwitch,testLateJob,testStorageFull,testUnknownRequest,testImageQuote]) {
    await test();
    console.log('OK',test.name);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
