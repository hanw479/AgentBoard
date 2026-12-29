"use strict";
// Loaded only by hosts that support ordered groups. Keep the two-member
// selector in app.js for older services serving updated HTML from disk.
const roomSetup=(()=>{
 const modes={
   round:['轮流发言','按名单顺序交流。所有人接连表示聊完时，讨论提前结束。'],
   free:['自由聊天','达标成员按意愿从高到低发言，@ 点名者达标后优先。'],
   handoff:['邀请接话','发言者可邀请下一位，优先让本轮没说过话的成员加入。'],
   panel:['圆桌讨论','首位提出议题，中间成员追问和补充，末位归纳共识与分歧。'],
   debate:['正反辩论','名单中奇数位是正方，偶数位是反方。话题请写成一个明确的主张。'],
   blind:['独立提案','首轮各自作答，一起公开。之后轮流讨论。暂停或插话会舍弃未公开的提案。']
 };
 const dialog=$('#memberDialog');
 let mode='round', draft=[],editing=false,openedTopic=0,chosen=null,pinned=null,threshold=3.5;
 const levels=[1,1.5,2,2.5,3,3.5,4,4.5];
 const penalty='每发言一次扣 0.5 分。自上次发言起，其他在场成员都说过话，或其他成员共发言 6 条，扣分就清零。';
 const away=id=>roomNow()?.active_members&&!roomNow().active_members.includes(id);
 const rosterState=room=>JSON.stringify([room?.active_members,!!room?.interview?.unavailable]);
 // The default pair becomes explicit as soon as there is a draft. A poll
 // may invalidate the recipients, but must never substitute someone else.
 const roster=()=>(pinned||chosen)?.slice();
 const valid=()=>!(pinned||chosen)||(pinned||chosen).every(k=>roomOptions().includes(k));
 function pinDraft(text){
   if(text){
     pinned??=roomMembers();
   }else if(pinned){
     const changed=!valid()&&!chosen;
     pinned=null;
     if(changed){
       $('#stream').innerHTML=lineup(roomMembers());
       roomUI();showMentions();
     }
   }
 }
 const title=id=>modes[id]?.[0]||modes.round[0];
 const options=()=>Object.keys(modes).filter(k=>k!=='blind'||state.blind);
 const label=(id,i,format)=>{
   const info=roomNow()?.interview;
   if(info?.host===id)return '主持人';
   if(info?.guest===id)return '受访者';
   if(info)return '参与者';
   if(format==='free')return '自由接话';
   if(format==='debate')return i%2?'反方':'正方';
   if(format==='panel')return i===0?'开题':i===draft.length-1?'总结':'讨论';
   return i===0?'首位':'第 '+(i+1)+' 位';
 };
 function interview(room){
   const info=room?.interview;
   if(!info)return '';
   if(info.unavailable)return '<section class="interviewNote" role="status"><strong>采访来源已失效或可见范围已变化</strong><p>已发送的消息仍可查看。请从回忆相册重新选择一局。</p></section>';
   const name=id=>{
     return esc(displayName(id))+(room.active_members&&!room.active_members.includes(id)?'（已退出）':'');
   };
   const roles=[];
   if(info.host)roles.push('主持人　'+name(info.host));
   else if(info.guest||info.question_line)roles.push('房主主持');
   if(info.guest)roles.push('受访者　'+name(info.guest));
   return `<section class="interviewNote" aria-label="赛后聊天来源">
     <div><strong>程序核验的公开结算</strong>
       ${typeof openAfterparty==='function'?`<button type="button" data-interview-topic="${room.id}">返回来源 ${icon('next',15)}</button>`:''}
     </div>
     <p>${esc(info.body)}</p>
     ${roles.length?`<p class="interviewRoles">${roles.map(role=>'<span>'+role+'</span>').join('')}</p>`:''}
     ${info.prompt?`<p class="interviewHint"><b>主持提示</b>　${esc(info.prompt)}</p>`:''}
   </section>`;
 }
 function help(){
   if(mode!=='free')return modes[mode][1];
   return `<label class="freeRule">扣分后意愿高于
     <select id="freeThreshold" aria-label="发言意愿门槛，满分 5 分">${levels.map(v=>
       `<option value="${v}" ${v===threshold?'selected':''}>${v.toFixed(1)}</option>`).join('')}</select>
     分才发言</label><span>${penalty}</span>`;
 }
 function lineup(members){
   const names=members.map(displayName);
   const shown=(names.length>3?names.slice(0,2).join('、')+' 等 '+names.length+' 人':names.join('、'));
   const figures=members.map((id,i)=>`<span class="rosterFigure" style="--place:${i}">${robot(id)}</span>`).join('');
   return `<div class="hero roomHero socialHero">
     ${scene().replace(robot(agent),()=>`<div class="rosterScene" style="--seats:${members.length}">${figures}</div>`)}
     <h1><button type="button" data-pick-room aria-label="选择群聊成员，已选 ${members.length} 位">
       <b title="${esc(names.join('、'))}">${esc(shown)||'选择成员'}</b><span>${icon('plus',15)}选成员</span>
     </button></h1>
     <div class="modeChoices" role="group" aria-label="讨论方式">${options().map(key=>
       `<button type="button" data-room-mode="${key}" aria-pressed="${key===mode}">${title(key)}</button>`).join('')}</div>
     <p class="modeHelp" id="modeHelp">${help()}</p>
     <div class="suggestions">
       <button type="button" data-tip="请各自介绍一下自己，再聊聊最想和大家一起完成的一件事。">${icon('spark',16)}互相认识</button>
       <button type="button" data-tip="我们想做一款适合朋友聚会的桌游，怎么玩才有趣？">${icon('games',16)}设计桌游</button>
       <button type="button" data-auto="yes">${icon('chat',16)}自主开聊</button>
     </div>
   </div>`;
 }
 function showParticipation(room){
   if(!isRoom()||roomNow()!==room||room.id!==state.latest?.id||roomSource)return;
   const n=room.active_members.length, waiting=n<2;
   const t=$('#roomStatus'), progress=room.round_limit?'第 '+room.round_number+'/'+room.round_limit+' 轮':
     room.budget?'已用 '+room.count+'/'+room.budget+' 次':'∞ 第 '+room.round_number+' 轮';
   const end=t.textContent.lastIndexOf(' · ');
   if(end>=0)t.textContent=t.textContent.slice(0,end)+(waiting?'':' · '+progress);
   t.title=t.textContent;
   if(waiting){
     $('#pause').hidden=true;
     $('#prompt').placeholder='输入 @成员名 和消息，发送后邀回…';
     $('#hint').textContent='@ 邀回成员';
     $('#privacy').textContent='至少两人在场才会开始评分，聊天记录会保留。';
   }else{
     $('#budget').title='按在场人数计算每轮的发言机会';
     $('#privacy').innerHTML=$('#privacy').innerHTML.replace(/最多 \d+ 次评分请求/,'最多 '+n+' 次评分请求');
   }
 }
 function sync(){
   const room=roomNow(),members=roomMembers(),n=members.length;
   const active=room?.active_members?.length??n, hasLeft=active<n;
   const roster=$('#roomRoster'), picker=$('#roomMention');
   roster.hidden=!room||!!room.invalid_roster;
   roster.textContent=(hasLeft?active+'/':'')+n+' 人 · '+title(room?.mode);
   roster.setAttribute('aria-label','查看群聊成员，'+(hasLeft?active+' 人在场，'+(n-active)+' 人已退出':roster.textContent));
   picker.hidden=n<=2&&!hasLeft;
   if(!picker.hidden){
     $$('.mention').forEach(b=>b.hidden=true);
     const controls=picker.querySelector('select');
     const list=`<option value="">${hasLeft?'@ 点名 / 邀回':'@ 点名'}</option>`+members.map(id=>
       `<option value="${esc(id)}">${away(id)?'邀回 · ':''}${esc(displayName(id))}</option>`).join('');
     if(controls.dataset.options!==list){
       controls.innerHTML=list;controls.dataset.options=list;
     }
   }
   if(dialog.open&&((room?.id||0)!==openedTopic||!isRoom()))dialog.close();
   if(dialog.open&&!editing&&dialog.dataset.active!==rosterState(room)){
     const id=document.activeElement?.dataset.callMember;
     renderPicker();
     const buttons=[...dialog.querySelectorAll('[data-call-member]')];
     (buttons.find(b=>b.dataset.callMember===id)||dialog.querySelector('[data-dismiss-room]')).focus();
   }
   // The host first renders its standard fixed-roster controls. Apply the
   // server's current round once that synchronous rendering has finished.
   if(room?.interview?.unavailable)queueMicrotask(()=>{
     if(!isRoom()||roomNow()!==room)return;
     $('#pause').hidden=$('#bottom').hidden=$('#roundsBox').hidden=true;
     const status=$('#roomStatus');
     status.textContent=status.title=room.status==='ended'?'来源已失效，无法继续':'来源已失效，请结束话题';
   });
   else if(room?.active_members)queueMicrotask(()=>showParticipation(room));
 }
 function renderPicker(focus){
   const scroll=focus?dialog.querySelector('.seatBody').scrollTop:0;
   const available=roomOptions(), n=draft.length;
   const format=editing?mode:roomNow()?.mode;
   const active=roomNow()?.active_members;
   dialog.dataset.active=rosterState(roomNow());
   const canMention=!roomNow()?.interview?.unavailable&&!$('#bottom').hidden;
   const member=(k,i)=>{
     const name=esc(displayName(k)),id=esc(k),left=!editing&&away(k);
     const move=(by,caption,off)=>`<button type="button" data-shift="${by}" data-seat="${i}" aria-label="${caption}${name}" ${off?'disabled':''}>${icon('next',16)}</button>`;
     return `<li>${avatar(k)}<div><b>${name}</b></div>
       <em class="${left?'away':''}">${left?'已退出':label(k,i,format)}</em>
       ${editing?`<div class="seatMoves">${move(-1,'上移',!i)}${move(1,'下移',i===n-1)}
       <button type="button" data-remove-member="${i}" aria-label="移除${name}">${icon('x',16)}</button></div>`:
       (canMention?`<button type="button" data-call-member="${id}" aria-label="@ ${left?'邀回':'点名'}${name}">@ ${left?'邀回':'点名'}</button>`:'')}</li>`;
   };
   const details=!editing&&format==='free'?' 发言意愿须高于 '+roomNow().threshold+' 分。'+penalty+' 成员可自行退出，发送 @ 消息即可邀回。':'';
   dialog.innerHTML=`<div class="bar"><strong id="memberTitle">${editing?'选择群聊成员':title(format)}</strong>
     <small role="status">${editing?n+' / 6 人':active?active.length+' 人在场':n+' 人'}</small><button type="button" class="icon" data-dismiss-room aria-label="关闭">${icon('x')}</button></div>
     <div class="seatBody"><p>${editing?'选择 2–6 位成员。自由聊天中，已退出的成员可用 @ 邀回。':esc((modes[format]?.[1]||'')+details)}</p>
     ${editing?`<div class="seatPool">${available.map((k,i)=>`<button type="button" data-member-index="${i}" data-member-id="${esc(k)}" aria-pressed="${draft.includes(k)}"
      ${!draft.includes(k)&&n>=6?'disabled':''} title="${esc(displayName(k))}">${avatar(k)}${nameChip(k)}<span>${draft.includes(k)?icon('check',15):icon('plus',15)}</span></button>`).join('')}</div>`:''}
     ${editing?'<h3>'+(format==='free'?'成员顺序':'发言顺序')+'</h3>':''}
     <ol class="seatOrder">${draft.map(member).join('')}</ol></div>
     ${editing?`<div class="cardActions"><small>${n<2?'再选 '+(2-n)+' 位才能开始':n===6?'已选满 6 位':'可用箭头调整顺序'}</small>
       <button type="button" data-dismiss-room>取消</button>
       <button type="button" class="cta" data-use-room ${n<2||n>6?'disabled':''}>确定</button></div>`:''}`;
   if(focus){
     dialog.querySelector('.seatBody').scrollTop=scroll;
     const target=dialog.querySelector(focus+':not(:disabled)')||dialog.querySelector('[data-dismiss-room]');
     target.focus({preventScroll:true});
     target.scrollIntoView({block:'nearest'});
   }
 }
 function open(){
   if(!isRoom()||!isRendered()||pending||controlPending)return;
   editing=!roomNow();
   draft=editing?roomMembers().filter(k=>roomOptions().includes(k)):roomMembers().slice();
   openedTopic=roomNow()?.id||0;
   renderPicker();
   dialog.showModal();
 }
 function activate(){
   if(!editing||pending||controlPending||!isRoom()||!isRendered()||roomNow())return;
   const available=roomOptions();
   if(draft.length<2||draft.length>6||!draft.every(k=>available.includes(k))){
     dialog.close();notify('可选成员已变化，请重新选择');return;
   }
   pair=draft.slice();
   chosen=pair;
   if(pinned)pinned=pair;
   dialog.close();
   $('#stream').innerHTML=lineup(pair);
   roomUI();showMentions();
   $('[data-pick-room]')?.focus({preventScroll:true});
 }
 dialog.addEventListener('click',e=>{
   const b=e.target.closest('button');if(!b||b.disabled)return;
   const d=b.dataset;
   if(d.dismissRoom!==undefined){dialog.close();return}
   if((roomNow()?.id||0)!==openedTopic||!isRoom()||!isRendered())return;
   if(d.callMember){dialog.close();mention(d.callMember);return}
   if(!editing)return;
   if(d.useRoom!==undefined){activate();return}
   if(d.memberIndex!==undefined){
     const id=d.memberId;
     if(!id||roomOptions()[+d.memberIndex]!==id){dialog.close();notify('可选成员已变化，请重新选择');return}
     if(draft.includes(id))draft=draft.filter(k=>k!==id);
     else if(draft.length<6)draft.push(id);
     renderPicker('[data-member-index="'+d.memberIndex+'"]');
   }else if(d.removeMember!==undefined){
     const at=+d.removeMember,id=draft[at];
     draft.splice(at,1);
     renderPicker('[data-member-index="'+roomOptions().indexOf(id)+'"]');
   }else if(d.shift){
     const from=+d.seat,to=from+(+d.shift);
     if(to<0||to>=draft.length)return;
     [draft[from],draft[to]]=[draft[to],draft[from]];
     const move=to===0?1:to===draft.length-1?-1:+d.shift;
     renderPicker('[data-seat="'+to+'"][data-shift="'+move+'"]');
   }
 });
 $('#roomRoster').onclick=open;
 $('#roomMention select').onchange=e=>{
   const id=e.target.value;e.target.value='';
   if(isRoom()&&isRendered()&&id&&roomMembers().includes(id))mention(id);
 };
 $('#stream').addEventListener('change',e=>{
   if(e.target.id!=='freeThreshold'||!isRendered()||!isRoom()||roomNow()||pending)return;
   const next=Number(e.target.value);
   if(levels.includes(next))threshold=next;
 });
 $('#stream').addEventListener('click',e=>{
   const b=e.target.closest('button');
   if(!b||!isRoom()||!isRendered()||pending)return;
   if(b.dataset.interviewTopic){
     const topic=roomNow(),info=topic?.interview;
     if(!info||info.unavailable||String(topic.id)!==b.dataset.interviewTopic||typeof openAfterparty!=='function')return;
     const {ref,room,round,game_type}=info;
     openAfterparty({tab:'album',ref,room,round,game_type});
     return;
   }
   if(roomNow())return;
   if(b.dataset.pickRoom!==undefined){open();return}
   const key=b.dataset.roomMode;
   if(!options().includes(key))return;
   mode=key;
   $$('[data-room-mode]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.roomMode===key)));
   $('#modeHelp').innerHTML=help();
   roomUI();
 });
 return {lineup,interview,sync,valid,roster,pinDraft,config:()=>({members:roomMembers(),mode,...(mode==='free'?{threshold}:{})}),title};
})();
