// Offline, dependency-free. Run node tests/test_reference_cost_ui.js.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname,'..','web','image_cost_ui.js'),'utf8');
const settle = () => new Promise(resolve=>setImmediate(resolve));

function fixture(...quotes) {
  const document = {};
  class Element {
    constructor(tag) {
      this.tag = tag;
      this.children = [];
      this.handlers = {};
      this.style = {};
      this.textContent = '';
    }
    append(...items) {
      for (const item of items) { item.parent = this; this.children.push(item); }
    }
    find(tag) {
      return this.children.flatMap(child=>[...(child.tag===tag?[child]:[]),...child.find(tag)]);
    }
    text() { return [this.textContent,...this.children.map(child=>child.text())].join(' '); }
    addEventListener(type, handler) { this.handlers[type] = handler; }
    fire(type,event={}) {
      this['on'+type]?.(event);
      this.handlers[type]?.(event);
    }
    click() { if (!this.disabled) this.fire('click'); }
    focus() { document.activeElement = this; }
    remove() { this.parent.children = this.parent.children.filter(row=>row!==this); }
    showModal() { this.open = true; }
    close() { this.open = false; this.fire('close'); }
  }
  document.body = new Element('body');
  document.createElement = tag=>new Element(tag);
  const window = {}, calls = [], generated = [];
  async function fetch(url,options) {
    assert.match(url,/^\/api\/story\/projects\/project\/pages\/\w+\/image-cost$/);
    assert.equal(options.method,'POST');
    assert.equal(options.headers['X-NAIMangaMaker'],'1');
    calls.push({url,body:JSON.parse(options.body)});
    assert.ok(quotes.length,'unexpected extra quote');
    const result = quotes.shift();
    return {ok:!result.error,json:async()=>result};
  }
  vm.runInNewContext(code,{window,document,fetch});
  const ui = window.ImageCostUI;
  async function generate(...requests) {
    const confirmed = requests.length===1 ? await ui.confirm(requests[0]) : await ui.confirmBatch(requests);
    if (confirmed) generated.push(...requests.map(r=>r.payload));
    return confirmed;
  }
  function modal() {
    const dialogs = document.body.find('dialog');
    assert.equal(dialogs.length,1);
    const [dialog] = dialogs;
    assert.equal(dialog.open,true);
    const [cancel,ok] = dialog.find('button');
    assert.equal(document.activeElement,cancel);
    const inputs=dialog.find('input');
    return {dialog,cancel,ok,selectors:dialog.find('select'),
      checkboxes:inputs.filter(i=>i.type==='checkbox'),strengths:inputs.filter(i=>i.type==='number')};
  }
  return {document,generate,modal,calls,generated,ui,window};
}

const item = (id,type='character',name='유나')=>({id:id.repeat(64),type,actors:[{name}]});
const free = {
  width:832,height:1216,steps:23,image_key_id:'chosen',can_generate:true,
  requires_confirmation:false,anlas_status:'free'
};
const quote = (changes={})=>({
  ...free,requires_confirmation:true,anlas_status:'paid',base_anlas_status:'free',
  reference_items:[item('a')],reference_basis:'basis',reference_seed:17,
  reference_anlas:5,reference_unit:5,reference_limit:16,reference_ticket:'ticket',
  visible_actors:1,page_number:2,...changes
});
const request = (page_id='page',payload={})=>({project_id:'project',page_id,payload});
const confirmed = {image_key_id:'chosen',reference_ticket:'ticket',seed:17,anlas_confirmed:true};

async function testCancelEscAndClose() {
  for (const action of ['cancel','escape','close']) {
    const app = fixture(quote());
    const req = request('page',{image_key_id:'old',reference_ticket:'old',anlas_confirmed:true});
    const result = app.generate(req);
    await settle();
    const {dialog,cancel,ok} = app.modal();
    assert.equal(dialog.find('h2')[0].textContent,'참조 사용으로 Anlas가 추가됩니다');
    assert.match(dialog.text(),/유나/);
    assert.equal(dialog.find('img')[0].src,'/api/character-references/'+'a'.repeat(64));
    assert.equal(cancel.textContent,'취소');
    assert.equal(ok.textContent,'5 Anlas 사용하고 생성');
    assert.deepEqual(req.payload,{});
    assert.equal(await app.generate(request('duplicate')),false);
    assert.equal(app.calls.length,1);
    if (action==='cancel') cancel.click();
    if (action==='escape') {
      let prevented = false;
      dialog.fire('cancel',{preventDefault(){prevented=true;}});
      assert.equal(prevented,true);
    }
    if (action==='close') dialog.close();
    assert.equal(await result,false);
    assert.equal(app.document.body.children.length,0);
    assert.deepEqual(app.generated,[]);
    assert.deepEqual(req.payload,{});
  }
}

async function testConfirmAndSingleUse() {
  const app = fixture(quote());
  const result = app.generate(request());
  await settle();
  const {dialog,ok,selectors} = app.modal();
  assert.match(dialog.text(),/기본 0 Anlas · 참조 \+5 Anlas/);
  assert.match(dialog.text(),/총 예상 비용 5 Anlas/);
  assert.deepEqual(selectors[0].children.map(row=>row.value),['character','character_style','style','outfit']);
  assert.equal(app.generated.length,0);
  ok.click(); ok.click();
  assert.equal(await result,true);
  assert.deepEqual(app.generated,[confirmed]);
  assert.equal(app.calls.length,1);
}

async function testRequoteAndDeduplicate() {
  const refs = [item('a'),item('a','style','현우')];
  const app = fixture(
    quote({reference_items:refs,reference_anlas:10,visible_actors:2}),
    quote({reference_items:refs,reference_selected:[refs[1]],reference_ticket:'changed'})
  );
  const result = app.generate(request());
  await settle();
  const {dialog,ok,selectors} = app.modal();
  assert.match(dialog.text(),/같은 이미지를 다른 유형/);
  assert.match(dialog.text(),/여러 인물이나 참조가 섞일/);
  assert.match(dialog.text(),/스타일은 페이지 전체/);
  assert.match(dialog.text(),/현우/);
  assert.equal(ok.textContent,'10 Anlas 사용하고 생성');
  selectors[0].value='style'; selectors[0].fire('change');
  assert.doesNotMatch(dialog.text(),/같은 이미지를 다른 유형/);
  assert.match(dialog.text(),/2페이지 · 참조 1장 · \+5 Anlas/);
  assert.match(dialog.text(),/여러 인물이나 참조가 섞일/);
  assert.equal(ok.textContent,'5 Anlas 사용하고 생성');
  assert.equal(app.calls.length,1);
  ok.click();
  assert.equal(await result,true);
  assert.equal(app.calls.length,2);
  assert.deepEqual(app.calls[1].body,{reference_choices:['style','style'],reference_basis:'basis',seed:17});
  assert.deepEqual(app.generated,[{...confirmed,reference_ticket:'changed'}]);
  assert.equal(refs[0].type,'character');
}

async function testExcludeAndLimit() {
  const app = fixture(
    quote({reference_items:[item('a'),item('b')],reference_anlas:10,reference_limit:1,reference_ticket:null}),
    quote({reference_ticket:'excluded',reference_anlas:0,reference_selected:[],requires_confirmation:false})
  );
  const result = app.generate(request());
  await settle();
  const {dialog,ok,checkboxes,selectors} = app.modal();
  assert.equal(ok.disabled,true);
  assert.match(dialog.text(),/1장 이하/);
  ok.click();
  assert.equal(app.generated.length,0);
  for (const [i,box] of checkboxes.entries()) {
    box.checked=false; box.fire('change');
    assert.equal(selectors[i].disabled,true);
    assert.equal(ok.disabled,false);
  }
  assert.equal(ok.textContent,'참조 없이 생성');
  assert.match(dialog.text(),/총 예상 비용 0 Anlas/);
  ok.click();
  assert.equal(await result,true);
  assert.deepEqual(app.calls[1].body.reference_choices,[null,null]);
  assert.deepEqual(app.generated,[{image_key_id:'chosen',reference_ticket:'excluded',seed:17}]);
}

async function testBatch() {
  const app = fixture(
    quote({page_number:1,reference_items:[item('a'),item('b','outfit')],reference_anlas:10}),
    quote({page_number:2,reference_ticket:'second',reference_seed:23}),
    free
  );
  const result = app.generate(request('one'),request('two'),request('three'));
  await settle();
  const {dialog,ok} = app.modal();
  assert.equal(app.calls.length,3);
  assert.match(dialog.text(),/1페이지 · 참조 2장 · \+10 Anlas/);
  assert.match(dialog.text(),/2페이지 · 참조 1장 · \+5 Anlas/);
  assert.match(dialog.text(),/3페이지 · 참조 0장 · \+0 Anlas/);
  assert.match(dialog.text(),/그림 3장 · 기본 0 Anlas · 참조 \+15 Anlas/);
  assert.match(dialog.text(),/총 예상 비용 15 Anlas/);
  assert.equal(ok.textContent,'15 Anlas 사용하고 생성');
  assert.deepEqual(app.generated,[]);
  ok.click();
  assert.equal(await result,true);
  assert.deepEqual(app.generated[0],confirmed);
  assert.deepEqual(app.generated[1],{...confirmed,reference_ticket:'second',seed:23});
  assert.equal(app.generated[2].reference_ticket,undefined);
  assert.equal(app.generated[2].anlas_confirmed,undefined);
  assert.deepEqual({...app.generated[2].image_settings},{width:832,height:1216,steps:23});
}

async function testUnknownAndBlocked() {
  const app = fixture(quote({base_anlas_status:'unknown'}),{...free,can_generate:false,message:'잔량 부족'});
  const result = app.generate(request());
  await settle();
  const {dialog,ok,cancel} = app.modal();
  assert.match(dialog.text(),/기본 비용 미확정 · 참조 \+5 Anlas/);
  assert.match(dialog.text(),/총 예상 비용 미확정/);
  assert.equal(ok.textContent,'기본 비용 및 참조 +5 Anlas 확인 후 생성');
  cancel.click();
  assert.equal(await result,false);
  const blocked = app.generate(request());
  await settle();
  const notice = app.modal();
  assert.match(notice.dialog.text(),/잔량 부족/);
  assert.equal(notice.ok,undefined);
  notice.cancel.click();
  assert.equal(await blocked,false);
  assert.deepEqual(app.generated,[]);
}

async function testRejectChangedQuote() {
  for (const change of [{reference_basis:'stale'},{reference_anlas:10},
    {base_anlas_status:'unknown'},{can_generate:false},{reference_ticket:null},{error:'수정 실패'},
    {reference_seed:1},{image_key_id:'other'},{reference_selected:[]},{reference_selected:[item('a')]},
    {reference_selected:[{...item('a','outfit'),strength:0.5}]}]) {
    const app = fixture(quote(),quote({reference_selected:[item('a','outfit')],...change}));
    const req = request();
    const result = app.generate(req);
    await settle();
    const {selectors,ok} = app.modal();
    selectors[0].value='outfit'; selectors[0].fire('change'); ok.click();
    await assert.rejects(result,/다시 확인|수정 실패/);
    assert.deepEqual(req.payload,{});
    assert.deepEqual(app.generated,[]);
  }
}

async function testAutoSingleApproval() {
  const app=fixture(quote());
  const chars=[
    {references:[{...item('a'),strength:0},{...item('b'),enabled:false}]},
    {references:[item('a'),item('a','style')]}
  ];
  assert.equal(await app.ui.confirmAutoReferences([{references:[{...item('b'),enabled:false}]}],2),true);
  assert.equal(app.document.body.children.length,0);
  for(const action of ['escape','close','cancel','accept']){
    const result=app.ui.confirmAutoReferences(chars,3);
    const {dialog,cancel,ok}=app.modal();
    assert.match(dialog.text(),/자동 완성 참조 비용 승인/);
    assert.match(dialog.text(),/최대 4페이지 × 페이지당 최대 2장/);
    assert.match(dialog.text(),/장당 5 Anlas/);
    assert.match(dialog.text(),/참조 비용 최대 40 Anlas/);
    assert.match(dialog.text(),/강도가 0이어도/);
    assert.match(dialog.text(),/등장하지 않는 인물은 제외/);
    assert.match(dialog.text(),/페이지마다 다시 묻지/);
    assert.match(dialog.text(),/기본 생성 비용이 무료/);
    assert.match(dialog.text(),/승인 범위를 넘으면 전송 전에 멈춥니다/);
    assert.doesNotMatch(dialog.text(),/undefined/);
    assert.equal(ok.textContent,'이번 자동 완성 승인 후 시작');
    assert.equal(await app.ui.confirmAutoReferences(chars,3),false);
    if(action==='escape')dialog.fire('cancel',{preventDefault(){}});
    if(action==='close')dialog.close();
    if(action==='cancel')cancel.click();
    if(action==='accept')ok.click();
    if(action==='accept')assert.deepEqual({...await result},{max_pages:4,max_anlas:40,unit:5});
    else assert.equal(await result,false);
    assert.equal(app.calls.length,0);
    assert.equal(app.document.body.children.length,0);
  }
  const many=Array.from({length:17},(_,i)=>({references:[item(String(i))]}));
  const resume=app.ui.confirmAutoReferences([{references:[item('a')]}],6,2);
  assert.match(app.modal().dialog.text(),/완료한 2페이지 제외/);
  assert.match(app.modal().dialog.text(),/최대 25 Anlas/);
  app.modal().ok.click();
  assert.deepEqual({...await resume},{max_pages:7,max_anlas:25,unit:5});
  for(const [pages,maxPages] of [[1,2],[14,15],[15,17],[30,32]]){
    const result=app.ui.confirmAutoReferences(many,pages);
    const {dialog,ok}=app.modal();
    assert.match(dialog.text(),/페이지당 최대 16장/);
    ok.click();
    assert.deepEqual({...await result},{max_pages:maxPages,max_anlas:maxPages*16*5,unit:5});
  }
  assert.equal(app.calls.length,0);
}

async function testStrengthValidationAndPricing() {
  for(const strength of [0,0.01,1.23,5]){
    const saved={...item('a'),strength:0.5};
    const changed={...item('a','outfit'),strength};
    const app=fixture(
      quote({reference_items:[saved]}),
      quote({reference_items:[saved],reference_selected:[changed],reference_ticket:'adjusted'})
    );
    const result=app.generate(request());
    await settle();
    const {dialog,selectors,checkboxes,strengths,ok}=app.modal();
    const [input]=strengths;
    assert.equal(input.value,'0.5');
    assert.deepEqual([input.min,input.max,input.step],['0','5','0.01']);
    for(const invalid of ['','-0.01','5.01','1.234','invalid']){
      input.value=invalid;input.fire('input');
      assert.match(dialog.text(),/소수점 둘째 자리/);
      assert.equal(ok.disabled,true);
      ok.click();
      assert.equal(app.calls.length,1);
    }
    checkboxes[0].checked=false;checkboxes[0].fire('change');
    assert.equal(input.disabled,true);
    assert.equal(ok.disabled,false);
    checkboxes[0].checked=true;checkboxes[0].fire('change');
    assert.equal(input.disabled,false);
    assert.equal(ok.disabled,true);
    input.value=String(strength);input.fire('input');
    selectors[0].value='outfit';selectors[0].fire('change');
    assert.equal(ok.disabled,false);
    assert.equal(ok.textContent,'5 Anlas 사용하고 생성');
    if(strength===0)assert.match(dialog.text(),/강도 0도 참조 비용/);
    ok.click();
    assert.equal(await result,true);
    assert.deepEqual(app.calls[1].body.reference_choices,[{type:'outfit',strength}]);
    assert.deepEqual(app.generated,[{...confirmed,reference_ticket:'adjusted'}]);
    assert.equal(saved.strength,0.5);
  }
}

async function testSharedStrengthAndExclusions() {
  const first={...item('a'),strength:0.3,actors:[{name:'유나',strength:0.3},{name:'현우',strength:1}]};
  const second={...item('a','style'),strength:0.9};
  const refs=[first,second];
  const app=fixture(quote({reference_items:refs,reference_anlas:10}),
    quote({reference_items:refs,reference_selected:[first]}));
  const result=app.generate(request());
  await settle();
  const {dialog,selectors,strengths,ok}=app.modal();
  assert.match(dialog.text(),/먼저 등장하는 유나/);
  strengths[1].value='';strengths[1].fire('input');
  assert.equal(ok.disabled,true);
  selectors[1].value='character';selectors[1].fire('change');
  assert.match(dialog.text(),/위쪽 항목의 강도 0.3/);
  assert.equal(strengths[1].disabled,true);
  assert.equal(ok.disabled,false);
  assert.equal(ok.textContent,'5 Anlas 사용하고 생성');
  ok.click();
  assert.equal(await result,true);
  assert.deepEqual(app.calls[1].body.reference_choices,['character','character']);
}

async function testUnsavedGuardAndCancelChanges() {
  const app=fixture(quote(),quote());
  const job={project_id:'project',target_id:'page',id:'failed',retry_image_settings:{steps:23}};
  app.window.ensureReferenceSettingsSaved=id=>id!=='project';
  assert.equal(await app.generate(request()),false);
  assert.equal(await app.generate(request('one'),request('two')),false);
  assert.equal(await app.ui.retryOptions(job,true),null);
  assert.equal(app.calls.length,0);
  app.window.ensureReferenceSettingsSaved=()=>true;
  const req=request('page',{source_sha256:'studio'});
  for(let attempt=0;attempt<2;attempt++){
    const result=app.generate(req);
    await settle();
    const {strengths,cancel}=app.modal();
    assert.equal(strengths[0].value,'1');
    strengths[0].value='0.37';strengths[0].fire('input');
    cancel.click();
    assert.equal(await result,false);
    assert.deepEqual(req.payload,{source_sha256:'studio'});
    assert.equal(app.calls[attempt].body.is_studio,true);
  }
  assert.equal(app.calls.length,2);
  assert.deepEqual(app.generated,[]);
}

async function testStrengthOnlyRetry() {
  const app=fixture(quote(),quote({reference_selected:[{...item('a'),strength:1.2}],reference_ticket:'new'}));
  const job={project_id:'project',target_id:'page',id:'failed',retry_image_settings:{steps:23},retry_reference_context:true};
  const result=app.ui.retryOptions(job,false);
  await settle();
  const {strengths,ok}=app.modal();
  strengths[0].value='1.2';strengths[0].fire('change');
  ok.click();
  assert.deepEqual({...await result},{restart:false,image_key_id:'chosen',anlas_confirmed:true,reference_ticket:'new',reference_seed:17});
  assert.equal(app.calls[1].body.retry_job_id,'failed');
  assert.deepEqual(app.calls[1].body.reference_choices,[{type:'character',strength:1.2}]);
}

async function testRetry() {
  const app = fixture(quote());
  const job = {project_id:'project',target_id:'page',id:'failed',retry_image_settings:{steps:23},
    retry_reference_context:true,saved_image_response:true};
  assert.deepEqual({...await app.ui.retryOptions(job,false)},{restart:false});
  assert.equal(app.calls.length,0);
  const result = app.ui.retryOptions(job,true);
  await settle();
  assert.deepEqual(app.calls[0].body,{image_settings:{steps:23},retry_job_id:'failed'});
  app.modal().ok.click();
  assert.deepEqual({...await result},{restart:true,anlas_confirmed:true,image_key_id:'chosen',
    reference_ticket:'ticket',reference_seed:17});
}

(async()=>{
  for (const test of [testCancelEscAndClose,testConfirmAndSingleUse,testRequoteAndDeduplicate,
    testExcludeAndLimit,testBatch,testUnknownAndBlocked,testRejectChangedQuote,testRetry,
    testAutoSingleApproval,testStrengthValidationAndPricing,testSharedStrengthAndExclusions,
    testUnsavedGuardAndCancelChanges,testStrengthOnlyRetry]) {
    await test();
    console.log('OK',test.name);
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
