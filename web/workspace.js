(() => {
 const by=id=>document.getElementById(id), form=by('storyForm');let active=null,timer=null,draftTimer=null,draftQueue=Promise.resolve(),ready=false,loadedRevision='',projectId='';
 const fieldIds=['storySeed','storyDirection','storyPlace','storyAction','storyState','storyCount','storyDialogue','storyTranslation','storyPages','storyMin','storyMax','storyPromptVersion'];
 const textNode=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
 let actorSerial=0,deletedActor=null;
 function actorValue(row){
  const field=key=>row.querySelector('[data-field='+key+']').value.trim();
  return {id:row.dataset.actorId,gender:field('gender'),name:field('name'),personality:field('personality'),appearance:field('appearance'),references:row.references.get()};
 }
 function actors(host='storyActors'){
  return [...by(host).children].map(actorValue).filter(r=>host==='currentActors'||r.name||r.personality||r.appearance||r.gender!=='auto'||r.references.length);
 }
 function changesPending(host){return [...by(host).children].some(row=>row.references.isBusy())}
 function clearActors(host){
  for(const row of by(host).children){row.characterLibrary?.destroy();row.references.destroy()}
  by(host).replaceChildren();
 }
 function saveCast(){
  if(!ready)return;
  clearTimeout(draftTimer);saveDraft();
 }
 function removeActor(box){
  const value=actorValue(box);
  deletedActor={value,index:[...by('storyActors').children].indexOf(box)};
  box.characterLibrary?.destroy();box.references.destroy();box.remove();
  by('removedActor').textContent=(value.name||'인물')+' 삭제됨';by('actorUndoBar').hidden=false;
  by('addActor').disabled=false;updateActorCount();syncLocks();saveCast();by('undoActor').focus();
 }
 by('undoActor').onclick=()=>{
  if(!deletedActor)return;
  const {value,index}=deletedActor,host=by('storyActors');
  const before=host.children[index]||null,box=actor(value);
  host.insertBefore(box,before);box.open=true;
  deletedActor=null;by('actorUndoBar').hidden=true;
  saveCast();box.querySelector('summary').focus();
 };
 function actor(value={},host='storyActors'){
  const box=textNode('details','actor-fields actor-fold'),head=textNode('summary','actor-head'),title=textNode('strong','actor-summary');
  const used=new Set([...by(host).children].map(row=>row.dataset.actorId));
  let id=value.id;
  if(host==='storyActors'&&(!/^actor[1-9]\d*$/.test(id)||used.has(id))){
   do{id='actor'+(++actorSerial)}while(used.has(id)||id===deletedActor?.value.id);
  }
  box.open=!Object.keys(value).length;box.dataset.actorId=id||'actor'+(used.size+1);head.append(title);box.append(head);
  const body=textNode('div','actor-body'),remove=textNode('button','','인물 삭제');remove.type='button';
  remove.onclick=()=>removeActor(box);
  const tools=textNode('div','actor-tools');if(host==='storyActors')tools.append(remove);body.append(tools);
  const gl=textNode('label','','성별'),gs=document.createElement('select');gs.dataset.field='gender';
  for(const [v,t] of [['auto','자동'],['girl','여성 · girl'],['boy','남성 · boy']])gs.add(new Option(t,v));
  gs.value=value.gender||'auto';gl.append(gs);body.append(gl);
  for(const [key,label] of [['name','이름'],['personality','성격'],['appearance','외형']]){
   const l=textNode('label','',label),input=document.createElement(key==='name'?'input':'textarea');input.dataset.field=key;input.value=value[key]||'';input.maxLength=key==='name'?200:5000;if(key!=='name')input.rows=2;l.append(input);body.append(l);
  }
  box.append(body);by(host).append(box);
  const nameInput=box.querySelector('[data-field=name]');
  const updateTitle=()=>{
   const name=nameInput.value.trim(),appearance=box.querySelector('[data-field=appearance]').value.trim().replace(/\s+/g,' '),gender=gs.value==='auto'?'인물':gs.value;
   const caption=name||gender+(appearance?' · '+appearance.slice(0,48)+(appearance.length>48?'…':''):'');
   title.textContent=[caption,window.CharacterReferences.summary(box.references.get())].filter(Boolean).join(' · ');
  };
  box.references=window.CharacterReferences.attach(body,{
   references:value.references,surface:box,nameInput,actor:()=>actorValue(box),
   projectId:host==='currentActors'?currentSettingsProject?.id:undefined,
   onChange:({continuous}={})=>{
    updateTitle();
    if(host==='currentActors')saveCurrentDraft();
    else if(continuous)scheduleDraft();
    else saveCast();
   },
   onBusy:busy=>{nameInput.readOnly=busy;if(busy)box.characterLibrary?.close();syncLocks()}
  });
  box.addEventListener('input',updateTitle);box.addEventListener('change',updateTitle);updateTitle();
  box.characterLibrary=window.CharacterLibrary.attach({genderInput:gs,nameInput,personalityInput:box.querySelector('[data-field=personality]'),appearanceInput:box.querySelector('[data-field=appearance]'),onSelect:row=>box.references.loadPreset(row)});
  updateActorCount(host);return box;
 }
 function updateActorCount(host='storyActors'){by(host==='storyActors'?'actorCount':'currentActorCount').textContent=by(host).children.length ? by(host).children.length+'명' : '선택';}
 let currentSettingsProject=null;
 const currentDraftKey=pid=>'naimanga-current-settings-'+pid;
 function currentSettingsValue(){return {direction:by('currentDirection').value,place:by('currentPlace').value,characters:actors('currentActors'),generation_options:{...currentSettingsProject.generation_options,translation_mode:by('currentTranslation').value}};}
 window.updateCurrentStorySettings=(p,reset=false)=>{
  const same=currentSettingsProject?.id===p.id,opened=same?[...by('currentActors').children].map(n=>n.open):[];
  currentSettingsProject=p;by('currentStorySettings').hidden=false;by('currentStoryTitle').textContent=p.title;by('currentSeed').textContent=p.seed_ko||'—';
  by('currentPromptVersion').textContent=p.generation_options?.prompt_version==='v1'?'V1 · 기존 프롬프트':'V2 · 새 프롬프트';
  let saved=null;try{saved=JSON.parse(localStorage.getItem(currentDraftKey(p.id))||'null')}catch{}
  const value=saved||{direction:p.direction_ko,place:p.place_ko,characters:p.characters_ko,generation_options:p.generation_options};
  by('currentDirection').value=value.direction||'';by('currentPlace').value=value.place||'';by('currentTranslation').value=value.generation_options?.translation_mode||'full';
  const rows=(value.characters||[]).map(row=>({
   id:row.id,gender:row.gender||'auto',name:row.name||'',personality:row.personality||'',appearance:row.appearance||'',
   references:window.CharacterReferences.references(row.references??p.characters_ko?.find(saved=>saved.id===row.id)?.references)
  }));
  // A file picker returning focus refreshes the project. Keep pending reads and undo intact.
  if(!same||reset||(!changesPending('currentActors')&&JSON.stringify(actors('currentActors'))!==JSON.stringify(rows))){
   clearActors('currentActors');
   for(const [i,row] of rows.entries())actor(row,'currentActors').open=opened[i]||false;
  }
  updateActorCount('currentActors');by('currentSettingsStatus').textContent=saved?'수정 중 · 저장하면 이후 생성에 반영됩니다.':'저장된 설정 · 이후 생성에 사용됩니다.';
 };
 const currentForm=by('currentSettingsForm');
 // Never quote the saved cast while the editor displays different references.
 window.ensureReferenceSettingsSaved=pid=>{
  if(!pid||currentSettingsProject?.id!==pid)return true;
  const pending=changesPending('currentActors');
  const differs=actors('currentActors').some(row=>{
   const stored=currentSettingsProject.characters_ko?.find(actor=>actor.id===row.id);
   return JSON.stringify(row.references)!==JSON.stringify(window.CharacterReferences.references(stored?.references));
  });
  if(!pending&&!differs)return true;
  const message=pending?'참조 이미지를 처리 중입니다. 완료 후 설정을 저장하고 다시 생성해 주세요.':
   '수정한 참조 이미지가 아직 저장되지 않았습니다. 현재 이야기 설정에서 ‘설정 저장’을 누른 뒤 다시 생성해 주세요.';
  by('currentStorySettings').open=true;
  by('currentSettingsStatus').textContent=message;
  window.alert(message);
  currentForm.querySelector('button[type=submit]')?.focus();
  return false;
 };
 function saveCurrentDraft(){if(!currentSettingsProject)return;try{localStorage.setItem(currentDraftKey(currentSettingsProject.id),JSON.stringify(currentSettingsValue()));by('currentSettingsStatus').textContent='수정 중 · 저장하면 이후 생성에 반영됩니다.'}catch{by('currentSettingsStatus').textContent='초안을 보관하지 못했어요. 설정 저장을 눌러 주세요.'}}
 currentForm.addEventListener('input',saveCurrentDraft);currentForm.addEventListener('change',saveCurrentDraft);
 currentForm.onsubmit=async event=>{event.preventDefault();if(!currentSettingsProject||by('currentSettingsFields').disabled)return;if(changesPending('currentActors')){by('currentSettingsStatus').textContent='참조 이미지 저장이 끝나면 다시 시도해 주세요.';return}saveCurrentDraft();await window.ComicMiddle.saveSettings(currentSettingsValue(),'current-settings-'+currentSettingsProject.id);};
 by('resetCurrentSettings').onclick=()=>{if(!currentSettingsProject)return;try{localStorage.removeItem(currentDraftKey(currentSettingsProject.id))}catch{}window.updateCurrentStorySettings(currentSettingsProject,true)};
 function mode(){const auto=by('storyAuto').checked;by('autoFields').hidden=!auto;by('autoFields').querySelectorAll('input').forEach(n=>n.disabled=!auto);by('storyCount').disabled=auto;by('countHint').textContent=auto?'자동 완성은 페이지 목표에 맞춰 첫 컷부터 구성합니다.':'원하는 컷 수를 입력하세요. 많은 컷은 이어서 나눠 만듭니다.';by('storySubmit').textContent=auto?'자동으로 이야기 완성':'첫 이야기 만들기'}
 function draft(){const data={};for(const id of fieldIds)data[id]=by(id).value;data.storyAuto=by('storyAuto').checked;data.storyImages=by('storyImages').checked;data.characters=actors();return data}
 const initialDraft=JSON.stringify(draft());
 function saveDraft(){const data=draft();by('draftStatus').textContent='설정 저장 중…';draftQueue=draftQueue.catch(()=>{}).then(()=>api('/api/workspace/draft','POST',data)).then(()=>{by('draftStatus').textContent='설정이 자동 저장됩니다.'}).catch(()=>{by('draftStatus').textContent='설정을 저장하지 못했습니다. 다시 입력하거나 재시도해 주세요.'});return draftQueue}
 function scheduleDraft(){if(!ready)return;clearTimeout(draftTimer);draftTimer=setTimeout(saveDraft,400)}
 by('resetStory').onclick=()=>{
  if(!ready||by('resetStory').disabled)return;
  const changed=by('storyActors').children.length>0||JSON.stringify(draft())!==initialDraft;
  if(changed&&!confirm('새 이야기 시작에 입력한 내용과 인물, 설정이 초기화됩니다.\n만화 일람에 저장된 작품은 삭제되지 않으며, 현재 만화도 그대로 유지됩니다.\n초기화할까요?'))return;
  clearTimeout(draftTimer);form.reset();
  clearActors('storyActors');deletedActor=null;by('actorUndoBar').hidden=true;actorSerial=0;syncLocks();
  by('addActor').disabled=false;updateActorCount();mode();saveDraft();by('storySeed').focus();
 };
 function brief(){return {seed:by('storySeed').value.trim(),direction:by('storyDirection').value.trim(),place:by('storyPlace').value.trim(),action_hint:by('storyAction').value.trim(),state_change:by('storyState').value.trim(),count:Number(by('storyCount').value),dialogue:by('storyDialogue').value,characters:actors(),generation_options:{translation_mode:by('storyTranslation').value,concise_prompts:true,prompt_version:by('storyPromptVersion').value}}}
 function showError(message){by('storyProgress').hidden=false;by('storyProgress').className='story-progress failed';by('runMessage').textContent=message;by('runTitle').textContent='진행을 확인해 주세요.';by('runPause').hidden=true;by('runResume').hidden=!active;by('runRaw').hidden=!active?.current_job_id}
 let middleBusy=false, workspaceBusy=false, runs=[], projectRequest=0, pollRequest=0;
 function syncLocks(){
  const busy=workspaceBusy||middleBusy;
  by('currentSettingsFields').disabled=busy;by('storySubmit').disabled=busy||changesPending('storyActors');
  by('resetStory').disabled=!ready||busy;by('storyProjects').disabled=busy;
 }
 function lock(value){workspaceBusy=value;window.ComicMiddle?.setBusy(value);syncLocks()}
 function projects(ws){
  const select=by('storyProjects');select.replaceChildren(new Option('저장된 이야기',''));
  for(const p of ws.projects||[])select.add(new Option(p.title||'새 이야기',p.id));
  select.value=projectId;
  runs=[...(ws.starts||[]).map(r=>({...r,type:'starts'})),...(ws.auto||[]).map(r=>({...r,type:'auto'}))]
   .sort((a,b)=>(b.updated||b.created||'').localeCompare(a.updated||a.created||''));
 }
 function detachRun(){
  clearTimeout(timer);++pollRequest;++projectRequest;active=null;
  by('storyProgress').hidden=true;by('runRawText').hidden=true;by('runRawText').textContent='';
 }
 async function loadProject(pid,force=false){
  if(!pid)return;
  const request=++projectRequest;
  let p;
  try{p=await api('/api/story/projects/'+pid)}catch(e){if(request===projectRequest)throw e;return}
  if(request!==projectRequest)return;
  projectId=pid;by('storyProjects').value=pid;
  const revision=pid+':'+p.revision+':'+p.updated;
  if(!force&&loadedRevision===revision)return;
  loadedRevision=revision;window.ComicMiddle.render(p);
 }

 let shownReference='';
 async function poll(){
  if(!active)return;
  clearTimeout(timer);
  const request=++pollRequest;
  try{
   const run=await api('/api/story/'+active.type+'/'+active.id);
   if(request!==pollRequest)return;
   active={...run,type:active.type};
   by('storyProgress').hidden=false;
   const running=['running','queued'].includes(run.status);
   by('storyProgress').className='story-progress'+(['failed','interrupted'].includes(run.status)?' failed':'');
   by('runTitle').textContent=active.type==='starts'?'첫 이야기 · '+(run.progress?.panels||0)+' / '+run.target_panels+'컷':'자동 완성 · '+(run.progress?.pages||0)+' / '+(run.progress?.target_pages||'?')+'페이지';
   by('runMessage').textContent=run.message||run.status;
   by('runPause').hidden=!running;by('runPause').disabled=!!run.pause_requested;
   by('runResume').hidden=running||run.status==='complete';by('runRaw').hidden=!run.current_job_id;
   by('runResume').textContent=run.reference_page_id?'참조 비용 확인 후 진행':'이어서 진행';
   // A newly started story has no project file until the first successful step.
   if(run.project_id){
    try{await loadProject(run.project_id)}
    catch(e){if(run.status==='complete')throw e}
   }
   if(request!==pollRequest)return;
   lock(running);
   if(running)timer=setTimeout(poll,1500);
   else{const ws=await api('/api/workspace');if(request===pollRequest)projects(ws);
    if(request===pollRequest&&run.reference_page_id&&shownReference!==run.id+run.reference_page_id){
     shownReference=run.id+run.reference_page_id;await controlRun('resume');
    }
   }
  }catch(e){
   if(request!==pollRequest)return;
   showError(e.message+' 저장된 결과는 유지됩니다. 이어서 진행으로 다시 확인할 수 있습니다.');lock(false);
  }
 }
 document.addEventListener('middle-busy',e=>{middleBusy=e.detail;syncLocks()});
 document.addEventListener('middle-refresh',e=>{if(e.detail===projectId&&!workspaceBusy)loadProject(e.detail,true).catch(e=>showError(e.message))});
 window.addEventListener('focus',()=>{if(ready&&projectId&&!middleBusy&&!workspaceBusy)loadProject(projectId,true).catch(e=>showError(e.message));});
 form.addEventListener('input',scheduleDraft);form.addEventListener('change',scheduleDraft);by('storyAuto').addEventListener('change',mode);by('addActor').onclick=()=>{actor();scheduleDraft()};
 form.addEventListener('submit',event=>{
  if(changesPending('storyActors')){
   event.preventDefault();event.stopImmediatePropagation();by('draftStatus').textContent='참조 이미지 저장이 끝나면 다시 시도해 주세요.';
  }
 },true);
 form.onsubmit=async e=>{e.preventDefault();if(!ready||workspaceBusy||middleBusy||!form.reportValidity())return;const data=brief(),auto=by('storyAuto').checked;if(!auto&&(!Number.isSafeInteger(data.count)||data.count<1)){showError('시작할 컷 수는 1 이상의 정수로 입력해 주세요.');return}const min=Number(by('storyMin').value),max=Number(by('storyMax').value),pages=Number(by('storyPages').value);if(auto&&(!Number.isInteger(min)||!Number.isInteger(max)||!Number.isInteger(pages)||min<1||max>5||min>max||pages<1||pages>30)){showError('목표 페이지는 1~30, 페이지당 컷 수는 1~5이며 최소가 최대보다 작거나 같아야 합니다.');return}
  const renderImages=auto&&by('storyImages').checked;
  let approval;
  if(renderImages&&data.characters.some(c=>c.references.some(ref=>ref.enabled))){
   approval=await window.ImageCostUI.confirmAutoReferences(data.characters,pages);
   if(!approval)return;
   if(workspaceBusy||middleBusy||changesPending('storyActors'))return;
  }
  lock(true);detachRun();clearTimeout(draftTimer);await saveDraft();
  try{
   const payload=auto?{brief:data,target_pages:pages,min_panels_per_page:min,max_panels_per_page:max,panels_per_page:max,render_images:renderImages,generation_options:data.generation_options}:data;
   if(approval&&approval!==true)payload.reference_approval=approval;
   const result=await api(auto?'/api/story/auto':'/api/story/start','POST',payload);active={id:result.run_id,type:auto?'auto':'starts'};projectId='';loadedRevision='';by('storyOutput').replaceChildren(textNode('p','form-hint','새 이야기를 만들고 있습니다.'));by('runRawText').hidden=true;await poll()
  }catch(error){showError(error.message);lock(false)}
 };
 async function controlRun(action){
  const run=active;
  if(!run||(run.project_id&&projectId&&run.project_id!==projectId))return;
  try{
   let payload={};
   if(action==='resume'&&run.reference_offer&&currentSettingsProject?.id===run.project_id){
    if(!window.ensureReferenceSettingsSaved(run.project_id))return;
    const approval=await window.ImageCostUI.confirmAutoReferences(currentSettingsProject.characters_ko||[],run.progress.target_pages,run.progress.rendered_pages);
    if(!approval||approval===true)return;
    payload.reference_approval=approval;
   }else if(action==='resume'&&run.reference_page_id){
    if(!await window.ImageCostUI.confirm({project_id:run.project_id,page_id:run.reference_page_id,payload}))return;
   }else if(action==='resume'&&run.image_retry_id){
    const job=await api('/api/story/jobs/'+run.image_retry_id);
    payload=await window.ImageCostUI.retryOptions(job,false);if(!payload)return;
   }
   if(active!==run)return;
   await api('/api/story/'+run.type+'/'+run.id+'/'+action,'POST',payload);if(active===run)await poll()
  }
  catch(e){if(active===run)showError(e.message)}
 }
 by('runPause').onclick=()=>controlRun('pause');
 by('runResume').onclick=()=>controlRun('resume');
 by('runRaw').onclick=async()=>{
  const run=active;
  if(!run?.current_job_id)return;
  try{
   const raw=await api('/api/story/jobs/'+run.current_job_id+'/response');
   if(active!==run)return;
   by('runRawText').hidden=false;by('runRawText').textContent=raw.display_text||raw.text||JSON.stringify(raw.result,null,2);
  }catch(e){if(active===run)showError(e.message)}
 };
 by('storyProjects').onchange=async()=>{
  const select=by('storyProjects'),pid=select.value;
  if(!pid||pid===projectId){select.value=projectId;return}
  detachRun();lock(true);
  const request=pollRequest;
  try{
   await loadProject(pid,true);
   if(request!==pollRequest)return;
   active=runs.find(r=>r.project_id===pid)||null;
   if(active)await poll();else lock(false);
   if(projectId===pid)window.ComicMiddle.resume();
  }catch(e){
   if(request!==pollRequest)return;
   select.value=projectId;active=runs.find(r=>r.project_id===projectId)||null;
   showError(e.message);lock(false);
  }
 };
 (async()=>{
  lock(true);
  try{
   const ws=await api('/api/workspace'),saved=ws.draft||{};
   for(const id of fieldIds)if(saved[id]!=null)by(id).value=saved[id];
   if(!by('storyPromptVersion').value)by('storyPromptVersion').value='v2';
   by('storyAuto').checked=!!saved.storyAuto;by('storyImages').checked=!!saved.storyImages;
   for(const value of saved.characters||[])actor(value);
   mode();projects(ws);ready=true;by('draftStatus').textContent='설정이 자동 저장됩니다.';
   const linked=new URLSearchParams(location.search).get('project');
   const selected=ws.projects?.some(p=>p.id===linked)?linked:null;
   active=(selected?runs.find(r=>r.project_id===selected):runs[0])||null;
   if(active)await poll();
   else{await loadProject(selected||ws.projects?.[0]?.id);lock(false)}
   window.ComicMiddle.resume();
  }catch(e){
   showError(e.message);lock(!ready);
   if(!ready)by('draftStatus').textContent='작업실 연결을 확인한 뒤 새로고침해 주세요.';
  }
 })();
})();
