/* Local reference editor shared by the preset library and both cast forms. */
((global) => {
  'use strict';
  const types = {
    character: '캐릭터', character_style: '캐릭터 + 스타일', style: '스타일', outfit: '의상'
  };
  const endpoint = '/api/character-references';
  const limit = 16;
  const validId = id => typeof id === 'string' && /^[a-f0-9]{64}$/.test(id);
  const validProject = id => typeof id === 'string' && /^p[a-f0-9]{12}$/.test(id);
  const duplicate = (rows, row, skip) => rows.some((other, index) =>
    index !== skip && other.id === row.id && other.type === row.type);
  const validStrength = value => Number.isFinite(value) && value >= 0 && value <= 5;
  function references(rows) {
    const result = [];
    for (const row of Array.isArray(rows) ? rows : []) {
      if (!validId(row?.id) || !Object.hasOwn(types, row.type) || duplicate(result, row)) continue;
      const value = {id:row.id, type:row.type, enabled:row.enabled !== false};
      if (validStrength(row.strength) && row.strength !== 1) value.strength = row.strength;
      result.push(value);
    }
    return result;
  }
  function summary(rows) {
    const all = references(rows);
    if (!all.length) return '';
    const active = all.filter(row => row.enabled);
    const count = active.length === all.length ? active.length : active.length + '/' + all.length;
    const labels = [...new Set(active.map(row => types[row.type]))];
    return '참조 ' + count + '장 · ' + (labels.join(', ') || '사용 안 함');
  }
  function versions(projectId, pages) {
    const result = [];
    if (!validProject(projectId)) return result;
    const prefix = '/files/' + projectId + '/';
    for (const [i, page] of (pages || []).entries()) {
      const renders = page.renders || [];
      const add = (src, label) => {
        if (typeof src !== 'string' || !src.startsWith(prefix) ||
            !/^(?:[\w-]+\/)*[\w-]+\.(?:png|webp)$/i.test(src.slice(prefix.length))) return;
        result.push({src, title:(i+1) + '페이지 · ' + label + (src === page.image_url ? ' (선택됨)' : '')});
      };
      if (!renders.some(row => row.image_url === page.image_url)) add(page.image_url, '저장본');
      for (const [j, row] of renders.entries()) {
        if (row.status === 'rendered' && row.verified !== false) add(row.image_url, '버전 ' + (j+1));
      }
    }
    return result;
  }
  const el = (tag, text, cls) => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (cls) item.className = cls;
    return item;
  };
  function button(label, action, cls) {
    const b = el('button', label, cls);
    b.type = 'button'; b.onclick = action;
    return b;
  }
  function selector(label, entries) {
    const node = el('select');
    node.setAttribute('aria-label', label);
    entries.forEach(([value, text]) => node.add(new Option(text, value)));
    return node;
  }
  async function request(url, body) {
    const response = await global.fetch(url, body === undefined ? {cache:'no-store'} : {
      method:'POST', headers:{'Content-Type':'application/json','X-NAIMangaMaker':'1'},
      body:JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '참조 이미지를 처리할 수 없어요.');
    return data;
  }
  async function upload(image) {
    if (image.length + 32 > 12 * 1024 * 1024) throw new Error('9 MiB 미만의 이미지로 다시 시도해 주세요.');
    const {id} = await request(endpoint, {image});
    if (!validId(id)) throw new Error('저장된 이미지 정보를 확인할 수 없어요.');
    return id;
  }
  function readImage(file) {
    return new Promise((resolve, reject) => {
      if (!/^image\/(png|jpeg|webp)$/i.test(file.type)) return reject(new Error('PNG, JPG, WebP 정지 이미지를 선택해 주세요.'));
      if (file.size >= 9 * 1024 * 1024) return reject(new Error('9 MiB 미만의 이미지로 다시 시도해 주세요.'));
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reader.onabort = () => reject(new Error('이미지를 읽을 수 없어요.'));
      reader.readAsDataURL(file);
    });
  }
  function style() {
    if (document.getElementById('nai-reference-style')) return;
    const sheet = el('style'); sheet.id = 'nai-reference-style';
    sheet.textContent = [
      '.nai-refs{display:grid;gap:7px;min-width:0;margin-top:13px;border-top:1px solid var(--line);padding-top:10px;font-size:12px;line-height:1.55;overflow-wrap:anywhere}',
      '.nai-refs [hidden],.nai-refs:empty,.nai-refs :empty:is(div,p),.nai-picker [hidden],#actorUndoBar[hidden]{display:none!important}',
      '.nai-ref-actions,#actorUndoBar{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.nai-refs button,.nai-picker button,#actorUndoBar button{font:inherit;font-weight:600;padding:6px 8px;border:1px solid #cadacf;border-radius:7px;background:white;color:#335947;cursor:pointer;width:auto;margin:0}',
      '.nai-refs button:hover,.nai-picker button:hover,#actorUndoBar button:hover{background:#eef6ef}',
      '.nai-refs button:disabled,.nai-picker button:disabled{opacity:.55;cursor:default}',
      '.nai-refs button.nai-add{width:100%;border-style:dashed;background:#eaf3e8;color:#285b43;padding:9px}',
      '.nai-refs button.nai-remove{color:#95422e;border-color:#e3cfc4}',
      '.nai-refs .nai-ref-row{display:grid;grid-template-columns:54px minmax(0,1fr);gap:6px 8px;align-items:center;background:#fff;border:1px solid var(--line);border-radius:9px;padding:7px}',
      '.nai-refs .nai-ref-row img{width:54px;height:64px;border-radius:5px;object-fit:contain;background:#f4f4ee;grid-row:span 2;font-size:10px}',
      '.nai-refs .nai-ref-row .nai-ref-actions{grid-column:1/-1;justify-content:flex-end}',
      '.nai-refs .nai-ref-row label{display:flex!important;align-items:center;gap:6px;margin:0!important;font-size:12px!important;cursor:pointer}',
      '.nai-refs .nai-ref-row input{width:auto!important;margin:0!important;accent-color:#316a4d}',
      '.nai-refs .nai-strength{grid-column:1/-1;display:grid;grid-template-columns:auto minmax(0,1fr) 65px;gap:7px;align-items:center;margin:3px 0 0}',
      '.nai-refs .nai-strength input{min-width:0;width:100%!important;box-sizing:border-box;font:inherit;border-radius:6px;background:#fff;padding:5px!important}',
      '.nai-refs .nai-strength input[type=range]{cursor:pointer;padding:0!important;height:24px}',
      '.nai-refs .nai-strength input[type=number]{border:1px solid #cadacf;font-variant-numeric:tabular-nums;text-align:right}',
      '.nai-refs .nai-strength input:invalid{border-color:#aa3827}',
      '.nai-refs .nai-ref-row+.nai-ref-row,.nai-refs .nai-ref-row+.nai-drop{margin-top:7px}',
      '.nai-refs .nai-drop button.nai-cancel{color:#91412e;border-color:#e3cfc4}',
      '.nai-refs .nai-ref-row select,.nai-picker select{width:100%;min-width:0;margin:0!important;padding:6px 3px!important;font:inherit!important;border:1px solid var(--line);border-radius:6px;background:#fff}',
      '.nai-refs p,.nai-picker p,#actorUndoBar{font-size:12px;line-height:1.55;margin:0;color:var(--muted)}',
      '.nai-refs p.nai-error,.nai-picker p.nai-error{color:#9d321e}',
      '.nai-refs .nai-drop{padding:8px;border:1px dashed #91b59a;border-radius:8px;display:grid;gap:7px}',
      '.nai-refs.nai-drag{outline:2px solid #509267;outline-offset:3px}',
      '#actorUndoBar{margin-top:8px;overflow-wrap:anywhere}',
      '.nai-picker{margin:auto;padding:18px;max-height:90vh;width:min(490px,92vw);box-sizing:border-box;background:#f9fbf6;border:1px solid #cedbcd;border-radius:13px;color:#24392a;font-size:13px}',
      '.nai-picker::backdrop{background:#17241a73}.nai-picker h3{margin:0 0 10px}',
      '.nai-picker>div{display:grid;gap:10px;min-width:0}.nai-picker .nai-ref-actions{justify-content:flex-end;margin-top:12px}',
      '.nai-picker button.nai-apply{background:#285b43;color:white}.nai-picker .nai-choices{display:grid;grid-template-columns:repeat(auto-fill,minmax(114px,1fr));gap:6px}',
      '.nai-picker .nai-choices img{display:block;width:100%;height:104px;object-fit:contain;margin-bottom:5px}',
      '.nai-picker .nai-crop{position:relative;max-width:100%;width:fit-content;margin:auto;overflow:hidden;touch-action:none;cursor:crosshair;user-select:none}',
      '.nai-picker .nai-crop img{display:block;max-width:100%;max-height:46vh;pointer-events:none}.nai-picker .nai-crop span{position:absolute;border:2px solid #fff;box-shadow:0 0 0 999px #1324198f;pointer-events:none}'
    ].join('\n');
    document.head.appendChild(sheet);
  }

  // The crop selection is relative to the preview. Only the selected pixels are uploaded.
  function cropPreview(src, apply, error) {
    const frame = el('div', undefined, 'nai-crop'), img = el('img'), mark = el('span');
    const clear = button('전체 선택', reset);
    img.alt = '참조로 가져올 생성 결과';
    let start, area;
    function reset() { start = area = null; mark.hidden = true; clear.disabled = true; }
    function point(e) {
      const r = img.getBoundingClientRect();
      const unit = v => Math.min(1, Math.max(0, v));
      return {x:unit((e.clientX-r.left)/r.width), y:unit((e.clientY-r.top)/r.height)};
    }
    frame.onpointerdown = e => {
      if (e.button !== 0 || !img.naturalWidth) return;
      reset(); start = point(e); frame.setPointerCapture(e.pointerId);
    };
    frame.onpointermove = e => {
      if (!start || !frame.hasPointerCapture(e.pointerId)) return;
      const stop = point(e);
      area = {left:Math.min(start.x,stop.x), top:Math.min(start.y,stop.y),
        width:Math.abs(stop.x-start.x), height:Math.abs(stop.y-start.y)};
      for (const key in area) mark.style[key] = area[key]*100 + '%';
      mark.hidden = false; clear.disabled = false;
    };
    frame.onlostpointercapture = () => { start = null; if (area && (!area.width || !area.height)) reset(); };
    reset(); frame.append(img,mark);
    img.onload = () => { if (frame.isConnected) apply.disabled = false; };
    img.onerror = () => { if (frame.isConnected) error('이 이미지 파일을 읽을 수 없어요.'); };
    img.src = src;
    apply.disabled = true;
    return {
      nodes:[el('p','이미지 위를 드래그하면 선택한 부분만 가져옵니다.'), frame, clear],
      data() {
        const {left,top,width,height} = area || {left:0,top:0,width:1,height:1};
        const w = img.naturalWidth, h = img.naturalHeight, canvas = el('canvas');
        canvas.width = Math.round(width*w); canvas.height = Math.round(height*h);
        if (!canvas.width || !canvas.height) throw new Error('가져올 영역을 넓게 선택해 주세요.');
        canvas.getContext('2d').drawImage(img, Math.floor(left*w), Math.floor(top*h),
          canvas.width, canvas.height, 0, 0, canvas.width, canvas.height);
        return canvas.toDataURL('image/png');
      }
    };
  }

  // Both sources are local. A preset picker copies one descriptor and never links two actors.
  function picker(source, projectId, select) {
    const dialog = el('dialog', undefined, 'nai-picker'), body = el('div'), note = el('p');
    const actions = el('div', undefined, 'nai-ref-actions');
    const apply = button('가져오기', null, 'nai-apply');
    const cancel = button('취소', () => dialog.close());
    const presets = source === 'presets';
    const title = presets ? '캐릭터 보관함에서 가져오기' : '생성 결과에서 가져오기';
    dialog.setAttribute('aria-label', title);
    note.setAttribute('role','status'); note.textContent = '목록을 불러오는 중…';
    apply.hidden = presets; apply.disabled = true;
    actions.append(cancel, apply); dialog.append(el('h3',title),body,note,actions);
    document.body.append(dialog);
    dialog.onclose = () => dialog.remove();
    dialog.showModal(); cancel.focus();
    const error = message => { note.textContent = message; note.className = 'nai-error'; };
    const pick = value => { if (select(value)) dialog.close(); };
    async function load() {
      if (presets) {
        const data = await request('/api/characters');
        if (!dialog.open) return;
        const rows = data.characters.filter(row => references(row.references).length);
        note.textContent = rows.length ? '원하는 이미지 한 장을 선택하세요.' : '참조가 저장된 캐릭터가 없습니다.';
        if (!rows.length) return;
        const actor = selector('저장된 캐릭터',rows.map((row,index) => [index,row.name]));
        const grid = el('div', undefined, 'nai-choices');
        actor.onchange = () => {
          grid.replaceChildren();
          for (const ref of references(rows[actor.value].references)) {
            const item = button(types[ref.type] + ' · 강도 ' + (ref.strength ?? 1).toFixed(2) + (ref.enabled ? '' : ' · 꺼짐'), () => pick({ref}));
            const img = el('img'); img.src = endpoint + '/' + ref.id; img.alt = '';
            item.prepend(img); grid.append(item);
          }
        };
        body.append(actor,grid); actor.onchange();
        return;
      }
      const data = await request('/api/library');
      if (!dialog.open) return;
      const projects = data.projects.filter(p => validProject(p.id) && (p.cover_url || p.rendered_count));
      if (!projects.length) { note.textContent = '생성 이미지가 있는 작품이 없습니다.'; return; }
      const project = selector('작품', projects.map(p => [p.id,p.title]));
      if (projects.some(p => p.id === projectId)) project.value = projectId;
      let serial = 0;
      project.onchange = async () => {
        const current = ++serial, id = project.value;
        body.replaceChildren(project); apply.disabled = true; apply.onclick = null;
        note.className = ''; note.textContent = '페이지를 불러오는 중…';
        try {
          const data = await request('/api/story/projects/' + id);
          if (current !== serial || !dialog.open) return;
          const rows = versions(id,data.pages);
          note.textContent = rows.length ? '' : '가져올 수 있는 생성 결과가 없습니다.';
          if (!rows.length) return;
          const page = selector('페이지 및 버전',rows.map((row,index) => [index,row.title]));
          page.onchange = () => {
            note.textContent = '';
            const crop = cropPreview(rows[page.value].src,apply,error);
            body.replaceChildren(project,page,...crop.nodes);
            apply.onclick = () => {
              try { pick({image:crop.data()}); } catch (e) { error(e.message); }
            };
          };
          page.onchange();
        } catch (e) { if (current === serial) error(e.message); }
      };
      await project.onchange();
    }
    load().catch(e => error(e.message));
    return dialog;
  }

  function attach(host, options = {}) {
    style();
    const root = el('section',undefined,'nai-refs'), list = el('div'), hint = el('p');
    const input = el('input'), panel = el('div',undefined,'nai-drop'), undo = el('div',undefined,'nai-ref-actions');
    const status = el('p'), actions = el('div',undefined,'nai-ref-actions');
    const add = button('＋ NAI 참조 이미지', () => sources(null,panel.hidden || target !== null), 'nai-add');
    const save = button('캐릭터 보관함에도 저장', savePreset);
    const file = button('파일 선택', () => { input.value = ''; input.click(); });
    const sourceTitle = el('strong');
    const presets = button('캐릭터 보관함', () => browse('presets'));
    const existing = button('기존 생성 결과', () => browse('projects'));
    const cancel = button('교체 취소',cancelReplacement,'nai-cancel');
    actions.append(file,presets,existing,cancel);
    panel.append(sourceTitle, actions, el('p','이미지 끌어 놓기 또는 붙여넣기 · PNG, JPG, WebP · 장당 9 MiB 미만'));
    root.setAttribute('aria-label','NAI 참조 이미지');
    root.tabIndex = 0;
    input.type = 'file'; input.hidden = true; input.accept = 'image/png,image/jpeg,image/webp';
    status.setAttribute('role','status');
    root.append(add,panel,input,list,undo,hint,save,status);
    host.append(root);
    let rows = references(options.references), removed, target, dialog, preset;
    let epoch = 0, busy = false, destroyed = false;
    const locked = () => destroyed || busy || add.matches(':disabled');
    const report = (message, error = false) => {
      status.textContent = message; status.className = error ? 'nai-error' : '';
    };
    function sources(index, open = true) {
      target = open ? index : null;
      input.multiple = target === null;
      panel.hidden = !open;
      cancel.hidden = target === null;
      if (target === null) add.after(panel);
      else list.querySelectorAll('.nai-ref-row')[target].after(panel);
      sourceTitle.textContent = target === null ? '참조 추가' : (target+1)+'번 이미지 교체';
      add.setAttribute('aria-expanded', String(open));
      add.textContent = !open ? '＋ NAI 참조 이미지' : target === null ? '추가 닫기' : '＋ 다른 참조 추가';
      if (open) { report(''); file.focus(); }
    }
    function cancelReplacement() {
      if (target === null || busy) return;
      const origin = list.querySelectorAll('.nai-replace')[target];
      sources(null,false);
      report('교체를 취소했어요. 기존 이미지와 설정을 유지합니다.');
      origin?.focus();
    }
    function strengthControl(ref, index) {
      const box = el('div',undefined,'nai-strength'), slider = el('input'), number = el('input');
      const title = (index+1)+'번 참조 강도';
      slider.type = 'range'; slider.min = '0'; slider.max = '200'; slider.step = '1';
      slider.setAttribute('aria-label',title+' 슬라이더');
      number.type = 'number'; number.min = '0'; number.max = '5'; number.step = '0.01';
      number.inputMode = 'decimal'; number.setAttribute('aria-label',title);
      // V5 places strength 1 at the midpoint. The number field also accepts fine adjustments above 1.
      function sync() {
        const v = ref.strength ?? 1;
        slider.value = v <= 1 ? v*100 : 100+(v-1)*25;
        slider.setAttribute('aria-valuetext',v.toFixed(2));
        if (document.activeElement !== number) number.value = v.toFixed(2);
      }
      function update(value) {
        if (!validStrength(value)) return;
        ref.strength = value;
        sync(); report(''); updateNotes(); options.onChange?.({continuous:true});
      }
      slider.oninput = () => {
        const n = slider.valueAsNumber;
        update((n <= 100 ? n : 100+(n-100)*4)/100);
      };
      number.oninput = () => { if (number.validity.valid) update(number.valueAsNumber); };
      number.onblur = () => {
        if (!number.validity.valid || !validStrength(number.valueAsNumber))
          report('강도는 0~5 사이로 소수점 두 자리까지 입력해 주세요. 마지막 유효한 값으로 되돌렸어요.',true);
        number.value = (ref.strength ?? 1).toFixed(2);
      };
      number.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); number.blur(); } };
      slider.onchange = number.onchange = () => options.onChange?.();
      sync(); box.append(el('span','강도'),slider,number);
      return box;
    }
    function render() {
      list.replaceChildren(); undo.replaceChildren();
      for (const [index, ref] of rows.entries()) {
        const item = el('div',undefined,'nai-ref-row'), img = el('img');
        img.src = endpoint + '/' + ref.id; img.alt = '참조 ' + (index+1);
        img.onerror = () => { img.alt = '파일 없음'; };
        const label = el('label'), enabled = el('input');
        enabled.type = 'checkbox'; enabled.checked = ref.enabled;
        enabled.onchange = () => { ref.enabled = enabled.checked; changed(); };
        label.append(enabled, (index+1) + '번 사용');
        const type = selector((index+1) + '번 참조 유형', Object.entries(types));
        type.value = ref.type;
        type.onchange = () => {
          if (duplicate(rows,{...ref,type:type.value},index)) {
            type.value = ref.type; return report('이 이미지에 이미 지정한 참조 유형이에요.',true);
          }
          ref.type = type.value; changed();
        };
        const controls = el('div',undefined,'nai-ref-actions');
        controls.append(button('교체', () => target === index ? cancelReplacement() : sources(index),'nai-replace'), button('참조 삭제', () => {
          removed = {index,ref}; rows.splice(index,1);
          changed(); undo.lastChild.focus();
        },'nai-remove'));
        item.append(img,label,type,strengthControl(ref,index),controls); list.append(item);
      }
      if (removed) {
        const {index,ref,replaced} = removed;
        undo.append(el('span',(index+1)+'번 '+types[ref.type]+(replaced?' 참조 교체됨':' 참조 삭제됨')),button('실행 취소', () => {
          if (!replaced && rows.length >= limit) return report('인물당 참조를 16장까지 추가할 수 있어요.',true);
          const original = replaced ? {...rows[index],id:ref.id} : ref;
          if (duplicate(rows,original,replaced ? index : undefined)) return report('같은 그림과 유형이 이미 추가되어 있어요.',true);
          rows.splice(index,replaced ? 1 : 0,original); removed = null; changed('참조를 복원했어요.');
        }));
      }
      updateNotes();
      for (const node of root.querySelectorAll('button, input, select')) node.disabled = busy;
    }
    function updateNotes() {
      const active = rows.filter(row => row.enabled);
      const notes = [];
      if (active.length) notes.push('참조 '+active.length+'장 전송 시 페이지당 +' + active.length*5 + ' Anlas · 생성 전 확인');
      else if (rows.length) notes.push('사용을 끈 참조는 전송되지 않습니다.');
      if (active.some(row => row.strength === 0)) notes.push('강도 0도 전송하면 비용이 듭니다. 제외하려면 사용을 꺼 주세요.');
      if (active.some(row => row.type.includes('style'))) notes.push('스타일은 페이지 전체에 적용될 수 있어요.');
      if (active.some(row => row.type === 'outfit')) notes.push('의상은 V5 전용입니다.');
      if (rows.length && options.actor) notes.push('기본적으로 이 작품에만 저장됩니다.');
      hint.textContent = notes.join(' ');
      save.hidden = !options.actor || (!rows.length && !preset);
    }
    function changed(message = '') {
      sources(null,false); report(message); render(); options.onChange?.();
    }
    function setBusy(value) {
      busy = value;
      for (const node of root.querySelectorAll('button, input, select')) node.disabled = value;
      options.onBusy?.(value);
    }
    // A stale file read or upload must never attach to a newly selected person.
    async function work(message, task) {
      if (locked()) return;
      const token = epoch;
      const current = () => !destroyed && token === epoch;
      setBusy(true); report(message);
      try { await task(current); }
      catch (e) { if (current()) report(e.message || '잠시 후 다시 시도해 주세요.',true); }
      finally { if (current()) setBusy(false); }
    }
    function insert(ref, index) {
      const next = index === null ? ref : {...rows[index],id:ref.id};
      if (duplicate(rows,next,index)) throw new Error('같은 그림과 유형이 이미 있어요. 유형을 바꾼 후 추가해 주세요.');
      if (index === null) rows.push(next);
      else {
        removed = {index,ref:rows[index],replaced:true};
        rows[index] = next;
      }
      changed(index === null ? '참조를 추가했어요.' : '유형과 강도, 사용 설정을 유지하고 이미지를 교체했어요.');
    }
    function importItems(items) {
      if (!items.length || locked()) return false;
      const index = target;
      if (index !== null && items.length !== 1) { report('교체할 이미지를 한 장만 선택해 주세요.',true); return false; }
      if (index === null && rows.length + items.length > limit) {
        report('인물당 참조를 16장까지 추가할 수 있어요.',true); return false;
      }
      work('참조 이미지를 저장하는 중…',async current => {
        const errors = [];
        for (const item of items) {
          try {
            if (item.ref) { insert(item.ref,index); continue; }
            const image = item.image || await readImage(item.file);
            if (!current()) return;
            const id = await upload(image);
            if (!current()) return;
            insert({id,type:'character',enabled:true},index);
          } catch (e) { if (!current()) return; errors.push(e.message); }
        }
        if (errors.length) report((items.length > 1 ? errors.length+'장 실패 · ' : '') + errors[0],true);
      });
      return true;
    }
    function browse(source) {
      if (locked()) return;
      let picked = false;
      const current = dialog = picker(source,options.projectId,value => (picked = importItems([value])));
      current.addEventListener('close',() => {
        if (!picked && dialog === current && !destroyed) cancelReplacement();
      });
    }
    async function savePreset() {
      const {name,gender,personality,appearance} = options.actor();
      if (!name) { report('저장할 캐릭터 이름을 먼저 입력해 주세요.',true); options.nameInput.focus(); return; }
      const update = preset?.name === name && preset.id;
      const message = update ? '보관함의 ‘'+name+'’ 인물 설정과 참조 목록을 지금 입력한 값으로 바꿀까요?' :
        '‘'+name+'’ 인물 설정과 참조 '+rows.length+'장을 보관함에 새 캐릭터로 저장할까요?';
      if (!global.confirm(message)) return;
      await work('캐릭터를 보관함에 저장하는 중…',async current => {
        const data = await request('/api/characters',{
          ...(update ? {id:update} : {}), name,gender,personality,appearance,references:references(rows)
        });
        global.dispatchEvent(new Event('character-library-changed'));
        if (!current()) return;
        preset = data.character; report('보관함에 저장했어요.');
      });
    }
    function set(value) {
      ++epoch; dialog?.close(); removed = preset = null;
      if (busy) setBusy(false);
      rows = references(value); sources(null,false); render(); report('');
    }
    function loadPreset(row) {
      const next = references(row.references);
      if (rows.length && JSON.stringify(next) !== JSON.stringify(rows) &&
          !global.confirm('현재 참조 '+rows.length+'장을 ‘'+row.name+'’의 참조 '+next.length+'장으로 교체할까요?\n취소하면 기존 참조를 유지합니다.')) {
        set(rows); report('기존 참조를 유지했어요.');
      } else set(next);
      preset = row;
      options.onChange?.();
    }
    input.onchange = () => importItems(Array.from(input.files,file => ({file})));
    input.addEventListener('cancel',cancelReplacement);
    root.addEventListener('keydown',e => {
      if (e.key === 'Escape' && target !== null && !busy) {
        e.preventDefault(); e.stopPropagation(); cancelReplacement();
      }
    });
    for (const event of ['input','change']) root.addEventListener(event,e => e.stopPropagation());
    const drag = e => {
      if (!Array.from(e.dataTransfer.types).includes('Files')) return;
      e.preventDefault(); root.classList.toggle('nai-drag',e.type === 'dragover' && !locked());
      if (e.type === 'drop') importItems(Array.from(e.dataTransfer.files,file => ({file})));
    };
    const paste = e => {
      const files = Array.from(e.clipboardData?.files || []).filter(file => file.type.startsWith('image/'));
      if (files.length) { e.preventDefault(); importItems(files.map(file => ({file}))); }
    };
    const surface = options.surface || host;
    for (const type of ['dragover','dragleave','drop']) surface.addEventListener(type,drag);
    surface.addEventListener('paste',paste);
    sources(null,false); render();
    return {
      get:() => references(rows), set, loadPreset, isBusy:() => busy,
      destroy() {
        destroyed = true; ++epoch; dialog?.close();
        for (const type of ['dragover','dragleave','drop']) surface.removeEventListener(type,drag);
        surface.removeEventListener('paste',paste);
        root.remove();
      }
    };
  }
  global.CharacterReferences = {attach, summary, references};
  if (typeof module === 'object' && module.exports) module.exports = {attach,summary,references,versions};
})(typeof window === 'object' ? window : globalThis);
