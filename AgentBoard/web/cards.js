"use strict";
const cardDrafts = new Map();
let cardSection = 'profile', contextMode = 'private';
const cardFields = [
 ['name','角色称呼','希望别人怎样称呼你？'],
 ['role','身份与定位','你是谁？和其他成员是什么关系？'],
 ['personality','性格特征','例如，好奇、有主见，遇到分歧时愿意追问原因。'],
 ['style','表达习惯','例如，先说结论，再举一个具体例子。'],
 ['mission','长期目标','希望持续关注什么、做到什么？'],
 ['limits','行为边界','哪些事需要先确认？哪些事不能做？'],
 ['instructions','补充指令','其他希望角色始终遵守的约定…']
];
const voiceGroups = [['casual','日常闲聊'],['disagree','表达分歧'],['game_loss','谈到输局'],['complex','权衡复杂问题']];
function exampleText(card,key){
 const lines=card.voice_examples?.[key];
 return Array.isArray(lines)?lines.filter(line=>typeof line==='string').join('\n'):'';
}
function optionalProfile(form,base){
 const extra={}, groups={};
 const background=form.querySelector('[data-background]').value;
 if(background!==(base.background||''))extra.background=background;
 let changed=false;
 for(const [key] of voiceGroups){
    const value=form.querySelector(`[data-situation="${key}"]`).value;
    if(value!==exampleText(base,key))changed=true;
    const lines=value.split('\n').filter(line=>line.trim());
    if(lines.length)groups[key]=lines;
 }
 if(changed)extra.voice_examples=groups;
 return extra;
}
const ranges = {trait:'自主设定',private:'私聊常驻',shared:'共享记忆',recall:'私聊按需',self:'私聊自记',group_self:'群聊自记'};
const badges = {user:'你设定的',agent:'角色自记',legacy:'已有笔记'};

function renderCard(stream){
 const draft=cardDrafts.get(agent);
 const old=stream.querySelector('.character');
 const same=old?.dataset.owner===agent && old.dataset.section===cardSection;
 if(same && cardSection==='profile' && draft){
    old.querySelectorAll('[data-agent] .roleName').forEach(el=>{el.textContent=el.title=displayName(el.closest('button').dataset.agent)});
    old.querySelector('.editAvatar').innerHTML=avatarContent();
    old.querySelector('.traitBox').innerHTML=traits();
    return;
 }
 const kept=same?stream.scrollTop:0;
 const ids=Object.keys(state.agents);
 const members=ids.length>3?`<select aria-label="切换角色卡" id="cardMember">${ids.map(k=>
    `<option value="${esc(k)}" ${k===agent?'selected':''}>${esc(displayName(k))}</option>`).join('')}</select>`:
    ids.map(k=>`<button data-agent="${esc(k)}" aria-pressed="${k===agent}">${robot(k)}${nameChip(k)}</button>`).join('');
 const sections=[['profile','个性设定'],['notes','记忆设定'],['preview','提示词预览'],['events','变更记录']];
 if(state.bonds&&typeof bondsUI!=='undefined')sections.splice(2,0,['bonds','关系记忆']);
 stream.innerHTML=`<div class="character" data-owner="${esc(agent)}" data-section="${cardSection}">
    <div class="cardHeader"><button class="editAvatar" aria-label="更换头像" title="更换头像">${avatarContent()}</button><div class="cardName"><strong>${esc(state.card.name)}</strong><small>角色档案</small></div>
    <div class="cardSwitch">${members}</div></div>
    <div class="cardTabs">${sections.map(([k,t])=>`<button data-section="${k}" aria-pressed="${k===cardSection}">${t}${k==='notes'?` <span>${state.items.length}</span>`:''}${k==='profile'&&draft?' •':''}</button>`).join('')}</div>
    ${cardSection==='profile'?profileForm(draft):cardSection==='notes'?memoryList():cardSection==='events'?eventTab():cardSection==='bonds'&&state.bonds&&typeof bondsUI!=='undefined'?bondsUI.tab():promptView()}
 </div>`;
 const form=$('#persona');
 const picker=$('#cardMember');
 if(picker)picker.onchange=()=>select(picker.value,selected[picker.value]||0,'card');
 if(form){
    const owner=agent, base=draft?.base||state.card;
    form.oninput=()=>{
       const values=Object.fromEntries(new FormData(form));
       // Keep the original seven-key request unless the owner edits an optional field.
       const extra=optionalProfile(form,base);
       const dirty=Object.keys(extra).length>0||Object.keys(values).some(k=>values[k]!==base[k]);
       Object.assign(values,extra);
       if(dirty)cardDrafts.set(owner,{values,base});
       else cardDrafts.delete(owner);
       $('#undoProfile').hidden=!dirty;
       $('#saveProfile').disabled=!dirty;
       $('#profileState').textContent=dirty?'未保存':'已保存';
    };
    $('#undoProfile').onclick=()=>{cardDrafts.delete(owner);renderCard(stream)};
    form.onsubmit=async e=>{
       e.preventDefault();
       if(!cardDrafts.has(owner))return;
       const current=cardDrafts.get(owner);
       for(const [key,label] of voiceGroups){
          const lines=current.values.voice_examples?.[key]||[];
          if(lines.length>2||lines.some(line=>Array.from(line).length>60)||
             new Set(lines.map(line=>line.trim().replace(/\s+/g,' '))).size!==lines.length){
             form.querySelector('.cardExtras').open=true;
             form.querySelector(`[data-situation="${key}"]`).focus();
             notify(`${label}最多填写两条不同的例句，每条不超过 60 字`);
             return;
          }
       }
       const save=form.querySelector('#saveProfile');
       save.disabled=true;
       try{
         await api('card',{agent:owner,...current});
         if(cardDrafts.get(owner)===current)cardDrafts.delete(owner);
         notify(current.values.name.trim()+' 的角色卡已保存，下一轮生效');
         await refresh(true);
       }catch(err){notify(err.message)}
       finally{save.disabled=false}
    };
 }
 stream.scrollTop=kept;
}

function memoryOrigin(note){
 const review=note.review_origin;
 if(!review||typeof bondsUI==='undefined')return `<span>${badges[note.writer]}</span><span>${ranges[note.scope]}</span>${noteSource(note)}`;
 return `<span>已采纳的复盘建议</span><span>仅本人自记</span>${bondsUI.replay(review)}`;
}

function profileForm(draft){
 const values=draft?{...draft.base,...draft.values}:state.card;
 const editingExtras=draft&&('voice_examples' in draft.values||'background' in draft.values);
 return `<form id="persona" autocomplete="off">
    <p class="cardHint">称呼、定位、性格和表达习惯会随成员进入各个场景。长期目标、行为边界、补充指令和背景仅用于私聊与个人任务。</p>
    <div class="cardGrid">${cardFields.map(([k,label,tip])=>`<label class="f-${k}">${label}
    ${k==='name'?`<input name="name" required maxlength="300" value="${esc(values.name)}" placeholder="${tip}">`:
      `<textarea name="${k}" maxlength="${k==='instructions'?800:300}" rows="${k==='instructions'?3:2}" placeholder="${tip}">${esc(values[k])}</textarea>`}</label>`).join('')}</div>
    <details class="cardExtras" ${editingExtras?'open':''}>
      <summary>背景与口吻示例 <small>选填</small></summary>
      <div class="cardGrid">
        <label class="f-background">背景设定 · 仅私聊与个人任务<textarea data-background maxlength="300" rows="2">${esc(values.background||'')}</textarea></label>
      </div>
      <p class="cardHint">例句只用来参考说话方式，可能用于公开发言。每组最多两行，每行一句，最多 60 字。留空可清除该组，请勿填写隐私。</p>
      <div class="cardGrid">${voiceGroups.map(([key,label])=>`<label>${label}<textarea data-situation="${key}" rows="2">${esc(exampleText(values,key))}</textarea></label>`).join('')}</div>
    </details>
    <div class="traitBox">${traits()}</div>
    <div class="cardActions"><small id="profileState">${draft?'未保存':'已保存'}</small>
    <button type="button" id="undoProfile" ${draft?'':'hidden'}>撤销更改</button>
    <button class="cta" id="saveProfile" ${draft?'':'disabled'}>${icon('check',16)}保存角色卡</button></div>
 </form>`;
}

function memoryList(){
 const cp=state.checkpoint;
 return `<div class="memoryHead"><b>角色记忆</b><button class="cta" data-add-note>${icon('plus',16)}新增记忆</button></div>
 <p class="cardHint">角色可以记下自己的偏好和经验。自主设定始终加载。私聊、群聊各保留最近 3 条经验常驻，较早的自记可在私聊检索。</p>
 ${cp?.progress?`<details class="checkpoint"><summary>工作断点 · ${esc(cp.progress)}</summary>下一步 · ${esc(cp.next_step)}</details>`:''}
 ${state.items.map((m,i)=>`<div class="memoryItem">
 <div class="memoryTop"><b>${esc(m.key)}</b><button data-edit-note="${i}">编辑</button><button data-delete-note="${i}">删除</button></div>
 <div class="noteBody">${esc(m.body)}</div>
 <div class="noteInfo">${memoryOrigin(m)} · v${m.rev} · ${when(m.updated)}</div>
 </div>`).join('')||'<div class="cardEmpty">还没有记忆，先添加一条希望角色记住的事吧。</div>'}`;
}

function promptView(){
 const p=state.prompts[contextMode];
 return `<div class="memoryHead"><b>已保存的提示词</b><div class="cardSwitch"><button data-context="private" aria-pressed="${contextMode==='private'}">私聊</button><button data-context="group" aria-pressed="${contextMode==='group'}">群聊</button></div></div>
 <p class="cardHint">${cardDrafts.has(agent)?'个性设定有未保存的更改。':''}预览在本机生成，不会发出请求。实际对话还会附上本轮消息和工具说明。</p>
 <div class="promptText">${esc(p.system)}</div>
 <b>随提示词附带的记忆 · ${p.memory.length}</b>
 ${state.bonds?'<p class="cardHint">运行时还会按在场成员带入最多 3 条共同经历和 3 条本人的看法，可在「关系记忆」中查看。</p>':''}
 <p class="cardHint">${contextMode==='private'?'另按本轮话题检索最多 3 条相关笔记。':'使用允许群聊使用的记忆、自主设定和近期群聊自记。定期反思会另附较早的群聊经验。'}</p>
 ${p.memory.map(m=>`<div class="memoryItem"><b>${esc(m.key)}</b><div class="noteBody">${esc(m.body)}</div><div class="noteInfo">${badges[m.writer]} · ${noteSource(m)} · v${m.rev}</div></div>`).join('')}`;
}

function memoryAudience(scope){
 if(scope==='shared'){
   const games=typeof bondsUI!=='undefined'&&bondsUI.hasAfterpartyHost()?'后续单机桌游、跑团和赛后采访也可能使用这条记忆。':'';
   return '私聊和不同群聊都能引用内容和来源，不限于原来的在场成员。'+games;
 }
 return scope==='recall'?'仅在私聊中按需检索。':'仅在该成员的私聊中常驻。';
}

function openMemory(m={},deleting=false){
 const dialog=$('#memoryDialog'),owner=agent;
 const title=deleting?'删除记忆':m.rev?'编辑记忆':'新增记忆';
 const scopes=['private','shared','recall'];
 const scope=scopes.includes(m.scope)?m.scope:'private';
 dialog.innerHTML=`<form autocomplete="off">
 <div class="bar">${title} · ${esc(typeof displayName==='function'?displayName(owner):roleName(owner))}<button type="button" class="icon" aria-label="关闭">${icon('x')}</button></div>
 ${deleting?`<p>确定删除「${esc(m.key)}」？删除后不会再加载这条记忆，已有对话记录仍会保留。</p>`:`
 <label>记忆标题<input name="key" placeholder="例如，讨论习惯" required maxlength="48" value="${esc(m.key)}" ${m.rev?'readonly':''}></label>
 <label>记忆内容<textarea name="body" rows="4" maxlength="240" required placeholder="写下你希望角色长期记住的事…">${esc(m.body)}</textarea></label>
 <label>来源（选填）<input name="source" maxlength="100" value="${esc(m.source)}" placeholder="用户设定"></label>
 <label>使用范围<select name="scope" aria-describedby="memoryAudience">${scopes.map(k=>`<option value="${k}" ${scope===k?'selected':''}>${ranges[k]}</option>`).join('')}</select></label>
 <p class="cardHint" id="memoryAudience" role="status">${memoryAudience(scope)}</p>
 <p class="cardHint">常驻记忆最多 12 条。${m.rev&&m.writer!=='user'?'保存后将转为你的设定。':''}</p>`}
 <div role="alert"></div><div class="cardActions"><button type="button">取消</button><button class="cta ${deleting?'danger':''}">${deleting?'确认删除':'保存记忆'}</button></div>
 </form>`;
 dialog.querySelectorAll('[type="button"]').forEach(b=>b.onclick=()=>dialog.close());
 if(!deleting){
   const control=dialog.querySelector('[name=scope]');
   control.onchange=()=>{dialog.querySelector('#memoryAudience').textContent=memoryAudience(control.value)};
 }
 dialog.querySelector('form').onsubmit=async e=>{
   e.preventDefault();
   const save=dialog.querySelector('.cta');
   save.disabled=true;
   try{
      await api('memory',{agent:owner,rev:m.rev||0,key:m.key,action:deleting?'delete':'save',...Object.fromEntries(new FormData(e.target))});
      dialog.close();notify(deleting?'已删除记忆':'记忆已保存');await refresh(true);
   }catch(err){dialog.querySelector('[role=alert]').textContent=err.message}
   finally{save.disabled=false}
 };
 dialog.showModal();
}
$('#stream').addEventListener('click',e=>{
 const el=e.target.closest('button');
 if(!el||view!=='card'||el.closest('.character')?.dataset.owner!==agent)return;
 const d=el.dataset;
 if(el.classList.contains('editAvatar'))editAvatar();
 if(d.section){
   cardSection=d.section;
   renderCard($('#stream'));
   $('.cardTabs [aria-pressed=true]')?.focus({preventScroll:true});
 }
 if(d.context){contextMode=d.context;renderCard($('#stream'))}
 if(d.addNote!==undefined)openMemory();
 if(d.editNote!==undefined)openMemory(state.items[d.editNote]);
 if(d.deleteNote!==undefined)openMemory(state.items[d.deleteNote],true);
});
