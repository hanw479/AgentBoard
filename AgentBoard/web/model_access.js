'use strict';
// Local host only. Technical details live in an open settings dialog, never in the chat cache.
const modelAccess = (() => {
  const labels={none:'关闭',minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'超高',max:'最高',auto:'自动'};
  const tools={create:'创建任务',claim:'认领任务',resolve:'提交结果'};
  const defaults={steps:8,timeout:120};
  const button=(action,label,extra='')=>`<button type="button" data-action="${action}" ${extra}>${label}</button>`;
  const option=(id,label,selected,disabled=false)=>`<option value="${esc(id)}"
    ${id===selected?'selected':''} ${disabled?'disabled':''}>${esc(label)}</option>`;
  const destination=item=>[item.name,item.model!==item.name?item.model:'',item.destination].filter(Boolean).join(' · ');
  const scenes=item=>item.capabilities.map(key=>key==='structured'?'跑团':'对话、桌游与互动').join(' / ');
  const status=item=>!item.enabled?'已停用':item.available?'可用':'待配置';
  const params=form=>({
    steps:Number(form.elements.steps.value),
    timeout:Number(form.elements.timeout.value),
    ...(form.elements.effort?{effort:form.elements.effort.value}:{})
  });
  function effort(levels,selected) {
    if(!levels.length)return '<p class="accessHint">推理强度由接口决定</p>';
    return `<label>推理强度<select name="effort">${levels.map(key=>option(key,labels[key]||key,selected)).join('')}</select></label>`;
  }
  function controls(values,levels) {
    const steps=Number.isInteger(values.steps)?values.steps:defaults.steps;
    return `<div class="accessEffort">${effort(levels,values.effort)}</div>
      <label for="steps">每轮调用上限 <output id="stepNum" for="steps">${steps}</output></label>
      <input type="range" min="1" max="32" name="steps" id="steps" value="${steps}" style="--pos:${(steps-1)*100/31}%">
      <div class="ticks"><span>1</span><span>32</span></div>
      <label for="timeout">单次调用超时</label>
      <div class="unit"><input id="timeout" name="timeout" type="number" min="10" max="600" required
        value="${esc(values.timeout)}"><span>秒</span></div>`;
  }
  function footer(label='保存',extra='') {
    return `<div class="accessActions">${extra}${button('cancel','取消')}
      <button type="submit" class="accessPrimary">${label}</button></div>`;
  }
  function consent(text) {
    return `<label class="accessConsent"><input name="confirm" type="checkbox" required>
      <span>${text}</span></label>`;
  }
  function affected(item) {
    if(!item?.members.length)return '';
    const names=item.members.map(m=>esc(m.name)+(m.name!==m.id?'（'+esc(m.id)+'）':'')).join('、');
    return `<p class="accessImpact">使用中的角色（${item.members.length}）<br>${names}</p>`;
  }
  let opened=null;

  function open(member,mode,trigger,afterSave) {
    if(opened || !member)return;
    const dialog=opened=document.createElement('dialog');
    dialog.id='accessDialog';
    dialog.setAttribute('aria-labelledby','accessTitle');
    dialog.innerHTML=`<div class="accessHeader">${button('back','返回','hidden')}
      <h2 id="accessTitle" tabindex="-1">角色设置</h2>${button('close',icon('x',20),'aria-label="关闭设置"')}</div>
      <div class="accessContent"><div class="accessBody"></div>
      <div class="accessError" role="alert" hidden></div></div>`;
    document.body.append(dialog);
    const find=selector=>dialog.querySelector(selector);
    const content=find('.accessBody'),alert=find('.accessError'),heading=find('h2');
    let screen=mode,page,version=0,busy=false,changed=false,submit=null;
    const alive=issued=>opened===dialog && dialog.open && version===issued;
    const entry=id=>page.entries.find(e=>e.id===id);
    function title(label,back=false) {
      heading.textContent=label;
      find('[data-action=back]').hidden=!back;
      find('.accessContent').scrollTop=0;
      alert.hidden=true;
      heading.focus({preventScroll:true});
    }
    function error(reason) {
      const message=reason.status===400?reason.message:
        '暂时无法核对结果。请重新载入，确认当前设置后再操作。';
      alert.innerHTML=`<span>${esc(message)}</span>${button('reload','重新载入')}`;
      alert.hidden=false;
      alert.scrollIntoView({block:'nearest'});
    }
    async function close() {
      if(busy || opened!==dialog)return;
      version++;
      dialog.close();
      dialog.remove();
      opened=null;
      if(changed) {
        await refresh(true);
        if(afterSave)await afterSave();
      }
      if(trigger?.isConnected&&!trigger.disabled)trigger.focus({preventScroll:true});
      else if(changed && trigger?.hasAttribute('data-setup') && view==='chat' && agent===member && isRendered())
        document.querySelector('#prompt:not(:disabled)')?.focus({preventScroll:true});
    }
    async function load(next) {
      const issued=++version;
      screen=next;
      submit=null;
      title(next==='catalog'?'模型接口管理':'角色设置',next==='catalog'&&mode!=='catalog');
      content.innerHTML='<p role="status">正在读取设置…</p>';
      try {
        const action={catalog:'catalog',tools:'permissions',binding:'get'}[next];
        const result=await api('model-access',{action,agent:member});
        if(!alive(issued))return;
        if(next!=='catalog' && result.member?.id!==member)throw Error('member');
        page=result;
        if(next==='catalog')catalog();
        else if(next==='tools')permissions();
        else binding();
      } catch(reason) {
        if(!alive(issued))return;
        content.replaceChildren();
        error(reason);
      }
    }
    async function save(command) {
      if(busy||!command)return;
      busy=true;
      const issued=version;
      alert.hidden=true;
      dialog.setAttribute('aria-busy','true');
      content.inert=true;
      try {
        const result=await api('model-access',{agent:member,revision:page.revision,...command});
        if(!result?.saved)throw Error('no acknowledgement');
        changed=true;
      } catch(reason) {
        if(alive(issued))error(reason);
        return;
      } finally {
        busy=false;
        dialog.removeAttribute('aria-busy');
        content.inert=false;
      }
      if(!alive(issued))return;
      if(screen==='binding'||screen==='tools')await close();
      else await load('catalog');
    }
    function permissions() {
      title('任务权限');
      content.innerHTML=`<form><h3>${esc(page.member.name)}</h3>
        <p class="accessHint">成员 ID · ${esc(page.member.id)}<br>仅在私聊中生效，换绑不会改变权限。</p>
        <fieldset><legend>允许这位角色执行</legend>
        ${Object.entries(tools).map(([key,name])=>`<label class="accessConsent">
          <input name="task" type="checkbox" value="${key}" ${page.member.task_tools.includes(key)?'checked':''}>
          ${name}</label>`).join('')}</fieldset>${footer()}</form>`;
      submit=form=>({action:'tools',task_tools:[...form.querySelectorAll('input:checked')].map(el=>el.value)});
    }
    function binding() {
      const role=page.member,original=entry(role.ref);
      title('角色设置');
      content.innerHTML=`<form><div class="accessSubhead"><h3>${esc(role.name)}</h3>${button('manage','管理接口')}</div>
        <p class="accessHint">成员 ID · ${esc(role.id)}<br>当前接入 · ${original?esc(destination(original)):role.ref?'原接入缺失':'待配置'}</p>
        <label for="accessRef">模型接入</label>
        <select id="accessRef" name="ref">
        ${role.ref&&!original?option(role.ref,'原接入缺失',role.ref,true):''}
        ${option('',role.ref?'解除绑定':'待配置',role.ref||'')}
        ${page.entries.map(item=>option(item.id,destination(item)+
          (item.available?'':'（'+status(item)+'）'),role.ref,!item.available)).join('')}</select>
        <div class="accessParams"></div>${footer('保存',button('reset','恢复默认参数'))}</form>`;
      const select=find('#accessRef');
      function render(reset=false) {
        const item=entry(select.value),switching=(select.value||null)!==role.ref;
        const values=reset||switching?item?.defaults:role.params;
        const body=find('.accessParams');
        if(!item?.available) {
          body.innerHTML=select.value||!role.ref?'<p class="accessHint">暂时不可用。可在管理接口中添加或修复接入。</p>':
            consent('确认解除绑定。角色资料和历史记录将保留，重新绑定前暂时无法发言。');
        } else {
          body.innerHTML=`<p class="accessModel">模型 ID　<b>${esc(item.model)}</b></p>
            <p class="accessHint">接收方 · ${esc(item.destination)}${scenes(item)?'<br>支持 '+esc(scenes(item)):''}</p>
            ${controls(values,item.levels)}
            ${switching?consent('我确认后续请求和获准上下文将由 '+esc(destination(item))+' 处理。'+
                (original?.available?'已开始的轮次仍用原接口。':'')):
            '<p class="accessHint">保存后从下一轮开始生效。</p>'}`;
        }
        find('[data-action=reset]').hidden=!item?.available;
        find('[type=submit]').disabled=!item?.available&&!!(select.value||!role.ref);
      }
      select.onchange=()=>render();
      find('[data-action=reset]').onclick=()=>render(true);
      render();
      submit=form=>({action:'bind',ref:select.value||null,params:select.value?params(form):{},
        confirm:!!form.elements.confirm?.checked});
    }

    function catalog() {
      const actions=item=>`<div class="accessRowActions">
        ${button('edit','编辑')}${item.enabled?button('disable','停用'):button('enable','启用')}
        ${button('remove','移除',item.members.length?'disabled':'')}</div>`;
      content.innerHTML=`<div class="accessSubhead"><h3>本机接入 · ${page.entries.length}</h3>
        ${button('create','新增接口',page.sources.length?'class="accessPrimary"':'disabled')}</div>
        <p class="accessHint">${page.sources.length?'只使用本机预先配置的连接。可用状态按本机配置判断，不发起试调用。':
          '尚无可用连接，请先在本机配置连接文件或安装适配器。'}</p>
        ${page.entries.map(item=>`<section class="accessEntry" data-ref="${esc(item.id)}">
          <div class="accessSubhead"><h3>${esc(item.name)}</h3><span>${status(item)}</span></div>
          <p class="accessModel">${esc(item.destination)} · ${esc(item.model)}</p>
          ${affected(item)}${actions(item)}</section>`).join('')}
        ${page.entries.some(item=>item.members.length)?'<p class="accessHint">移除前请先为使用中的角色重新绑定，或在角色设置中解除绑定。</p>':''}`;
    }
    function change(action,item) {
      const label={enable:'启用',disable:'停用',remove:'移除'}[action];
      screen='change';
      title(label+'接口',true);
      content.innerHTML=`<form><h3>${esc(item.name)}</h3>${affected(item)}
        <p>${action==='disable'?'绑定会保留。重新启用或换绑前，使用此接口的角色暂时无法发言。':
        action==='enable'?'这些角色可再次使用此接口。':'仅移除这项接入，本机连接文件保持不变。'}</p>
        ${footer('确认'+label)}</form>`;
      submit=()=>({action,ref:item.id,...(action==='remove'?{}:{confirm:true})});
    }
    function editor(item) {
      screen='edit';
      title(item?'编辑接口':'新增接口',true);
      const inUse=!!item?.members.length;
      content.innerHTML=`<form>${affected(item)}
        <label>接口显示名称<input name="label" required maxlength="100" value="${esc(item?.name||'')}" autocomplete="off"></label>
        <label>本机连接<select name="source" required ${inUse?'disabled':''}>
          ${item&&!page.sources.some(s=>s.id===item.source)?option('','连接暂时不可用','',true):''}
          ${page.sources.map(s=>option(s.id,s.label,item?.source)).join('')}</select></label>
        <div class="accessModelInput"></div>
        <h3>默认调用参数</h3>${controls(item?.defaults||defaults,[])}
        ${inUse?consent('我确认这些角色的后续请求和获准上下文将使用更新后的接口。更换连接前需先为角色换绑。'):''}
        ${footer(item?'保存更改':'添加接口')}</form>`;
      const form=find('form'),select=form.elements.source;
      function sourceChanged(first=false) {
        const source=page.sources.find(s=>s.id===select.value);
        const variants=source?.variants||{},ids=Object.keys(variants);
        const model=first?item?.model||'':'';
        find('.accessModelInput').innerHTML=`<label>模型 ID${ids.length?
          `<select name="model" required>${ids.map(k=>option(k,k,model)).join('')}</select>`:
          `<input name="model" required maxlength="100" value="${esc(model)}" autocomplete="off">`}</label>`;
        const input=form.elements.model;
        function update() {
          const levels=Object.hasOwn(variants,input.value)?variants[input.value]:source?.levels||[];
          find('.accessEffort').innerHTML=effort(levels,item?.defaults.effort);
        }
        if(ids.length)input.onchange=update;
        update();
        find('[type=submit]').disabled=!source;
      }
      select.onchange=()=>sourceChanged();
      sourceChanged(true);
      submit=form=>({action:item?'edit':'create',source:select.value,name:form.elements.label.value.trim(),
        model:form.elements.model.value.trim(),defaults:params(form),
        ...(item?{ref:item.id,confirm:!!form.elements.confirm?.checked}:{})});
    }
    dialog.addEventListener('submit',event=>{
      event.preventDefault();
      if(!busy&&submit)save(submit(event.target));
    });
    dialog.addEventListener('input',event=>{
      const input=event.target;
      if(input.id==='steps') {
        input.style.setProperty('--pos',(input.value-1)*100/31+'%');
        find('#stepNum').textContent=input.value;
      }
    });
    dialog.addEventListener('click',event=>{
      event.stopPropagation();
      if(busy)return;
      const target=event.target.closest('[data-action]'),action=target?.dataset.action;
      if(!action)return;
      const item=entryFor(target);
      if(action==='back'||action==='cancel'&&['edit','change'].includes(screen))
        load(screen==='catalog'?mode:'catalog');
      else if(action==='close'||action==='cancel')close();
      else if(action==='manage')load('catalog');
      else if(action==='reload')load(['binding','tools'].includes(screen)?screen:'catalog');
      else if(action==='create'||action==='edit')editor(item);
      else if(item&&['enable','disable','remove'].includes(action))change(action,item);
    });
    function entryFor(target) {
      const row=target.closest('[data-ref]');
      return row?entry(row.dataset.ref):null;
    }
    dialog.addEventListener('keydown',event=>event.stopPropagation());
    dialog.addEventListener('cancel',event=>{event.preventDefault();close()});
    dialog.showModal();
    load(mode);
  }
  return {open};
})();
