(function(global){
  'use strict';
  let pending=false;
  const types={character:'캐릭터',character_style:'캐릭터 + 스타일',style:'스타일',outfit:'의상'};
  const unit=5;
  const strengthOf=item=>item.strength??1;
  const validStrength=value=>Number.isFinite(value)&&value>=0&&value<=5&&Math.round(value*100)/100===value;
  // Match AutoBooks.limits. Only this automatic run receives the approved cap.
  async function confirmAutoReferences(characters,pages,completed=0){
    if(pending)return false;
    const enabled=characters.flatMap(c=>c.references||[]).filter(r=>r.enabled!==false);
    const count=new Set(enabled.map(r=>r.id+'/'+r.type)).size;
    if(!count)return true;
    const maxPages=pages+(pages>=15?2:1),perPage=Math.min(16,count);
    const remaining=maxPages-completed;
    if(remaining<=0)return false;
    const approval={max_pages:maxPages,max_anlas:remaining*perPage*unit,unit};
    const reasons=[
      (completed?'완료한 '+completed+'페이지 제외 · 남은 분량':'목표 '+pages+'페이지 ·')+' 최대 '+remaining+'페이지 × 페이지당 최대 '+perPage+'장 × 장당 '+unit+' Anlas',
      '각 페이지에 등장하는 인물의 참조만 보냅니다. 등장하지 않는 인물은 제외하고 같은 그림과 유형은 한 번만 계산합니다.',
      '이번 자동 완성에서만 페이지마다 다시 묻지 않습니다. 기본 생성 비용이 무료일 때만 자동 진행하며, 승인 범위를 넘으면 전송 전에 멈춥니다.',
      '여러 인물이 함께 나오면 참조한 외형이 다른 인물에게도 적용될 수 있습니다.'
    ];
    if(enabled.some(r=>strengthOf(r)===0))reasons.push('강도가 0이어도 참조를 켜 두면 전송 비용이 발생합니다.');
    pending=true;
    try{
      const message='참조 비용 최대 '+approval.max_anlas+' Anlas · 실제로 전송한 만큼만 차감됩니다.';
      return await notice({message,reasons},true,true)?approval:false;
    }
    finally{pending=false;}
  }
  async function quote({project_id,page_id,payload,retry},changes={}){
    const data={image_settings:payload.image_settings,seed:payload.seed,reroll:payload.reroll,
      prompt_overrides:payload.prompt_overrides,source_sha256:payload.source_sha256,...changes};
    if(payload.source_sha256)data.is_studio=true;
    if(payload.inpaint)data.is_inpaint=true;
    if(retry)data.retry_job_id=retry;
    const response=await fetch('/api/story/projects/'+encodeURIComponent(project_id)+'/pages/'+encodeURIComponent(page_id)+'/image-cost',{
      method:'POST',headers:{'Content-Type':'application/json','X-NAIMangaMaker':'1'},body:JSON.stringify(data)});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error||'생성 비용을 확인하지 못했어요.');
    return result;
  }
  async function confirmBatch(requests){
    if(pending)return false;
    for(const {project_id} of requests)if(global.ensureReferenceSettingsSaved?.(project_id)===false)return false;
    pending=true;
    try{
      const quotes=[];
      for(const request of requests){
        const {payload}=request;
        delete payload.anlas_confirmed;delete payload.image_key_id;delete payload.reference_ticket;
        const result=await quote(request);
        if(!result.can_generate){await notice(result,false);return false;}
        quotes.push(result);
      }
      if(quotes.some(q=>q.reference_items)){
        const choices=await referenceNotice(quotes);
        if(!choices)return false;
        for(const [i,q] of quotes.entries()){
          if(!q.reference_items)continue;
          const selected=selections(q,choices[i]);
          const changes=choices[i].map((pick,j)=>{
            if(!pick)return null;
            const item=q.reference_items[j];
            // Merged rows inherit the first strength even if a disabled field contains a draft.
            const active=selected.find(r=>r.id===item.id&&r.type===pick.type);
            return active.strength===strengthOf(item)||active.strength!==pick.strength?pick.type:pick;
          });
          if(changes.some((pick,n)=>pick!==q.reference_items[n].type)){
            const next=await quote(requests[i],{reference_choices:changes,reference_basis:q.reference_basis,seed:q.reference_seed});
            if(!next.can_generate||next.reference_basis!==q.reference_basis||next.base_anlas_status!==q.base_anlas_status||
               next.reference_seed!==q.reference_seed||next.image_key_id!==q.image_key_id||
               next.reference_anlas!==selected.length*(q.reference_unit||unit)||
               !Array.isArray(next.reference_selected)||!matches(next.reference_selected,selected))
              throw new Error('계정 또는 생성 조건이 바뀌었어요. 비용을 다시 확인해 주세요.');
            quotes[i]=next;
          }
          if(!quotes[i].reference_ticket)throw new Error('참조 사용을 확인할 수 없어요. 비용을 다시 확인해 주세요.');
        }
      }else for(const result of quotes){
        if((result.requires_confirmation||result.reference_unavailable)&&!await notice(result,true))return false;
      }
      for(const [i,result] of quotes.entries()){
        const {payload}=requests[i];
        if(result.image_key_id)payload.image_key_id=result.image_key_id;
        if(result.reference_ticket){
          payload.reference_ticket=result.reference_ticket;
          payload.seed=result.reference_seed;
        }else payload.image_settings={...(payload.image_settings||{}),width:result.width,height:result.height,steps:result.steps};
        if(result.requires_confirmation)payload.anlas_confirmed=true;
      }
      return true;
    }finally{pending=false;}
  }
  const confirmGeneration=request=>confirmBatch([request]);
  function selections(q,chosen){
    const selected=new Map();
    chosen.forEach((pick,j)=>{
      if(!pick)return;
      const id=q.reference_items[j].id,key=id+'/'+pick.type;
      if(!selected.has(key))selected.set(key,{id,...pick});
    });
    return [...selected.values()];
  }
  function matches(actual,expected){
    return actual.length===expected.length&&actual.every((item,i)=>item.id===expected[i].id&&
      item.type===expected[i].type&&strengthOf(item)===expected[i].strength);
  }
  function referenceNotice(quotes){
    return new Promise(resolve=>{
      function add(parent,tag,text,style=''){
        const e=document.createElement(tag);e.textContent=text;e.style.cssText=style;parent.append(e);return e;
      }
      const dialog=document.createElement('dialog');
      dialog.style.cssText='max-width:560px;width:calc(100% - 32px);max-height:88vh;padding:22px;border:2px solid #b87724;border-radius:16px;color:#24352f;background:white;font:15px/1.55 system-ui;box-sizing:border-box';
      const title=add(dialog,'h2','','margin:0;font-size:20px');
      add(dialog,'p','유형과 강도(0~5) 변경은 이번 생성에만 적용됩니다. 같은 그림과 유형은 한 페이지에서 한 번만 계산합니다.');
      const choices=quotes.map(q=>(q.reference_items||[]).map(r=>({type:r.type,strength:strengthOf(r)})));
      const summaries=[],warnings=[],controls=quotes.map(()=>[]);
      const list=add(dialog,'div','','max-height:45vh;overflow:auto');
      quotes.forEach((q,i)=>{
        const section=add(list,'section','','padding:10px 0;border-top:1px solid #dedbd0');
        summaries.push(add(section,'strong',''));
        add(section,'div',q.width+' × '+q.height+' px · '+q.steps+' Steps · 기본 비용 '+((q.base_anlas_status||q.anlas_status)==='free'?'0 Anlas':'미확정'));
        for(const reason of q.reasons||[])add(section,'div',reason);
        if(q.reference_unavailable)add(section,'div',q.reference_unavailable);
        (q.reference_items||[]).forEach((item,j)=>{
          const row=add(section,'div','','display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:10px 0');
          const label=add(row,'label','','display:flex;gap:8px;align-items:center;flex:1;min-width:160px;overflow-wrap:anywhere');
          const check=add(label,'input','','width:18px;height:18px;margin:0');check.type='checkbox';check.checked=true;
          const img=add(label,'img','','width:58px;height:62px;object-fit:contain;background:#f6f4ef;border-radius:6px');
          img.src='/api/character-references/'+item.id;img.alt='참조';
          const names=item.actors.map(a=>a.name).join(', ');add(label,'span',names);
          const sel=add(row,'select','','width:auto;max-width:100%;margin:0');sel.ariaLabel=names+' 참조 유형';
          for(const [k,v] of Object.entries(types))add(sel,'option',v).value=k;
          sel.value=item.type;
          const strengthLabel=add(row,'label','강도','display:flex;align-items:center;gap:6px');
          const input=add(strengthLabel,'input','','width:85px;padding:8px;margin:0');
          input.type='number';input.min='0';input.max='5';input.step='0.01';input.value=String(strengthOf(item));
          input.ariaLabel=names+' 참조 강도 (0~5)';
          const hint=add(row,'div','','flex-basis:100%;font-size:13px;color:#8a4715;overflow-wrap:anywhere');
          controls[i].push({input,hint});
          check.onchange=sel.onchange=input.oninput=input.onchange=()=>{
            sel.disabled=!check.checked;
            choices[i][j]=check.checked?{type:sel.value,strength:input.value.trim()===''?NaN:Number(input.value)}:null;
            refresh();
          };
        });
        warnings.push(add(section,'div','','color:#8a4715;white-space:pre-line;font-weight:600'));
      });
      const total=add(dialog,'p','','font-size:16px;font-weight:700;white-space:pre-line');
      const actions=add(dialog,'div','','display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap');
      const cancel=add(actions,'button','취소'),ok=add(actions,'button','','background:#8d4a00;color:white;padding:10px;border:0;border-radius:7px');
      cancel.type=ok.type='button';
      function refresh(){
        let sum=0,unknown=false,invalid=false;
        quotes.forEach((q,i)=>{
          const selected=selections(q,choices[i]),n=selected.length,amount=n*(q.reference_unit||unit);
          sum+=amount;unknown||=(q.base_anlas_status||q.anlas_status)!=='free';
          summaries[i].textContent=(q.page_number||i+1)+'페이지 · 참조 '+n+'장 · +'+amount+' Anlas';
          const notes=[];
          if(n>q.reference_limit){invalid=true;notes.push('참조를 '+q.reference_limit+'장 이하로 줄여 주세요.');}
          const shared=new Map();
          choices[i].forEach((pick,j)=>{
            const item=q.reference_items[j],{input,hint}=controls[i][j];
            const key=pick&&item.id+'/'+pick.type;
            input.disabled=!pick||shared.has(key);
            hint.textContent='';
            if(!pick)return;
            if(shared.has(key)){
              const first=shared.get(key);
              hint.textContent='같은 그림과 유형으로 합쳐져 위쪽 항목의 강도'+(validStrength(first)?' '+first:'')+'를 사용합니다.';
            }else{
              shared.set(key,pick.strength);
              if(!validStrength(pick.strength)){
                invalid=true;hint.textContent='강도는 0~5 사이에서 소수점 둘째 자리까지 입력해 주세요.';
              }else if(item.actors.length>1&&item.actors.some(a=>strengthOf(a)!==strengthOf(item))){
                hint.textContent='같은 참조를 공유합니다. 처음 표시한 강도는 먼저 등장하는 '+item.actors[0].name+'의 설정입니다.';
              }
            }
          });
          if(selected.some(r=>r.strength===0))notes.push('강도 0도 참조 비용이 발생합니다. 제외하려면 사용 체크를 해제하세요.');
          if(n&&(q.visible_actors>1||n>1))notes.push('여러 인물이나 참조가 섞일 수 있어요. 한 장만 보내도 다른 인물의 얼굴·옷·피부색이 달라질 수 있습니다.');
          if(selected.some(r=>r.type==='style'||r.type==='character_style'))notes.push('스타일은 페이지 전체에 영향을 줍니다.');
          if(n>new Set(selected.map(r=>r.id)).size)notes.push('같은 이미지를 다른 유형으로 보내면 각각 차감됩니다.');
          warnings[i].textContent=notes.join('\n');
        });
        title.textContent=sum?'참조 사용으로 Anlas가 추가됩니다':'이번 생성 비용 확인';
        total.textContent='그림 '+quotes.length+'장 · 기본 '+(unknown?'비용 미확정':'0 Anlas')+' · 참조 +'+sum+' Anlas\n총 예상 비용 '+(unknown?'미확정':sum+' Anlas');
        ok.disabled=invalid;
        ok.textContent=unknown?'기본 비용 및 참조 +'+sum+' Anlas 확인 후 생성':sum?sum+' Anlas 사용하고 생성':'참조 없이 생성';
      }
      let done=false;
      function finish(result){if(done)return;done=true;dialog.close();dialog.remove();resolve(result);}
      cancel.onclick=()=>finish(null);ok.onclick=()=>finish(choices);
      dialog.addEventListener('cancel',e=>{e.preventDefault();finish(null);});
      dialog.addEventListener('close',()=>finish(null));
      refresh();document.body.append(dialog);dialog.showModal();cancel.focus();
    });
  }
  function notice(result,allow,auto=false){
    return new Promise(resolve=>{
      const dialog=document.createElement('dialog');
      dialog.style.cssText='max-width:520px;width:calc(100% - 40px);padding:26px;border:2px solid #c27b20;border-radius:16px;color:#253630;background:#fff;font:16px/1.6 system-ui;box-sizing:border-box';
      const heading=document.createElement('h2');heading.textContent=auto?'자동 완성 참조 비용 승인':allow&&result.requires_confirmation?'Anlas를 사용하는 생성입니다':'생성 전에 확인해 주세요';heading.style.marginTop='0';
      const message=document.createElement('p');message.textContent=result.message;
      if(auto)message.style.cssText='font-weight:700;color:#8d4a00';
      dialog.append(heading,message);
      if(!auto){const size=document.createElement('p');size.textContent=result.width+' × '+result.height+' px · Steps '+result.steps;dialog.append(size);}
      for(const reason of result.reasons||[]){const p=document.createElement('p');p.textContent='• '+reason;dialog.append(p);}
      if(result.reference_unavailable){const note=document.createElement('p');note.textContent=result.reference_unavailable;dialog.append(note);}
      if(allow&&result.requires_confirmation){const note=document.createElement('p');note.textContent='정확한 소모량은 현재 확인할 수 없습니다. 계속하면 보유 Anlas가 차감될 수 있습니다.';dialog.append(note);}
      const actions=document.createElement('div');actions.style.cssText='display:flex;gap:12px;justify-content:flex-end;flex-wrap:wrap';
      const cancel=document.createElement('button');cancel.textContent=allow?'취소 · 설정 바꾸기':'닫기';cancel.type='button';cancel.style.padding='12px';
      let completed=false;
      function finish(value){if(completed)return;completed=true;dialog.close();dialog.remove();resolve(value);}
      cancel.addEventListener('click',()=>finish(false));actions.append(cancel);
      if(allow){const proceed=document.createElement('button');proceed.type='button';proceed.textContent=auto?'이번 자동 완성 승인 후 시작':result.requires_confirmation?'Anlas 사용하고 생성':'참조 없이 생성';proceed.style.cssText='padding:12px;background:#8d4a00;color:white;border:0;border-radius:6px';proceed.addEventListener('click',()=>finish(true));actions.append(proceed);}
      dialog.addEventListener('cancel',e=>{e.preventDefault();finish(false);});
      dialog.addEventListener('close',()=>finish(false));
      dialog.append(actions);document.body.append(dialog);dialog.showModal();cancel.focus();
    });
  }
  async function retryOptions(job,restart){
    if(!job.retry_image_settings || (!restart && job.saved_image_response))return {restart};
    const payload={image_settings:job.retry_image_settings};
    if(!await confirmGeneration({project_id:job.project_id,page_id:job.target_id,payload,retry:job.retry_reference_context?job.id:undefined}))return null;
    return {restart,image_key_id:payload.image_key_id,anlas_confirmed:payload.anlas_confirmed===true,
      ...(payload.reference_ticket?{reference_ticket:payload.reference_ticket,reference_seed:payload.seed}:{})};
  }
  global.ImageCostUI={confirm:confirmGeneration,confirmBatch,confirmAutoReferences,retryOptions};
})(window);
