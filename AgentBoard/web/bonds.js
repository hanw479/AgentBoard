"use strict";
// The local owner may curate memories. Group messages and game logs only
// receive a shortcut, never a copy of somebody's observations.
const bondsUI=(()=>{
 const dialog=$('#bondDialog');
 const display=k=>esc(typeof displayName==='function'?displayName(k):roleName(k));
 const names=ids=>ids.map(display).join('、');
 const option=(id,selected)=>`<option value="${esc(id)}" ${selected===id?'selected':''}>${display(id)}</option>`;
 const get=params=>api('bonds?'+new URLSearchParams(params));
 // Only the AP1 server injects its navigation port. An older running server
 // may be serving these same files with its original strict request schema.
 const afterparty=()=>typeof openAfterparty==='function';
 const hasAfterpartyHost=()=>afterparty()||!!document.querySelector?.('script[src="/ap_host.js"]');
 const canOpine=r=>r.kind==='event'&&(r.source==='room'||r.source==='game'&&hasAfterpartyHost());
 const companion=name=>typeof window!=='undefined'&&window.AgentBoardAB6?.has(name);
 let generation=0, historyPage=null, loading=0;
 const filters=new Map();
 const directions={trust:'信任感',cooperation:'合作默契',competition:'竞争倾向'};
 const gameNames={wolf:'狼人杀',beacon:'灯塔接力',millions:'百万美金'};
 const label=r=>r.kind==='event'?'共同经历':display(r.owner)+' 对 '+display(r.peer)+' 的看法';
 function tags(record){
   const selected=Object.entries(directions).filter(([k])=>[1,-1].includes(record.tags?.[k]));
   if(record.kind!=='impression'||!selected.length)return '';
   return `<ul aria-label="本人评价" class="bondTags">${selected.map(([k,name])=>
     `<li>${name}${record.tags[k]===1?'增强':'减弱'}</li>`).join('')}</ul>`;
 }
 function tagFields(){
   if(!hasAfterpartyHost())return '';
   return `<fieldset class="bondTagFields"><legend>评价方向（选填）</legend>${Object.entries(directions).map(([k,name])=>
      `<label>${name}<select name="${k}"><option value="">不评价</option><option value="1">增强</option><option value="-1">减弱</option></select></label>`).join('')}</fieldset>`;
 }
 function readTags(form){
   const tags={};
   for(const k of Object.keys(directions)){
     const value=form.elements[k]?.value;
     if(value)tags[k]=+value;
   }
   return tags;
 }
 function showTags(form,tags){
   for(const k of Object.keys(directions))if(form.elements[k])form.elements[k].value=tags?.[k]??'';
 }
 function marker(m){
   if(!m.id||roomNow()?.invalid_roster||m.witnesses?.length<2)return '';
   const line=state.bond_lines?.[m.id];
   const title=line?.event?'已记下':line?.impressions?'有看法':'记下';
   return `<button type="button" class="bondMark" data-bond-line="${m.id}" data-bond-topic="${m.topic}"
     aria-label="${title}，整理发言 #${m.id} 的共同经历或个人看法" title="整理共同经历或个人看法">${icon(line?.event?'check':'plus',13)}${title}</button>`;
 }
 function gameButton(game,room){
   if(game.status!=='ended'||gameEl.querySelector('[data-bond-game]'))return;
   const members=new Set(game.players.map(p=>p.agent).filter(k=>typeof k==='string'&&k));
   if(members.size<2)return;
   if(game.game_type&&game.game_type!=='wolf'&&!game.ledger?.length)return;
   gameEl.querySelector('.gameFoot')?.insertAdjacentHTML('beforeend',
     `<button type="button" class="bondLaunch" data-bond-game="${room}" data-witness="${esc([...members][0])}">${icon('plus',15)}记下共同经历</button>`);
 }
 function replay({room,round,game_type}){
   if(![room,round].every(n=>Number.isSafeInteger(n)&&n>0))return '原局不可用';
   const name=Object.hasOwn(gameNames,game_type)?gameNames[game_type]:'对局';
   return `<button type="button" data-bond-source="${room}" data-bond-round="${round}"
      data-bond-type="${esc(game_type)}">${name} #${room} · ${game_type==='wolf'?'整局':'第 '+round+' 轮'}${icon('next',14)}</button>`;
 }
 function source(r){
   const o=r.origin;
   if(r.source==='room')return r.author?sourceControl(o.topic,o.line,r.author):'原发言不可用';
   if(r.source==='campaign')return companion('campaign_album')?
     `<button type="button" data-ab6="campaign_album" data-memory="${r.id}" data-rev="${r.rev}">跑团纪念册</button>`:'跑团纪念';
   return replay({...o,game_type:r.game_type});
 }
 function rows(items){
   return items.map(r=>{
     const fact=r.source==='game'&&r.kind==='event';
     return `<article class="bondRow"${historyPage.located?' tabindex="-1" aria-current="true"':''}>
     <div class="bondHead">${icon(r.kind==='event'?'group':'lock',16)}<strong>${label(r)}</strong>
      ${r.early?'<span class="bondEarly">提前结束</span>':''}
      <small>${fact?'已确认的公开结算':r.writer==='agent'?'角色自记':'你记录的'} · v${r.rev} · ${when(r.updated)}</small></div>
     <p>${esc(r.body)}</p>${tags(r)}
     ${r.kind==='event'?`<div class="bondWitnesses">一起经历　${names(r.witnesses)}</div>`:''}
     <div class="bondTools">${source(r)}<span></span>
       ${fact&&afterparty()?`<button type="button" data-bond-album="${r.id}">查看回忆</button>`:''}
       ${canOpine(r)?`<button type="button" data-bond-opine="${r.id}">写看法</button>`:''}
       ${fact&&r.game_type==='beacon'&&companion('pledges')?`<button type="button" data-ab6="pledges" data-memory="${r.id}" data-rev="${r.rev}">再战约定</button>`:''}
       ${!fact&&r.source!=='campaign'?`<button type="button" data-bond-edit="${r.id}">修改</button>`:''}
       <button type="button" data-bond-forget="${r.id}">遗忘</button></div></article>`;
   }).join('');
 }
 function list(){
   if(historyPage.waiting)return '<p class="cardHint" role="status">正在查找记录…</p>';
   const {items,more,peer}=historyPage;
   if(historyPage.located)return rows(items)+'<button type="button" class="bondMore" data-bond-return>返回记录列表</button>';
   return (items.length?rows(items):`<div class="bondEmpty">${icon('history',25)}<strong>${peer?'和这位同伴还没有记录':'还没有关系记忆'}</strong>
     <p>点击群聊发言旁的「记下」，或在结束的桌游中选择一轮公开结算。</p></div>`)+
     (more?'<button type="button" class="bondMore" data-bond-more>查看更早的记录</button>':'');
 }
 function tab(){
   // Keep the chosen companion during automatic refreshes. When the unfiltered
   // page changes re-query the filter instead of mixing pages or members.
   const fresh=JSON.stringify(state.bonds);
   if(!historyPage||historyPage.located||historyPage.agent!==agent||historyPage.fresh!==fresh){
     const selected=filters.get(agent);
     const peer=selected&&Object.hasOwn(state.agents,selected)?selected:'';
     historyPage={...state.bonds,agent,fresh,peer,waiting:!!peer};
     loading++;
     if(peer){
       const old=historyPage;
       queueMicrotask(()=>{if(historyPage===old&&activeTab())load(peer,{restore:true})});
     }
   }
   return `<section class="bondBook"><div class="memoryHead"><b>${display(agent)} 的经历与看法</b>
     <select id="bondPeer" aria-label="按同伴筛选"><option value="">全部同伴</option>${Object.keys(state.agents)
       .filter(k=>k!==agent).map(k=>option(k,historyPage.peer)).join('')}</select></div>
     ${afterparty()?`<div class="bondNav">
       <button type="button" data-bond-tab="relations">${icon('group',17)}关系网络</button>
       <button type="button" data-bond-tab="album">${icon('history',17)}回忆相册</button>
       ${companion('relationship_story')?'<button type="button" data-ab6="relationship_story">双向关系</button>':''}
       ${companion('member_home')?'<button type="button" data-ab6="member_home">成员主页</button>':''}</div>`:''}
     <p class="cardHint">共同经历由在场成员共享。个人看法只给持有者。${hasAfterpartyHost()?'评价方向由你选定。':'当前服务只支持为群聊发言记录文字看法。'}群聊中，全员当时都在场、涉及的同伴也在本群时才会带入。</p>
     <div id="bondList" aria-live="polite">${list()}</div></section>`;
 }
 const activeTab=()=>view==='card'&&isRendered()&&cardSection==='bonds'&&historyPage?.agent===agent&&$('#bondList');
 async function load(peer,{more=false,restore=false}={}){
   if(!activeTab()||more&&historyPage.waiting)return;
   // An automatic filter restore may still be queued when the card opens.
   // Only a user action should supersede a newly requested lookup.
   if(!restore)generation++;
   filters.set(agent,peer);
   if(!more)historyPage={...historyPage,peer,waiting:true,located:false};
   const ticket=++loading,base=historyPage;
   const params={agent};
   if(peer)params.peer=peer;
   if(more)params.before=base.items.at(-1).id;
   const current=()=>ticket===loading&&activeTab()&&historyPage===base;
   const body=$('#bondList');
   body.setAttribute('aria-busy','true');
   if(!more)body.innerHTML=list();
   try{
     const page=await get(params);
     if(!current())return;
     historyPage={...base,...page,peer,waiting:false,items:more?base.items.concat(page.items):page.items};
     $('#bondPeer').value=peer;
     $('#bondList').innerHTML=list();
     if(more)$('#bondList').querySelectorAll('.bondRow')[base.items.length]?.querySelector('button')?.focus({preventScroll:true});
   }catch(err){
     if(!current())return;
     if(!more){
       filters.delete(agent);
       historyPage={...state.bonds,agent,fresh:base.fresh,peer:''};
       $('#bondPeer').value='';
       $('#bondList').innerHTML=list();
     }
     notify(err.message);
   }
   finally{if(ticket===loading&&activeTab())$('#bondList').removeAttribute('aria-busy')}
 }
 function shell(title,content,action,build){
   generation++;
   dialog.innerHTML=`<form autocomplete="off"><div class="bar"><strong id="bondTitle">${title}</strong>
      <button type="button" class="icon" data-bond-close aria-label="关闭">${icon('x')}</button></div>
     ${content}<div role="alert"></div><div class="cardActions">
      <button type="button" data-bond-close>取消</button>
      <button type="submit" class="cta">${action}</button></div></form>`;
   const form=dialog.querySelector('form'),save=form.querySelector('.cta');
   const attempts=new Map();
   dialog.onclose=()=>{if(!dialog.open)dialog.replaceChildren()};
   form.onsubmit=async e=>{
     e.preventDefault();
     if(save.disabled||!dialog.open)return;
     const request=build(form);
     if(!request)return;
     // A timeout may have happened after commit. Only an identical submission
     // in this dialog may reuse its receipt, even after switching peers.
     if(hasAfterpartyHost()){
       const key=JSON.stringify(request);
       if(!attempts.has(key))attempts.set(key,newRequestId());
       request.request_id=attempts.get(key);
     }else delete request.tags;
     const error=form.querySelector('[role=alert]');
     error.textContent='';
     const initial=save.textContent;
     save.textContent='正在提交…';
     save.disabled=true;
     form.inert=true;
     dialog.oncancel=e=>e.preventDefault();
     try{
       await api('bonds',request);
       dialog.close();
       const done=request.action==='forget'?'已遗忘这条记录':request.action==='revise'?'已更新关系记忆':request.kind==='event'?'共同经历已保存':'个人看法已保存';
       notify(done);
       // The changed record can be older than the first page.
       if(historyPage)historyPage.fresh=null;
       await refresh(true);
       if(activeTab())$('#bondPeer')?.focus({preventScroll:true});
     }catch(err){error.textContent=err.message||'提交未确认，请重试'}
     finally{
       save.textContent=initial;
       save.disabled=false;
       form.inert=false;
       if(form.isConnected){
         dialog.oncancel=null;
         if(dialog.open)save.focus();
       }
     }
   };
   dialog.oncancel=null;
   dialog.showModal();
   return form;
 }
 const input=body=>`<label for="bondBody">内容 <small>最多 240 字</small></label>
   <textarea id="bondBody" rows="4" maxlength="240" required>${esc(body)}</textarea>`;
 const shared='这条共同经历由当时在场的所有成员共享。';
 function revise(record,forget){
   const {id,rev,kind,body,witnesses}=record,owner=agent;
   const personal=kind==='impression';
   const audience=personal?'这条看法只属于 '+display(owner)+'。':shared+
     (record.source==='game'?'遗忘后，所有人对这条结算的看法也会一起移除。':'修改或遗忘将同时影响所有人。');
   const content=`<h4>${label(record)}</h4><p>${audience}</p>
     ${kind==='event'?`<div class="bondWitnesses">在场　${names(witnesses)}</div>`:''}
     ${forget?`<blockquote>${esc(body)}</blockquote>${tags(record)}<p>原始发言和对局仍会保留，已发送的内容无法撤回。</p>`:
       input(body)+(personal?tagFields():'')}`;
   const form=shell(forget?'遗忘这条记忆？':'修改关系记忆',content,forget?'确认遗忘':'保存修改',form=>
      forget?{agent:owner,action:'forget',id,rev}:
         {agent:owner,action:'revise',id,rev,body:form.querySelector('textarea').value.trim(),
           ...(personal?{tags:readTags(form)}:{})});
   if(!forget&&personal)showTags(form,record.tags);
 }
 function fromLine(data,holder=''){
   const {author,body,origin,witnesses,records,ref}=data;
   const first=holder||(witnesses.includes(author)?author:witnesses[0]);
   const start=[...body].slice(0,240).join('');
   const event=records.find(r=>r.kind==='event');
   const title=ref?`对局 #${origin.room} · 已确认的公开结算`:
     `群聊 #${origin.topic} · ${author==='我'?'我':display(author)} 的发言`;
   const content=`<div class="bondContext">${title}</div>
     <blockquote>${esc(body)}</blockquote>
     <div class="bondWitnesses">在场　${names(witnesses)}</div>
     <div ${holder?'hidden':''}><label for="bondKind">记录类型</label>
      <select id="bondKind"><option value="event">共同经历</option><option value="impression">个人看法</option></select></div>
     <div class="bondPair" hidden><label>谁的看法<select id="bondOwner" ${holder?'disabled':''}>${witnesses.map(k=>option(k,first)).join('')}</select></label>
       <label>关于谁<select id="bondAbout"></select></label></div>
     <p id="bondAudience"></p>${input(event?.body||start)}
     ${tagFields()}
     <p id="bondExisting" role="status"></p>`;
   let existing;
   const form=shell(holder?'记录个人看法':'记下这次交流',content,'保存',()=>{
     const kind=$('#bondKind').value,owner=kind==='event'?first:$('#bondOwner').value;
     const text=$('#bondBody').value.trim();
     const values={agent:owner,body:text,...(kind==='impression'?{tags:readTags(form)}:{})};
     if(existing)return {...values,action:'revise',id:existing.id,rev:existing.rev};
     return {...values,action:'save',kind,origin,...(ref?{source:'game',ref}:{source:'room'}),
       ...(kind==='impression'?{peer:$('#bondAbout').value}:{})};
   });
   const kind=$('#bondKind'),owner=$('#bondOwner'),peer=$('#bondAbout'),area=$('#bondBody');
   const fields=form.querySelector('.bondTagFields');
   const drafts=new Map(),loaded=new Set([first]);
   const prior=records.find(r=>r.owner===first);
   if(holder||!event&&prior)kind.value='impression';
   let sequence=0;
   let key='';
   async function sync(){
     const request=++sequence;
     const common=kind.value==='event';
     if(key)drafts.set(key,{body:area.value,tags:readTags(form)});
     key=JSON.stringify(common?['event']:[owner.value,peer.value]);
     form.querySelector('.bondPair').hidden=common;
     if(fields)fields.hidden=common;
     showTags(form);
     const save=form.querySelector('.cta'),who=owner.value;
     const error=form.querySelector('[role=alert]');
     error.textContent='';
     if(!common&&!loaded.has(who)){
       // Fetch only the explicitly selected holder's observations. A late
       // response must not populate another member's form.
       save.disabled=true;
       area.disabled=true;
       if(fields)fields.disabled=true;
       area.value='';
       key='';
       $('#bondExisting').textContent='正在核对记录…';
       try{
         const preview=await get({agent:who,...origin});
         if(!dialog.open||!form.isConnected||request!==sequence)return;
         records.push(...preview.records.filter(r=>r.owner===who));
         loaded.add(who);
         key=JSON.stringify([who,peer.value]);
       }catch(err){
         if(dialog.open&&form.isConnected&&request===sequence){
           error.textContent=err.message;
           form.querySelector('#bondExisting').textContent='请重新选择成员。';
         }
         return;
       }
     }
     area.disabled=false;
     if(fields)fields.disabled=false;
     existing=common?event:records.find(r=>r.kind==='impression'&&r.owner===who&&r.peer===peer.value);
     const saved=drafts.get(key)??existing;
     area.value=saved?.body??(common?start:'');
     showTags(form,saved?.tags);
     area.placeholder=common?'用一两句话概括这次经历':'写下具体观察，保持为个人观点';
     $('#bondAudience').textContent=common?shared:'只有持有者会收到这条看法，对方不会自动收到。';
     $('#bondExisting').textContent=existing?(existing.writer==='agent'?'已有角色自记，修改后转为你记录的看法。':'已有记录，修改后会更新原记录。'):
       common&&body.length>start.length?'原发言较长，已预填前 240 字，请整理后保存。':'';
     save.textContent=existing?'保存修改':'保存';
     area.oninput=()=>{
       const same=common||!fields||Object.keys(directions).every(k=>+form.elements[k].value===(existing?.tags?.[k]??0));
       save.disabled=!area.value.trim()||same&&existing?.body===area.value.trim()||[...area.value.trim()].length>240;
     };
     if(fields)fields.onchange=area.oninput;
     area.oninput();
   }
   function syncPeers(){
     const selected=peer.value||(holder&&historyPage?.peer)||prior?.peer;
     peer.innerHTML=witnesses.filter(k=>k!==owner.value).map(k=>option(k,selected)).join('');
     sync();
   }
   owner.onchange=syncPeers;kind.onchange=peer.onchange=sync;syncPeers();
 }
 function fromGame(data){
   const {room,options}=data;
   if(!options.length)return notify('还没有可记录的公开结算');
   const first=options.find(o=>!o.saved)||options[0];
   const content=`<label for="bondRound">对局 #${room} · 公开结算${data.early?' · 提前结束':''}</label>
     <select id="bondRound">${options.map(o=>`<option value="${o.round}" ${o===first?'selected':''}>${data.game_type==='wolf'?'整局结算':'第 '+o.round+' 轮'}${o.saved?' · 已记下':''}</option>`).join('')}</select>
     <blockquote></blockquote><div class="bondWitnesses">同桌　${names(first.witnesses)}</div>
     <p>只保存公开结算，不包含私聊、身份、思考或真人信息。可在角色卡的「关系记忆」里遗忘。</p>`;
   const choice=()=>options.find(o=>o.round===+$('#bondRound').value);
   const form=shell('记下共同经历',content,'保存',()=>{
     const o=choice();
     return {agent:o.witnesses[0],action:'save',kind:'event',source:'game',origin:{room,round:o.round},body:o.body};
   });
   function sync(){
     const o=choice(),b=form.querySelector('.cta');
     form.querySelector('blockquote').textContent=o.body;
     b.disabled=o.saved;b.textContent=o.saved?'已记下':'保存';
   }
   $('#bondRound').onchange=sync;sync();
 }
 async function open(button,params,valid,show){
   const t=++generation;
   button.disabled=true;
   try{
     const data=await get(params);
     if(t===generation&&isRendered()&&!dialog.open&&valid()){
       button.disabled=false;
       button.focus({preventScroll:true});
       show(data);
     }
   }catch(err){if(t===generation&&valid())notify(err.message)}
   finally{button.disabled=false}
 }
 async function navigate(button,openPage,options){
   button.disabled=true;
   try{await openPage(options)}
   catch(err){if(button.isConnected)notify(err.message||'无法打开来源，请刷新后重试')}
   finally{button.disabled=false}
 }
 function matchesPreview(record,data){
   const game=record.source==='game',origin=record.origin;
   const keys=game?['room','round']:['topic','line'];
   if(!keys.every(k=>data.origin?.[k]===origin[k])||!Array.isArray(data.records)||
      !Array.isArray(data.witnesses)||data.witnesses.length!==record.witnesses.length||
      !data.witnesses.every((id,i)=>id===record.witnesses[i]))return false;
   if(game)return data.ref?.memory_id===record.id&&data.ref.rev===record.rev;
   return data.records.some(r=>r.kind==='event'&&r.id===record.id&&r.rev===record.rev);
 }
 async function locate(target){
   const {member,operation,ref}=target??{};
   const {memory_id:id,rev}=ref??{};
   const body=activeTab(),t=++generation;
   if(!body||dialog.open||agent!==member||!Object.hasOwn(state.agents,member)||
      !['show','revise','forget','opine'].includes(operation)||
      !Number.isSafeInteger(id)||id<=0||!Number.isSafeInteger(id+1)||!Number.isSafeInteger(rev)||rev<=0)return false;
   const current=()=>generation===t&&agent===member&&activeTab()===body&&!dialog.open&&
     (!target.current||target.current());
   // A cached page can predate a revision or a deletion in another window.
   // The exclusive cursor makes the requested record the first possible hit.
   let record,preview;
   try{
     const page=await get({agent:member,before:id+1});
     record=page.items[0];
     // Report only the newer version. The host checks the original scope
     // even when another navigation has already taken control of focus.
     if(record?.id===id&&Number.isSafeInteger(record.rev)&&record.rev>rev)target.replaced?.(record.rev);
     if(!current())return false;
     if(record?.id!==id||record.rev!==rev||!Array.isArray(record.witnesses)||!record.witnesses.includes(member)||
        !['game','room','campaign'].includes(record.source))return false;
     if(record.kind==='impression'){
       if(record.owner!==member||operation==='opine')return false;
     }else if(record.kind!=='event'||record.owner||operation==='revise'&&record.source!=='room')return false;
     if(operation==='opine'){
       if(!canOpine(record))return false;
       preview=await get({...record.origin,agent:member});
       if(!current()||!matchesPreview(record,preview))return false;
     }
   }catch(error){
     // A transport failure is not evidence that the card was revoked.
     const status=error?.status;
     if(current()&&(!status||status>=500||status===408||status===429))target.unavailable?.();
     return false;
   }
   loading++;
   historyPage={agent,fresh:historyPage.fresh,peer:'',items:[record],located:true};
   $('#bondPeer').value='';
   body.removeAttribute('aria-busy');
   body.innerHTML=list();
   const row=body.querySelector('.bondRow');
   row.focus({preventScroll:true});
   row.scrollIntoView({block:'center',behavior:'instant'});
   if(operation==='opine')fromLine(preview,member);
   if(operation==='revise'||operation==='forget')revise(record,operation==='forget');
   return true;
 }
 document.addEventListener('change',e=>{
   if(e.target.id==='bondPeer'&&activeTab())load(e.target.value);
 });
 document.addEventListener('click',e=>{
   const b=e.target.closest('button');
   if(!b||b.disabled)return;
   const d=b.dataset;
   if(d.bondClose!==undefined){dialog.close();return}
   if(!isRendered())return;
   if(d.bondLine&&isRoom()&&roomNow()?.id===+d.bondTopic){
     const line=state.items.find(item=>item.id===+d.bondLine);
     if(!line)return;
     const witnesses=line.witnesses??roomMembers();
     if(witnesses.length<2)return;
     const owner=witnesses.includes(line.author)?line.author:witnesses[0];
     const params={agent:owner,topic:+d.bondTopic,line:line.id};
     open(b,params,()=>isRoom()&&roomNow()?.id===params.topic&&state.items.some(m=>m.id===params.line),fromLine);
   }else if(d.bondGame&&view==='games'){
     const room=+d.bondGame;
     if(gameUI.page!=='room'||state.table.room!==room||gameUI.room!==room)return;
     if(afterparty()){
       const game=state.table.game;
       if(game?.status!=='ended')return;
       const type=game.game_type||'wolf';
       const round=type==='wolf'?1:gameUI.ledgerRound||game.ledger.at(-1)?.round;
       navigate(b,openAfterparty,{tab:'album',room,round,game_type:type,preferUnsaved:true});
       return;
     }
     if(hasAfterpartyHost())return notify('散场页面未加载，请刷新后重试。');
     open(b,{agent:d.witness,room},()=>view==='games'&&gameUI.page==='room'&&state.table.room===room&&gameUI.room===room,fromGame);
   }else if(d.bondSource&&view==='card'&&!pending){
     const origin={room:+d.bondSource,round:+d.bondRound,game_type:d.bondType||undefined};
     if(typeof openAfterpartyReplay==='function'){
       navigate(b,openAfterpartyReplay,origin);
       return;
     }
     Object.assign(gameUI,{page:'room',room:origin.room,god:false,roster:false,lastTurn:'',channel:'public'});
     select(agent,chat,'games');
   }else if(activeTab()){
     if(d.bondTab&&afterparty()){
       const {peer}=historyPage;
       navigate(b,openAfterparty,{tab:d.bondTab,agent,...(peer?{peer}:{})});
       return;
     }
     if(historyPage.waiting)return;
     if(d.bondReturn!==undefined){
       $('#bondPeer').focus({preventScroll:true});
       load(filters.get(agent)||'');
       return;
     }
     if(d.bondMore!==undefined){load(historyPage.peer,{more:true});return}
     const page=historyPage;
     const record=page.items.find(r=>r.id===+(d.bondEdit||d.bondForget||d.bondAlbum||d.bondOpine));
     if(!record)return;
     if(d.bondAlbum&&afterparty()){
       navigate(b,openAfterparty,{tab:'album',agent,ref:{memory_id:record.id,rev:record.rev}});
     }else if(d.bondOpine&&canOpine(record)){
       open(b,{agent,...record.origin},()=>activeTab()&&historyPage===page,data=>{
         if(!matchesPreview(record,data)){
           notify('共同经历已变化，请刷新');
           return;
         }
         fromLine(data,page.agent);
       });
     }else if(d.bondEdit||d.bondForget){
       revise(record,!!d.bondForget);
     }
   }
 });
 return {marker,tab,gameButton,replay,locate,hasAfterpartyHost};
})();
