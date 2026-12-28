"use strict";
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const icons={
 games:'M8 6h8c4 0 5 4 6 11 .3 3-2 4-4 2l-3-3H9l-3 3c-2 2-4.3 1-4-2C3 10 4 6 8 6ZM6 11h4M8 9v4M16 12h.1M18 10h.1', 
 card:'M4 4h16q2 0 2 2v12q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM6 16a3 3 0 0 1 6 0M7 10a2 2 0 1 0 4 0a2 2 0 1 0-4 0M15 9h4M15 13h3',
 group:'M2 20v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2M5 7a4 4 0 1 0 8 0a4 4 0 1 0-8 0M16 4a3.5 3.5 0 0 1 0 7m2 2a5 5 0 0 1 4 5v2',
 chat:'M21 11a9 9 0 0 1-12 8.5L3 21l1.5-5.5A9 9 0 1 1 21 11Z M8 11h.1m3.9 0h.1m3.9 0h.1',
 board:'M5 3h14q2 0 2 2v11l-5 5H5q-2 0-2-2V5q0-2 2-2Z M16 21v-5h5 M8 8h8M8 12h5',
 task:'M8 5H5q-1 0-1 2v12q0 2 2 2h12q2 0 2-2V7q0-2-2-2h-2 M8 3h8v4H8z M8 14l3 3 5-6',
 database:'M4 6a8 3 0 1 0 16 0a8 3 0 1 0-16 0 M4 6v12a8 3 0 0 0 16 0V6 M4 12a8 3 0 0 0 16 0',
 moon:'M20 15a9 9 0 0 1-11-12 9.4 9.4 0 1 0 11 12Z',
 sun:'M7 12a5 5 0 1 0 10 0a5 5 0 1 0-10 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
 sliders:'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0 M13 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
 reset:'M4 10a8 8 0 1 1 2 8 M4 4v6h6',
 panel:'M4 4h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V5q0-1 1-1ZM15 4v16',
 plus:'M12 4v16M4 12h16',x:'M6 6l12 12M18 6 6 18',search:'M3 10a7 7 0 1 0 14 0a7 7 0 1 0-14 0M15 15l6 6',
 check:'M4 12l5 5L20 6',send:'M12 20V4m-7 7 7-7 7 7',help:'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0 M9 9a3 3 0 1 1 4 3q-1 .5-1 2m0 3h.1',
 download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',menu:'M4 6h16M4 12h16M4 18h16',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 15v2',
 spark:'M12 3l2.3 6.7L21 12l-6.7 2.3L12 21l-2.3-6.7L3 12l6.7-2.3Z M4 2v4M2 4h4',
 history:'M4 9a9 9 0 1 1 1 8M4 4v5h5M12 7v6l4 2',down:'M6 9l6 6 6-6',next:'M9 6l6 6-6 6'
};
const icon=(name,n=18)=>`<svg width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
$$('[data-i]').forEach(el=>el.innerHTML=icon(el.dataset.i,el.id==='send'?22:18));
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const orangeAvatar=id=>state?.agents?.[id]?.accent==='orange'||(!state?.agents?.[id]?.accent&&Object.keys(state?.agents||{})[1]===id);
function robot(id){
 const version=state?.agents?.[id]?.avatar;
 const portrait=state?.agents?.[id]?.portrait;
 const src=version?`/api/avatar?agent=${encodeURIComponent(id)}&v=${encodeURIComponent(version)}`:portrait;
 const orange=orangeAvatar(id);
 if(!src)return defaultRobot(orange);
 return `<img class="mascot portrait${src.startsWith('/crew/')?' crew':''}" src="${esc(src)}" data-robot="${orange?'orange':'purple'}" alt="">`;
}
// Capture non-bubbling image errors on every workbench surface. Fall back
// directly to the built-in vector so a failed portrait never triggers a retry.
document.addEventListener('error',event=>{
 const image=event.target;
 if(image.matches?.('img.mascot.portrait[data-robot]'))image.outerHTML=defaultRobot(image.dataset.robot==='orange');
},true);
function defaultRobot(orange){
 const [outline,base,shade,light,eye]=orange?['#833d32','#ffad4d','#ed7440','#ffdc89','#ffcf75']:['#382586','#9375ff','#6242d2','#c1aeff','#8df0ff'];
 return `<svg class="mascot" viewBox="0 0 34 31" shape-rendering="crispEdges" aria-hidden="true">
 <path fill="${outline}" d="M15 0h4v1h1v3h-2v2h8v1h2v2h1v3h2v1h1v6h-2v1h-2v2h-4v1h2v2h1v3h-4v-2h-1v3h-2v1h-6v-1h-2v-3h-1v2H7v-3h1v-2h2v-1H6v-2H4v-1H2v-6h1v-1h2V9h1V7h2V6h8V4h-2V1h1Z"/>
 <path fill="${shade}" d="M8 7h18v1h1v2h1v9h-1v2H7v-2H6v-9h1V8h1ZM3 14h2v4H3zm26 0h2v4h-2ZM9 24h2v2H9zm14 0h2v2h-2ZM13 22h8v6h-8Z"/>
 <path fill="${base}" d="M8 7h17v1h2v11h-2v1H8v-1H6V10h1V8h1ZM15 1h4v2h-4zM13 22h7v5h-7zM9 24h2v1H9zm14 0h2v1h-2Z"/>
 <path fill="${light}" d="M8 7h17v1H8zm-1 1h2v1H7zm-1 2h1v6H6zm9-9h2v1h-2zm-2 21h6v1h-6z"/>
 <path fill="${outline}" d="M10 10h14v1h2v7h-2v1H10v-1H8v-7h2Z"/>
 <path fill="#211948" d="M10 11h14v1h1v5h-1v1H10v-1H9v-5h1Z"/>
 <path fill="${eye}" d="M12 13h2v3h-2zm8 0h2v3h-2zm-5 3h1v1h-1zm3 0h1v1h-1zm-2 1h2v1h-2zm0 7h2v1h-2Z"/>
 <path fill="#fff" d="M12 13h2v1h-2zm8 0h2v1h-2zm-5-12h1v1h-1Z"/>
 <path fill="#ff99c8" d="M10 16h2v1h-2zm12 0h2v1h-2Z"/></svg>`;
}
const avatar=id=>`<div class="avatar ${orangeAvatar(id)?'orange':''}">${robot(id)}</div>`;
function scene(){
 let art='';
 const rect=(x,y,w,h,color)=>art+=`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${color}"/>`;
 for(let i=0;i<2;i++){
   art+=`<g transform="${i?'translate(180 0) scale(-1 1)':'translate(0 0)'}">`;
   for(let layer=0;layer<3;layer++){
     for(let x=0;x<90;x+=2){
       const y=Math.round(47+layer*4 - Math.max(0,1-x/83)*(13+5*Math.sin(x*.18+i+layer*2)+3*Math.sin(x*.34+layer)));
       rect(x,y,2,58-y,['#efebff','#e2dcff','#d1c8fb'][layer]);
     }
   }
   for(const [x,y,h] of [[15,47,15],[22,48,10],[33,50,7],[44,52,10],[50,52,6],[62,54,4]]){
     let pos=x+i*4; rect(pos,y-h,1,h,'#b5a6f9');
     for(let j=1;j<h-1;j++){let r=Math.ceil(j*.28)-(j%4===0?1:0);rect(pos-r,y-h+j,2*r+1,1,'#c0b3fb')}
   }
   for(const [x,y] of [[26,18+i*4],[52,30-i*3],[62,9+i*3]]){
     rect(x,y,16,2,'#e9e3ff');rect(x+3,y-2,10,2,'#e9e3ff');rect(x+6,y-4,5,2,'#e9e3ff')
   }
   for(let j=0;j<15;j++)rect(5+(j*27)%68,44+(j*7)%12,3+j%4,1,'#f5f2ff');
   art+='</g>';
 }
 for(const [x,y,col] of [[61,24,'#aa8dff'],[121,15,'#ffc662'],[113,33,'#a487ff'],[46,33,'#ffc566'],[136,29,'#b49afe'],[74,10,'#ffca6c']]){
   rect(x-2,y,5,1,col);rect(x,y-2,1,5,col);rect(x-1,y-1,3,3,col)
 }
 return `<div class="landscape"><svg class="scenery" viewBox="0 0 180 58" aria-hidden="true">
 <defs><linearGradient id="sides"><stop stop-color="white" stop-opacity="0"/><stop offset=".18" stop-color="white"/><stop offset=".82" stop-color="white"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient>
 <linearGradient id="fade" x2="0" y2="1"><stop offset=".65" stop-color="white"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient>
 <mask id="outer"><rect width="180" height="58" fill="url(#sides)"/></mask><mask id="lower"><rect width="180" height="58" fill="url(#fade)"/></mask></defs>
 <g mask="url(#outer)"><g mask="url(#lower)" shape-rendering="crispEdges">${art}</g></g>
 <ellipse cx="90" cy="49" rx="11" ry="1.5" fill="#ac92f8" opacity=".38"/></svg>${robot(agent)}</div>`;
}
let agent="",chat=0,view=location.hash==="#games"?"games":location.hash==="#card"?"card":"room",state,activeLevel,version=0,stamp='',timer,pending=false,loaded='';
const drafts=Object.create(null), inputs=Object.create(null),selected=Object.create(null),titles={chat:"新对话",board:"公共留言板",tasks:"项目任务",card:"角色卡"};
let topic=0,blank=false,controlPending=false,roomSource=null;
const isRoom=()=>view==='room';
// Route by immutable IDs. Only presentation follows the currently saved card.
const roleName=id=>state?.agents?.[id]?.name||id||'';
const nameChip=id=>`<span class="roleName" title="${esc(roleName(id))}">${esc(roleName(id))}</span>`;
const decidingSpeaker=r=>r?.mode==='free'&&!r.scheduled;
function mention(id){
 if(!isRoom()||!isRendered()||!roomMembers().includes(id))return;
 const p=$('#prompt');
 const ids=roomMembers().slice().sort((a,b)=>b.length-a.length);
 const old=ids.find(k=>p.value.startsWith('@'+k+' '));
 p.value='@'+id+' '+(old?p.value.slice(old.length+2):p.value);
 p.focus();resize();
}
const fieldKey=()=>JSON.stringify(isRoom()?['room',blank?'new':topic]:[view,agent,chat]);
const runningFor=id=>Object.hasOwn(state.running,id)?state.running[id]:undefined;
const roomNow=()=>blank?null:state.room;
let pair=[];
function roomOptions(){
 const enabled=Object.keys(state.agents).filter(k=>state.agents[k].enabled);
 return state.pairing?enabled:enabled.slice(0,2);
}
function roomMembers(){
 if(roomNow())return roomNow().members||roomOptions().slice(0,2);
 const available=roomOptions();
 const chosen=[...new Set(pair.filter(k=>available.includes(k)))];
 const seats=state.multi?Math.max(2,Math.min(6,chosen.length)):2;
 return [...new Set([...chosen,...available])].slice(0,seats);
}
function roomPair(){
 const names=roomMembers();
 const available=roomOptions();
 if(names.length!==2)return '请先启用两位成员';
 if(available.length===2)return names.map(k=>esc(roleName(k))).join(' <span>×</span> ');
 return names.map((id,i)=>`<label class="partner"><select data-partner="${i}" aria-label="${i?'第二位群聊成员':'首位群聊成员'}">
    ${available.map(k=>`<option value="${esc(k)}" ${k===id?'selected':''}>${esc(roleName(k))} · ${esc(k)}</option>`).join('')}
   </select>${esc(roleName(id))}${icon('down',17)}</label>`).join(' <span>×</span> ');
}
document.addEventListener('change',e=>{
 const pos=e.target.dataset?.partner;
 if(pos===undefined||!isRoom()||roomNow()||pending)return;
 pair=roomMembers();
 const index=+pos,other=1-index;
 if(pair[other]===e.target.value)pair[other]=pair[index];
 pair[index]=e.target.value;
 $('#stream').innerHTML=roomIntro();
 showMentions();
 $('[data-partner="'+pos+'"]')?.focus({preventScroll:true});
});
function showMentions(){
 const members=isRoom()?roomMembers():[];
 $$('.mention').forEach((b,i)=>{
   b.hidden=!members[i]||members.length>2;
   b.dataset.at=members[i]||'';
   const id=members[i], name=roleName(id);
   const ambiguous=id&&members.some(k=>k!==id&&roleName(k)===name);
   b.textContent='@'+(ambiguous?id:name);
   b.title=id?name+' · '+id:'';
 });
}
let take=80,unlimited=false;
let liveSource=null,liveKey='',preview=null;
function closePreview(){
 liveSource?.close();
 liveSource=null;liveKey='';preview=null;
 $('#partial')?.remove();
}
function typeMore(el,text){
 el._target=text;
 if(el._typing)return;
 el._typing=true;
 let last=0;
 function next(t){
   if(!el.isConnected)return;
   if(t-last>=14){
      last=t;
      const target=el._target;
      const previous=el.textContent;
      const stream=$('#stream');
      const follow=stream.scrollHeight-stream.scrollTop-stream.clientHeight<95;
      if(!target.startsWith(previous))el.textContent='';
      const rest=Array.from(target.slice(el.textContent.length));
      el.textContent+=rest.slice(0,Math.max(1,Math.ceil(rest.length/48))).join('');
      if(follow)stream.scrollTop=stream.scrollHeight;
   }
   if(el.textContent!==el._target)requestAnimationFrame(next);
   else el._typing=false;
 }
 requestAnimationFrame(next);
}
function drawPreview(){
 if(!preview?.text)return;
 const stream=$('#stream');
 let row=$('#partial');
 if(!row){
   const follow=stream.scrollHeight-stream.scrollTop-stream.clientHeight<95;
   stream.querySelector('.empty, .pending')?.remove();
   stream.insertAdjacentHTML('beforeend',`<article class="message" id="partial">${avatar(preview.author)}<div><div class="meta"><strong>${esc(roleName(preview.author))}</strong><time>正在输入</time></div><div class="bubble"></div></div></article>`);
   row=$('#partial');
   if(follow)stream.scrollTop=stream.scrollHeight;
 }
 typeMore(row.querySelector('.bubble'),preview.text);
}
function syncStream(){
 if(roomSource){closePreview();return}
 const r=isRoom()?roomNow():null;
 const turn=view==='chat'?runningFor(agent):null;
 const active=(r?.status==='active'&&!decidingSpeaker(r)&&(r.mode!=='blind'||r.count>0))||turn?.chat===chat;
 const id=r?.id||chat;
 const key=active?JSON.stringify(isRoom()?['room',id,r.generation]:['chat',agent,id,turn.step]):'';
 if(liveKey===key){drawPreview();return}
 closePreview();
 if(!key)return;
 liveKey=key;
 const src=liveSource=new EventSource('/api/stream?'+new URLSearchParams({agent,chat:id,view}));
 src.onmessage=e=>{
    if(liveSource!==src||pending)return;
    const event=JSON.parse(e.data);
    if(!event.text){
       if(preview){preview=null;$('#partial')?.remove();refresh()}
       return;
    }
    if((isRoom()&&event.id!==r.generation)||(!isRoom()&&event.author!==agent))return;
    preview=event;
    drawPreview();
 };
}
function setLimit(flag){
 unlimited=flag;
 $('#unlimited').setAttribute('aria-pressed',String(flag));
 $('#budget').disabled=flag;
 $('#roundsBox').classList.toggle('infinite',flag);
 $('#budget').setCustomValidity('');
 if(state&&isRoom())roomUI();
}
$('#unlimited').onclick=()=>setLimit(!unlimited);
$('#budget').oninput=()=>$('#budget').setCustomValidity('');
function roomHistory(find){
 const chats=state.topics.filter(c=>c.title.toLowerCase().includes(find));
 $('#chats').innerHTML=chats.map(c=>`<button class="chat ${roomNow()?.id===c.id?'on':''}" data-topic="${c.id}" title="${esc(c.title)}">${icon('group',17)}<span>${esc(c.title)}</span></button>`).join('')||'<div class="meta noTopics">'+(find?'没有匹配的话题':'发起群聊后，话题会保存在这里')+'</div>';
}
function roomIntro(){
 if(state.multi&&typeof roomSetup!=='undefined')return roomSetup.lineup(roomMembers());
 const oldHost=!state.pairing&&Object.keys(state.agents).length>2;
 const prompts=[['spark','互相认识','请各自介绍一下自己，再谈谈你们希望如何协作。'],['task','讨论分工','一起讨论如何把一个新项目拆成可以分工、复核和交付的任务。'],['chat','自由交流','']];
 return `<div class="hero roomHero">${scene().replace(robot(agent),()=>roomMembers().map(robot).join(''))}
  <h1>${roomPair()}</h1>
  <p>${oldHost?'请重启 AgentBoard 后再选择其他群聊成员。':(roomOptions().length>2?'点名字选择搭档，':'')+'抛出一个话题。你可以随时加入。'}</p>
  <div class="suggestions">${prompts.map(([i,t,q])=>`<button ${q?'data-tip="'+q+'"':'data-auto="yes"'}>${icon(i,16)}${t}</button>`).join('')}</div></div>`;
}
function roomUI(){
 const r=roomNow(),active=r?.status==='active',paused=r?.status==='paused',archived=r&&r.id!==state.latest?.id;
 const locked=active||paused,broken=r?.invalid_roster;
 const occupied=!r&&state.latest&&state.latest.status!=='ended';
 const free=r?r.mode==='free':state.multi&&typeof roomSetup!=='undefined'&&roomSetup.config().mode==='free';
 const n=roomMembers().length,seats=Math.max(2,n);
 if(state.multi&&typeof roomSetup!=='undefined')roomSetup.sync();
 $('#budget').max=String(Math.floor(Number.MAX_SAFE_INTEGER/seats));
 $('#budget').title='每轮最多 '+seats+' 条发言，所有人接连表示聊完可提前结束';
 const t=$('#roomStatus');
 t.className=active?'talking':paused?'paused':'';
 const round=r?Math.max(1,Math.ceil((r.count+(active?1:0))/seats)):0;
 const progress=r?.budget?'第 '+round+'/'+Math.ceil(r.budget/seats)+' 轮':'∞ 第 '+round+' 轮';
 const reason=r?.reason?.replace(/^\S+(?= · )/,id=>roleName(id));
 const replying=active&&!r.reason;
 const speaker=decidingSpeaker(r)?'成员正在判断是否接话':
   r?.mode==='blind'&&!r.count?'正在独立提案':roleName(r?.speaker)+' 正在回复';
 const status=replying?speaker:reason;
 t.textContent=broken?'名单异常，无法继续':archived?'历史话题':occupied?'另一个话题尚未结束':
   !r?(n<2?'请先启用至少两位成员':free?'无人接话时自动停下':'全员聊完可提前结束'):status+' · '+progress;
 t.title=t.textContent;
 $('#roundsBox').hidden=locked||archived||!!broken;
 $('#roomControls').classList.toggle('running',locked);
 $('#roomControls').classList.toggle('hasTopic',!!r);
 $('#pause').hidden=!r||archived||!!broken;
 $('#pause').textContent=active?'暂停':paused?'继续':'继续讨论';
 $('#stop').hidden=!locked||archived;
 $('#fresh').hidden=!r||locked||archived;
 $('#heading').textContent=r?r.title:'多人群聊';
 $('#bottom').hidden=!!archived||!!roomSource||!!broken;
 $('#hint').textContent=paused?'已暂停，发言后手动继续':locked?'随时插话':'发送后自动讨论';
 $('#prompt').placeholder=paused?'留言后点击继续…':active?(free?'随时插话，@ 达标者优先…':'随时加入讨论，或 @ 指定下一位…'):r?'继续这个话题…':'输入话题，开始群聊…';
 $('#prompt').disabled=false;
 $('#prompt').maxLength=2000;
 $('#send').disabled=pending||controlPending||!!occupied||n<2||n>6;
 $('#export').hidden=!r;
 const continuous=locked?r.budget===0:unlimited;
 $('#privacy').classList.toggle('warn',continuous);
 const expense='选人最多 '+seats+' 次评分请求 · 达标后每人另调 1 次';
 $('#privacy').innerHTML=continuous?(paused?'已暂停 · 继续后仍为不限轮数':
   free?'不限轮数 · '+expense+'，关闭网页后仍可能消耗额度':'不限轮数 · 全员聊完后自动结束，关闭网页后仍可能消耗额度'):
   icon('group',15)+(free?expense:'每轮最多 '+seats+' 条发言 · 插话不计轮数');
 $('#new').innerHTML=icon('plus')+'新话题';
 $('#new').disabled=!!state.latest&&state.latest.status!=='ended';
 $('#new').title=$('#new').disabled?'先结束当前话题，再开始新话题':'';
 if(archived||occupied){
    $('#fresh').hidden=false;$('#fresh').innerHTML=occupied?'查看当前话题':'返回当前话题';
 }else $('#fresh').innerHTML=icon('plus',15)+'新话题';
}
function switchTopic(id,newTopic=false){
 if(pending||controlPending)return;
 inputs[fieldKey()]=$('#prompt').value;
 closePreview();take=80;topic=id;blank=newTopic;roomSource=null;
 rendered=null;$('#send').disabled=true;
 $('#prompt').value=inputs[fieldKey()]||'';
 $('#filter').value='';$('#filter').hidden=true;
 closePanels();stamp='';refresh(true);
}
async function roomAction(action,text=''){
 if(controlPending||!isRoom()||!state?.topics||!isRendered())return;
 if(roomSource&&(action==='send'||action==='auto'))return;
 if(topic&&topic!==roomNow()?.id||roomNow()&&roomNow().id!==state.latest?.id)return;
 if(!roomNow()&&state.latest&&state.latest.status!=='ended'){notify('请先结束当前话题');return}
 if(roomNow()?.invalid_roster&&action!=='stop')return;
 if(!roomNow()&&roomMembers().length<2){notify('请先启用至少两位成员');return}
 if(!roomNow()&&state.multi&&typeof roomSetup!=='undefined'&&!roomSetup.valid()){
   notify('可用成员已变化，请重新确认名单');return;
 }
 const choosing=!roomNow()||roomNow().status==='ended';
 const rounds=+$('#budget').value;
 if(choosing&&!unlimited&&(!Number.isSafeInteger(rounds)||rounds<1||!$('#budget').checkValidity())){
   $('#budget').setCustomValidity('请填写正整数轮数');$('#budget').reportValidity();return
 }
 controlPending=true;pending=true;
 const p=$('#prompt'),id=roomNow()?.id||0;
 const [first,second]=roomMembers();
 $('#send').disabled=true;
 try{
   const answer=await api('room',{agent,topic:id,action,text,
       ...(!id&&state.pairing?(state.multi&&typeof roomSetup!=='undefined'?roomSetup.config():{first,second}):{}),
       ...(choosing?(unlimited?{unlimited:true}:{rounds}):{})});
   closePreview();
   if(choosing&&unlimited)setLimit(false);
   if(action==='send'||action==='auto'){
      inputs[fieldKey()]='';blank=false;topic=answer.topic;p.value='';stamp='';
   }
 }catch(err){notify(err.message)}
 finally{controlPending=false;pending=false;await refresh(true);if(action==='send')p.focus()}
}
$('#pause').onclick=()=>roomAction(roomNow()?.status==='active'?'pause':'resume');
$('#stop').onclick=()=>roomAction('stop');
$('#fresh').onclick=()=>{if(isRendered())switchTopic(0,roomNow()?.id===state.latest?.id)};
function notify(text){clearTimeout(timer);$('#toast').textContent=text;$('#toast').hidden=false;timer=setTimeout(()=>$('#toast').hidden=true,3200)}
async function api(path,data){
 const response=await fetch('/api/'+path,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{});
 const result=await response.json();
 if(!response.ok)throw Object.assign(Error(result.error||"服务暂时不可用"),{status:response.status});
 return result;
}
const providerLabel=member=>member.provider==='openai'?'OpenAI 兼容接口':member.providerLabel||(member.provider?'其他接口':'未配置接口');
const directAPI=()=>!Object.hasOwn(state.agents[agent],'effort');
const defaults=()=>state.agents[agent].defaults||state.agents[agent];
const values=()=>({model:$('#model').value.trim(),steps:+$('#steps').value,timeout:+$('#timeout').value,...(directAPI()?{}:{effort:activeLevel}),task_tools:$$('.checks input:checked').map(x=>x.value)});
function updateFields(){
 const {blockedLevels,variants}=state.agents[agent],model=$('#model').value.trim();
 const blocked=blockedLevels&&Object.hasOwn(blockedLevels,model)?blockedLevels[model]:[];
 const levels=variants&&Object.hasOwn(variants,model)?variants[model]:undefined;
 const compatible=directAPI();
 if($('#effortLabel'))$('#effortLabel').hidden=compatible;
 $('#effort').hidden=compatible||levels?.length===0;
 $('#autoEffort').hidden=compatible||levels?.length!==0;
 for(const b of $$('[data-level]')){
   b.hidden=!(levels||['low','medium','high']).includes(b.dataset.level);
   b.disabled=b.hidden||blocked.includes(b.dataset.level);
   b.title=b.disabled?'当前模型不支持此档位':'';
 }
 if(levels&&!levels.includes(activeLevel))activeLevel=levels.includes('high')?'high':levels.at(-1)||'auto';
 if(blocked.includes(activeLevel))activeLevel=(levels||['high','medium','low']).find(level=>!blocked.includes(level))||'auto';
 const v=values();

 $('#steps').style.setProperty('--pos',(v.steps-1)/31*100+'%');
 $('#stepNum').textContent=v.steps;
 $$('[data-level]').forEach(b=>{b.classList.toggle('on',b.dataset.level===activeLevel);b.setAttribute('aria-pressed',b.dataset.level===activeLevel)});
 const dirty=Object.keys(v).some(k=>JSON.stringify(v[k])!==JSON.stringify(state.agents[agent][k]));
 if(dirty)drafts[agent]=v;else delete drafts[agent];
 $('#discard').hidden=!dirty;
 $('#save').classList.toggle('dirty',dirty);
}
function loadSettings(v){
 loaded=agent;
 for(const k of ['model','timeout','steps'])$('#'+k).value=v[k];
 const variants=state.agents[agent].variants,go=$('#goModel');
 go.hidden=!variants;
 $('#modelLabel').htmlFor=variants?'goModel':'model';
 $('#model').hidden=$('#model').disabled=!!variants;
 if(variants){
   go.innerHTML=Object.keys(variants).map(k=>`<option value="${esc(k)}">${esc(k)}</option>`).join('');
   go.value=v.model;
 }
 activeLevel=v.effort;
 $$('.checks input').forEach(x=>x.checked=v.task_tools.includes(x.value));
 $('#model').required=state.agents[agent].enabled;
 updateFields();
}
function chatList(){
 const find=$('#filter').value.trim().toLowerCase();
 if(isRoom())return roomHistory(find);
 const chats=state.chats.filter(c=>c.title.toLowerCase().includes(find));
 if(!chat&&!find)chats.unshift({id:0,title:'新对话'});
 $('#chats').innerHTML=chats.map(c=>`<button class="chat ${view==='chat'&&chat===c.id?'on':''}" data-chat="${c.id}" title="${esc(c.title)}">${icon('chat',16)}<span>${esc(c.title)}</span></button>`).join('')||'<div class="meta">没有匹配的对话</div>';
}
const when=ts=>new Date(ts.replace(' ','T')+'Z').toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
function welcome(enabled){
 const tips=[['spark','介绍一下自己'],['task','查看待办任务'],['history','回顾上次进度']];
 return `<div class="hero">${scene()}<h1>你好，我是 <em>${esc(roleName(agent))}</em></h1>
 <p>${enabled?'今天想一起做点什么？':'暂未接入，可以先为我设置参数。'}</p>
 <div class="suggestions">${enabled?tips.map(([i,t])=>`<button data-tip="${t}">${icon(i,16)}${t}</button>`).join(''):'<button data-setup>设置参数</button>'}</div></div>`;
}
const operationNames={create:'创建任务',claim:'认领任务',resolve:'更新任务',post:'发布留言',ack:'确认已读',
 checkpoint:'保存工作断点',remember:'保存记忆',write_card:'更新角色卡',forget:'删除记忆',finish:'保存工作断点'};
const canResume=turn=>turn&&(turn.status==='interrupted'||turn.status==='failed');
function receipt(m){
 const t=m.turn,ops=t.operations||[],retry=canResume(t);
 if(t.status==='damaged')return '<span>回执异常，已阻止重试。请核对任务记录或试恢复备份。</span>';
 const label=({running:'处理中',completed:'已完成',interrupted:'已中断',failed:'回复失败'})[t.status];
 const details=ops.map(op=>`<li>第 ${esc(op.step)} 步 · ${esc(operationNames[op.name]||op.name)} #${esc(op.object_id)}${op.rev?' · 版本 '+esc(op.rev):''}${op.post_id?' · 留言 #'+esc(op.post_id):''}</li>`).join('');
 return `<details><summary>${esc(label)} · 已执行 ${ops.length} 项操作</summary>
  ${details?'<ol>'+details+'</ol>':''}<div>提问 #${esc(m.id)} · 第 ${esc(t.attempt||1)} 次尝试</div><div>请求编号 <code>${esc(t.id)}</code></div></details>`+
  (retry?`<button type="button" data-resume="${m.id}">继续本轮</button>`:'');
}
function messageHTML(m){
 const mine=m.role==='user',error=m.role==='error',author=m.author||agent;
 const first=mine&&isRoom()&&m.id&&roomNow()?.interview?.question_line===m.id;
 const label=first?'我 · 房主首问':mine?'我':error?'中断记录':roleName(author);
 const privateMessage=view==='chat'&&m.id;
 const bookmark=view==='room'&&state.multi&&typeof bondsUI!=='undefined'?bondsUI.marker(m):'';
 const info=privateMessage&&mine&&m.turn?`<div class="receipt" data-receipt="${m.id}">${receipt(m)}</div>`:'';
 const link=privateMessage&&m.reply_to?` · 回复提问 #${esc(m.reply_to)}`:privateMessage&&mine?` · #${esc(m.id)}`:'';
 const address=privateMessage?' data-message="'+m.id+'" tabindex="-1"':
   roomSource&&m.id===roomSource.line?' data-line="'+m.id+'" tabindex="-1"':'';
 return `<article class="message ${mine?'me':error?'error':''}"${address}>${mine?'':avatar(author)}<div><div class="meta"><strong>${esc(label)}</strong>${link}${m.target?' → '+esc(roleName(m.target)):''}${m.task?' · #'+m.task:''} <time>${when(m.ts)}</time>${bookmark}</div><div class="bubble">${esc(m.body)}</div>${info}</div></article>`;
}
function content(){
 const {items}=state;
 const empty=(i,t)=>`<div class="empty"><i>${icon(i,24)}</i>${t}</div>`;
 if(isRoom()&&!roomNow())return roomIntro();
 if(isRoom()&&!items.length)return empty('group',roomNow().status==='active'?
   decidingSpeaker(roomNow())?'成员正在判断是否接话…':roomNow().mode==='blind'?'成员正在独立提案…':
     esc(roleName(roomNow().speaker))+' 正在开启讨论…':'暂无发言');
 if(view==='chat'&&!items.length)return welcome(state.agents[agent].enabled);
 if(view==='tasks')return items.map(t=>`<div class="record"><div class="meta">#${t.id} · ${({open:'待认领',doing:'进行中',done:'已完成'})[t.status]} ${esc(roleName(t.owner))}</div><b>${esc(t.goal)}</b>${esc(t.result)}</div>`).join('')||empty('task','还没有任务，可以在对话中请成员创建任务');
 if(view==='board'&&!items.length)return empty('board','暂无公开留言，成员发布的消息和任务动态会显示在这里');
 return items.map(messageHTML).join('');
}
const failedSends=new Map();
let olderRequest=null;
function chatControls(){
 const retry=failedSends.get(fieldKey())?.text===$('#prompt').value.trim();
 const blocked=pending||!state.agents[agent].enabled||!!runningFor(agent);
 $('#send').disabled=blocked;
 $('#send').title=retry?'重试发送':'发送消息';
 $('#send').setAttribute?.('aria-label',$('#send').title);
 $('#privacy').innerHTML=retry?'未收到回执，重试将沿用原编号。<button type="button" data-fresh-send="yes">作为新请求发送</button>':icon('lock',14)+'会话记录保存在本机';
 $$('[data-resume],[data-fresh-send]').forEach(b=>b.setAttribute('aria-disabled',String(blocked)));
}
function checkChat(data,owner,full=false){
 const valid=m=>m.chat===owner.chat&&Number.isSafeInteger(m.id)&&m.id>0;
 if(data.agent!==owner.agent||data.chat!==owner.chat||!data.version||data.full!==full
   ||!data.chats?.every(c=>c.agent===owner.agent)
   ||(owner.chat?!data.chats.some(c=>c.id===owner.chat):data.items?.length)
   ||!data.items?.every((m,i,a)=>valid(m)&&(!i||m.id>a[i-1].id))
   ||!(data.patches||[]).every(valid)||(full&&(data.more||data.more_after)))
   throw Error('会话已变化，请重新选择对话');
}
async function earlierMessages(button){
 if(!isRendered()||!state.more||olderRequest||!state.items.length)return;
 const before=state.items[0].id;
 const request=olderRequest={agent,chat,patches:new Map()};
 button.setAttribute('aria-busy','true');
 button.textContent='正在加载…';
 try{
   const data=await api('state?'+new URLSearchParams({agent,chat,view,take:80,before}));
   if(request!==olderRequest||!isRendered()||view!=='chat'||state.items[0]?.id!==before)return;
   checkChat(data,request);
   const older=data.items.filter(m=>m.id<before);
   // A concurrent refresh may have returned a newer receipt for an item
   // that was not yet present on screen when that refresh finished.
   for(const m of older)if(request.patches.has(m.id))m.turn=request.patches.get(m.id);
   const stream=$('#stream'),oldTop=stream.scrollTop,oldHeight=stream.scrollHeight;
   button.insertAdjacentHTML('afterend',older.map(messageHTML).join(''));
   state.items=older.concat(state.items);
   state.more=data.more;
   if(!data.more&&document.activeElement===button)
      $(`[data-message="${before}"]`)?.focus({preventScroll:true});
   button.hidden=!data.more;
   stream.scrollTop=oldTop+stream.scrollHeight-oldHeight;
   chatControls();
 }catch(e){if(request===olderRequest)notify(e.message)}
 finally{
   if(request===olderRequest){
     olderRequest=null;
     button.removeAttribute('aria-busy');
     button.textContent='查看更早的消息';
   }
 }
}
function patchReceipt(m){
 const box=$(`[data-receipt="${m.id}"]`);
 if(!box||!m.turn)return;
 const open=box.querySelector('details')?.open;
 const focused=box.contains?.(document.activeElement);
 const resume=focused&&document.activeElement.matches('[data-resume]');
 box.innerHTML=receipt(m);
 if(open)box.querySelector('details').open=true;
 if(focused)(resume&&box.querySelector('[data-resume]')||box.querySelector('summary')).focus({preventScroll:true});
}
function renderMessages(stream,delta){
 const earlier='<button id="earlier" data-earlier="yes">查看更早的消息</button>';
 stream.setAttribute?.('aria-live',view==='chat'?'off':'polite');
 if(view!=='chat'){
   const origin=roomSource?`<div class="sourceBar"><span>原发言 #${roomSource.line}</span>
     <button type="button" data-topic="${roomSource.topic}">查看最新发言 ${icon('down',14)}</button></div>`:'';
   const interview=isRoom()&&typeof roomSetup!=='undefined'?roomSetup.interview?.(roomNow())||'':'';
   stream.innerHTML=origin+interview+(isRoom()&&roomNow()&&state.more?earlier:'')+content();
   return;
 }
 if(!delta){
   stream.innerHTML=(state.more?earlier:'')+content()+
    '<div id="chatAnnouncements" class="chatAnnouncements" aria-live="polite" aria-atomic="true"></div>';
 }else{
   for(const m of delta.patches)patchReceipt(m);
   if(delta.items.length){
     $('#chatAnnouncements').insertAdjacentHTML('beforebegin',delta.items.map(messageHTML).join(''));
     $('#chatAnnouncements').textContent=delta.items.map(m=>
       (m.role==='user'?'我':m.role==='error'?'中断记录':roleName(agent))+'，'+m.body).join('\n');
   }
   if(delta.profileChanged){
     for(const el of $$('#stream [data-message]:not(.me)')){
       el.querySelector('.avatar').outerHTML=avatar(agent);
       if(!el.classList.contains('error'))el.querySelector('strong').textContent=roleName(agent);
     }
   }
 }
 const running=runningFor(agent);
 stream.querySelector?.('.pending')?.remove();
 if(running?.chat===chat&&!$('#partial'))
   stream.insertAdjacentHTML('beforeend',`<div class="pending">${esc(roleName(agent))} 正在回复… 第 ${running.step||1} 次调用</div>`);
 chatControls();
}
function render(delta){
 $$('[data-view]').forEach(b=>b.classList.toggle('on',b.dataset.view===view));
 const gaming=view==='games';
 document.body.classList.toggle('gaming',gaming);
 $('#gameView').hidden=!gaming;
 if(view==='afterparty'){closePreview();afterpartyHost.sync(state);return}
 if(gaming){closePreview();renderGames();return}
 const running=runningFor(agent),enabled=state.agents[agent].enabled;
 const many=Object.keys(state.agents).length>3;
 $('#agents').classList.toggle('roster',many);
 $('#agents').innerHTML=Object.entries(state.agents).map(([k,a])=>{
   const status=(runningFor(k)||(state.latest?.status==='active'&&!decidingSpeaker(state.latest)&&state.latest.speaker===k))?'回复中':a.enabled?'已启用':'未接入';
   return `<button class="agent ${k===agent?'on':''}" data-agent="${esc(k)}" aria-pressed="${k===agent}" title="${esc(roleName(k)+' · '+k+' · '+status)}">${avatar(k)}
    <div><strong>${nameChip(k)}</strong><small><b class="led ${a.enabled?'yes':''}"></b>${many&&status==='已启用'?esc(k):status}</small></div>
    ${!many&&k===agent?'<i>'+icon('check',17)+'</i>':''}</button>`;
 }).join('');
 $('#left .count').textContent=Object.keys(state.agents).length;
 $('#who').innerHTML=avatar(agent)+nameChip(agent)+'<small>'+(enabled?esc(providerLabel(state.agents[agent])):'未接入')+'</small>';
 if(loaded!==agent)loadSettings(drafts[agent]||state.agents[agent]);
 chatList();
 $('#heading').textContent=view==='chat'?state.chats.find(c=>c.id===chat)?.title||'新对话':titles[view]+(view==='card'?' · '+roleName(agent):'');
 $('#bottom').hidden=view!=='chat';
 $('#roomControls').hidden=!isRoom();
 if($('#roomRoster'))$('#roomRoster').hidden=true;
 if($('#roomMention'))$('#roomMention').hidden=true;
 $('#recipient').hidden=isRoom();
 showMentions();
 if($('#pick'))refreshRecipients($('#pick'));
 $('#export').hidden=view!=='card'&&!state.items.length;
 $('#recipient').innerHTML=robot(agent)+nameChip(agent)+icon('down',15);
 $('#prompt').placeholder=enabled?'给 '+roleName(agent)+' 发送消息…':roleName(agent)+' 尚未接入';
 $('#prompt').disabled=!enabled;
 $('#send').disabled=!enabled||!!running||pending;
 $('#hint').textContent=running?'正在回复…':enabled?'Enter 发送，Shift + Enter 换行':'暂不可用';
 $('.history').firstChild.textContent=isRoom()?'历史话题':'历史对话';
 $('#filter').placeholder=isRoom()?'搜索群聊话题':'搜索会话标题';
 $('#send').title='发送消息';$('#send').setAttribute?.('aria-label','发送消息');
 if(isRoom())roomUI();
 else{
   $('#prompt').maxLength=4000;
   $('#new').disabled=false;$('#new').title='';
   $('#new').innerHTML=icon('plus')+'新建对话';
   $('#privacy').classList.remove('warn');
 }
 if(!$('#bottom').hidden)resize();
 const stream=$('#stream'),autoscroll=stream.scrollHeight-stream.scrollTop-stream.clientHeight<95||!stamp;
 stream.classList.toggle('welcome',(view==='chat'&&!state.items.length)||(isRoom()&&!roomNow()));
 syncActivity();
 stream.classList.toggle('cardMode',view==='card');
 if(view==='card'){closePreview();renderCard(stream);return}
 const oldText=$('#partial .bubble')?.textContent;
 const oldHeight=stream.scrollHeight,oldTop=stream.scrollTop;
 const loadingOlder=!!stream.dataset.loading;
 delete stream.dataset.loading;
 renderMessages(stream,delta);
 const last=state.items.at(-1);
 if((!delta||delta.items.length)&&preview&&oldText&&last?.role==='assistant'&&(last.author||agent)===preview.author&&last.body.startsWith(oldText)){
   const el=stream.querySelector('article:last-of-type .bubble');
   if(el){el.textContent=oldText;typeMore(el,last.body)}
 }
 syncStream();
 if(loadingOlder){stream.scrollTop=oldTop+stream.scrollHeight-oldHeight;return}
 if(isRoom()&&!roomNow())stream.scrollTop=0;
 else if(!roomSource&&autoscroll&&['chat','board','room'].includes(view))stream.scrollTop=stream.scrollHeight;
}
let refreshing=false,rendered=null;
function isRendered(){
 return rendered&&rendered.state===state&&rendered.view===view&&rendered.agent===agent&&rendered.chat===chat
   &&(!isRoom()||(rendered.topic===topic&&rendered.blank===blank));
}
function appendChat(data,after){
 const delta={items:data.items.filter(m=>m.id>after),patches:data.patches||[],
   profileChanged:JSON.stringify(data.agents[agent])!==JSON.stringify(state.agents[agent])};
 if(data.more_after&&!delta.items.length&&data.version===state.version)
   throw Error('会话更新失败，请重新选择对话');
 let items=state.items;
 if(delta.patches.length){
   const updates=new Map(delta.patches.map(m=>[m.id,m.turn]));
   items=items.map(m=>updates.has(m.id)?{...m,turn:updates.get(m.id)}:m);
   if(olderRequest)for(const [id,turn] of updates)olderRequest.patches.set(id,turn);
 }
 data.items=delta.items.length?items.concat(delta.items):items;
 data.more=state.more;
 return delta;
}
async function refresh(force=false,sourcePage=null){
 if(!force&&refreshing)return;
 const v=++version;
 let catchUp=false;
 refreshing=true;
 try{
   if(!isRendered())$('#export').hidden=true;
   const query={agent,chat:isRoom()?topic:chat,view,take:view==='chat'?80:take};
   if(!agent)delete query.agent;
   if(roomSource)query.before=roomSource.line;
   if(view==='chat'&&isRendered()&&state.version){
     query.version=state.version;
     if(state.items.length)query.after=state.items.at(-1).id;
   }
   const result=sourcePage||await api('state?'+new URLSearchParams(query));
   if(v!==version)return;
   if(!agent){
     const initial=result.agent??Object.keys(result.agents).find(k=>result.agents[k].enabled);
     if(!initial||!Object.hasOwn(result.agents,initial)||!result.agents[initial].enabled)throw Error('请先启用一位成员');
     query.agent=agent=initial;
   }
   if(roomSource&&!matchesSource(result,roomSource))throw Error('原话题或发言已变化');
   if(view==='games')result.table=await gameState(result.agents);
   if(v!==version)return;
   $('#status').classList.add('ok');$('#status span').textContent='本地已连接';
   let delta;
   if(view==='chat'&&(query.version||result.agent!==undefined||result.version)){
     if(result.same){
       if(!query.version||query.version!==result.version||result.agent!==agent||result.chat!==chat)
         throw Error('会话版本不匹配');
       if(force){
         if(loaded!==agent)loadSettings(drafts[agent]||state.agents[agent]);
         chatControls();
       }
       return;
     }
     checkChat(result,query);
     if(query.after)delta=appendChat(result,query.after);
   }
   if(isRoom()&&topic&&result.room?.id!==topic)throw Error('话题已变化，请重新选择');
   // Pin the first successful lookup. Later polls or another tab opening a
   // room must never retarget a draft to a different group.
   if(isRoom()&&!topic&&!blank){
     if(result.room)topic=result.room.id;
     else blank=true;
     const p=$('#prompt');
     if(!p.value&&inputs[fieldKey()])p.value=inputs[fieldKey()];
   }
   const key=view==='chat'&&result.version?result.version+'-'+result.items.at(-1)?.id:
     JSON.stringify([agent,chat,view,topic,blank,result],view==='games'?(k,v)=>k==='ms'?undefined:v:null);
   if(view==='games'&&!gameEl.firstElementChild)force=true;
   if(!force&&key===stamp&&view==='games'){
     state.table.online=result.table.online;
     updateNetworkTimes();
     return;
   }
   if(force||key!==stamp){
    if(state&&!drafts[agent]&&JSON.stringify(state.agents[agent])!==JSON.stringify(result.agents[agent]))loaded='';
    state=result;render(delta);stamp=key;
    rendered={state,view,agent,chat,topic,blank};
    catchUp=view==='chat'&&result.more_after;
   }else if(view==='afterparty')afterpartyHost.sync(state);
 }catch(e){
   if(v!==version)return;
   if(!isRendered()){stamp='';$('#export').hidden=true}
   $('#status').classList.remove('ok');$('#status span').textContent='连接中断';
   if(force)notify(e.message);
 }finally{
   if(v===version){
     refreshing=false;
     if(catchUp&&!pending)refresh();
   }
 }
}
function closePanels(){document.body.classList.remove('show-left','show-right')}
function select(a,c,v,source=null,sourcePage=null){
 if(pending)return;
 inputs[fieldKey()]=$('#prompt').value;
 roomSource=source;
 if(source){
   topic=source.topic;blank=false;take=80;
   $('#filter').value='';$('#filter').hidden=true;
 }
 olderRequest=null;
 rendered=null;
 closePanels();
 if(view==='chat'||v==='chat'){
   $('#stream').replaceChildren();
   $('#heading').textContent='';
   $('#send').disabled=true;
   if(agent!==a||view!==v)$('#chats').replaceChildren();
 }
 if(agent!==a){$('#filter').value='';$('#filter').hidden=true;loaded=''}
 if(view==='games'&&v!=='games'){gameUI.god=false;gameEl.replaceChildren();tableInsights.sync()}
 if(view==='afterparty'&&v!=='afterparty')afterpartyHost.close();
 closePreview();agent=a;chat=c;view=v;selected[agent]=chat;
 const anchored=['card','games','afterparty'];
 if(anchored.includes(location.hash.slice(1))||anchored.includes(view))
    history.replaceState(null,'',anchored.includes(view)?'#'+view:location.pathname);
 $('#prompt').value=inputs[fieldKey()]||'';
 stamp='';$('#stream').scrollTop=0;
 return refresh(true,sourcePage);
}
function resize(){const p=$('#prompt');p.style.height='auto';p.style.height=Math.min(165,p.scrollHeight)+'px'}
function panel(id){
 closePanels();
 if(id==='right'&&innerWidth>1100)document.body.classList.remove('fold');
 else document.body.classList.add('show-'+id);
}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 const d=b.dataset;
 if(d.panel)panel(d.panel);
 if(b.classList.contains('close'))closePanels();
 if(!state)return;
 if(d.agent)select(d.agent,selected[d.agent]||0,b.closest('#pick')?'chat':view);
 if(d.auto){roomAction('auto');return}
 if(d.earlier){
   if(view==='chat')earlierMessages(b);
   else if(isRoom()){take+=80;$('#stream').dataset.loading='1';refresh(true)}
   return;
 }
 if(d.resume){sendChat({resume:+d.resume});return}
 if(d.freshSend){sendChat({fresh:true});return}
 if(d.topic!==undefined)switchTopic(+d.topic);
 if(d.at)mention(d.at);
 if(d.chat!==undefined)select(agent,+d.chat,'chat');
 if(d.view)select(agent,chat,d.view);
 if(d.level){activeLevel=d.level;updateFields()}
 if(d.tip){$('#prompt').value=d.tip;resize();$('#prompt').focus()}
 if(d.setup!==undefined){panel('right');$('#model').focus()}
});
$('#shade').onclick=closePanels;
document.addEventListener('keydown',e=>{if(e.key==='Escape'){closePanels();$('#pick')?.remove()}});
$('#toggle').onclick=()=>{
 if(!$('#eventPanel').hidden){$('#closeEvents').click();document.body.classList.remove('fold');return}
 document.body.classList.toggle('fold')
};
$('#new').onclick=()=>{if(!state||pending)return;if(isRoom()){switchTopic(0,true);return}select(agent,0,'chat');failedSends.delete(fieldKey());$('#prompt').value='';resize();$('#prompt').focus()};
$('#find').onclick=()=>{const el=$('#filter');el.hidden=!el.hidden;el.value='';if(!el.hidden)el.focus();if(state)chatList()};
$('#filter').oninput=chatList;
function recipientList(){
 const ids=Object.keys(state.agents);
 return ids.map(k=>`<button type="button" data-agent="${esc(k)}" aria-pressed="${agent===k}">${robot(k)}${nameChip(k)}${ids.length>3?'<small>'+esc(k)+'</small>':''}${agent===k?icon('check',15):''}</button>`).join('');
}
function refreshRecipients(pick){
 const focused=pick.contains(document.activeElement)?document.activeElement.dataset.agent:null;
 pick.innerHTML=recipientList();
 if(focused)[...pick.children].find(b=>b.dataset.agent===focused)?.focus({preventScroll:true});
}
function closeRecipients(){
 $('#pick')?.remove();
 $('#recipient').setAttribute('aria-expanded','false');
}
$('#recipient').onclick=()=>{
 if($('#pick')){closeRecipients();return}
 const pick=document.createElement('div');pick.id='pick';
 pick.innerHTML=recipientList();
 pick.onkeydown=e=>{
   if(e.key==='Escape'){closeRecipients();$('#recipient').focus();return}
   const idx=[...pick.children].indexOf(e.target);
   const n={ArrowUp:idx-1,ArrowDown:idx+1,Home:0,End:pick.children.length-1}[e.key];
   if(Number.isInteger(n)){
     e.preventDefault();pick.children[(n+pick.children.length)%pick.children.length].focus();
   }
 };
 $('.tools').appendChild(pick);
 $('#recipient').setAttribute('aria-expanded','true');
 pick.querySelector('[aria-pressed=true]')?.focus();
};
document.addEventListener('click',e=>{if($('#pick')&&!e.target.closest('#recipient'))closeRecipients()});
$('#prompt').oninput=()=>{
 resize();
 if(view==='chat'&&isRendered()&&failedSends.has(fieldKey()))chatControls();
};
$('#prompt').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();$('#compose').requestSubmit()}};
$('#compose').onsubmit=async e=>{
 e.preventDefault();const p=$('#prompt'),text=p.value.trim();
 if(!state||!isRendered()||loaded!==agent||pending||!text||$('#send').disabled){p.focus();return}
 if(isRoom()){p.readOnly=true;try{await roomAction('send',text)}finally{p.readOnly=false}return}
 await sendChat();
};
function newRequestId(){
 return Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
}
async function sendChat({resume=0,fresh=false}={}){
 if(view!=='chat'||!isRendered()||loaded!==agent||pending||$('#send').disabled)return;
 if(drafts[agent]){notify('当前成员有未保存的设置，请先保存或撤销更改');panel('right');return}
 const p=$('#prompt'),key=fieldKey(),failed=failedSends.get(key);
 const message=resume&&state.items.find(m=>m.id===resume&&m.chat===chat&&m.role==='user');
 if(resume&&!canResume(message?.turn))return;
 const text=resume?message.body:p.value.trim();
 if(!text)return;
 const request_id=resume?message.turn.id:!fresh&&failed?.text===text?failed.request_id:newRequestId();
 pending=true;p.readOnly=!resume;chatControls();
 try{
    const res=await api('send',{agent,chat,text,request_id,...(resume?{resume:true,expected_attempt:message.turn.attempt}:{})});
    if(res.request_id!==request_id||!Number.isSafeInteger(res.chat)||res.chat<1||(chat&&res.chat!==chat))
      throw Error('发送回执不匹配');
    if(!resume){
      failedSends.delete(key);
      inputs[key]='';chat=res.chat;selected[agent]=chat;p.value='';resize();stamp='';
    }
 }catch(err){
   if(!resume&&(!err.status||err.status>=500))failedSends.set(key,{text,request_id});
   notify(err.message);
 }finally{
   pending=false;p.readOnly=false;
   const destination=fieldKey();
   await refresh(true);
   if(view==='chat'&&fieldKey()===destination&&isRendered()){
     if($('#send').disabled||failedSends.has(key))chatControls();
     if(!resume&&(document.activeElement===document.body||document.activeElement===$('#send')))p.focus();
   }
 }
}
$('#goModel').oninput=()=>{$('#model').value=$('#goModel').value};
$('#settings').oninput=updateFields;
$('#discard').onclick=()=>{loadSettings(state.agents[agent]);notify('已恢复到上次保存的设置')};
$('#reset').onclick=()=>{if(state){loadSettings(defaults());notify('已填入默认值，保存后生效')}};
$('#settings').onsubmit=async e=>{
 e.preventDefault();if(!state||loaded!==agent)return;
 const a=agent,v=values();
 $('#save').disabled=true;
 try{
  await api('settings',{agent:a,values:v});
  delete drafts[a];if(a===agent)loaded='';
  notify(roleName(a)+' 的设置已保存');await refresh(true);
 }catch(err){notify(err.message)}
 finally{$('#save').disabled=false}
};
$('#export').onclick=async()=>{
 if(!isRendered()||$('#export').hidden||view==='games')return;
 // Capture both the data and its owner before requesting any earlier messages.
 const record={view,agent,items:state.items};
 if(view==='card'||view==='memory')Object.assign(record,{card:state.card,checkpoint:state.checkpoint});
 if(view==='chat'&&state.version){
   const owner={agent,chat,view,full:1};
   try{
     const full=await api('state?'+new URLSearchParams(owner));
     checkChat(full,owner,true);
     const included=new Set(full.items.map(m=>m.id));
     if(!record.items.every(m=>included.has(m.id)))throw Error('记录不完整，请重新导出');
     record.items=full.items;
   }catch(e){notify(e.message);return}
 }
 const id=record.view==='room'?roomNow()?.id:null;
 if(record.view==='room'&&(!id||(topic&&topic!==id))){notify('话题已变化，请重新选择话题');return}
 if(id&&(state.more||state.more_after)){
   try{
     const full=await api('state?'+new URLSearchParams({agent,chat:id,view,take:Number.MAX_SAFE_INTEGER}));
     if(full.room?.id!==id){notify('话题已变化，请重新选择话题');return}
     record.items=full.items;
   }catch(e){notify(e.message);return}
 }
 const blob=new Blob([JSON.stringify(record,null,2)],{type:'application/json'});
 const el=document.createElement('a');el.href=URL.createObjectURL(blob);el.download=record.agent+'-'+record.view+'-'+Date.now()+'.json';el.click();setTimeout(()=>URL.revokeObjectURL(el.href),1000);
};
$('#help').onclick=()=>$('#info').showModal();
$('#dismiss').onclick=()=>$('#info').close();
function theme(dark){document.body.classList.toggle('dark',dark);$('#theme').innerHTML=icon(dark?'sun':'moon');localStorage.setItem('theme',dark?'dark':'light')}
$('#theme').onclick=()=>theme(!document.body.classList.contains('dark'));
theme(localStorage.getItem('theme')==='dark');
window.addEventListener('DOMContentLoaded',()=>refresh(true));
setInterval(()=>{if(!document.hidden&&!pending)refresh()},900);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh(true)});
