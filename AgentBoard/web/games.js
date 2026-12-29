"use strict";
const gameEl=$('#gameView');
const gameUI={page:'auto',gameType:'wolf',noRepeat:false,randomLeader:true,room:0,channel:'public',god:false,busy:false,lastTurn:'',roster:false,
              size:9,win:'屠边',chief:false,seats:[],hostName:'',social:false,invite:null,draft:'',chosen:'',sealPrice:'',thought:null,lastRoom:0};
let directory;
async function readGameCatalog(){
 // A running older service may already serve these scripts from an upgraded checkout.
 const head=typeof document!=='undefined'&&document.head;
 if(head&&head.querySelector('meta[name="agentboard-host"][content="classic"]'))
    return {legacy:true};
 try{
    const catalog=await api('game-catalog');
    // Older servers also publish valid table metadata and independent campaigns.
    // An empty cast alone cannot distinguish them from a new all-human workspace.
    if((head&&!head.querySelector('script[src="/ap_host.js"]'))||
       catalog.games.some(g=>!Array.isArray(g.players)||g.players.some(p=>Object.hasOwn(p,'agent')))){
       const games=catalog.games.filter(g=>Object.hasOwn(gameViews,g.key)&&g.sizes?.includes(g.default))
         .map(({key,name,sizes,default:size,skippable})=>({key,name,sizes,default:size,skippable,players:[]}));
       return {legacy:true,games,campaigns:catalog.campaigns};
    }
    return catalog;
 }catch(error){
    if(error.status===404)return {legacy:true};
    throw error;
 }
}
function gameCatalog(agents){
 // Older hosts lack tableEligible. Their adapter can change admission without a roster edit.
 const key=JSON.stringify(Object.entries(agents).map(([id,p])=>[id,p.name,p.avatar,p.enabled,p.tableEligible??p.provider]));
 if(directory?.key!==key){
    const request=readGameCatalog().catch(error=>{
       if(directory?.request===request)directory=null;
       throw error;
    });
    directory={key,request};
 }
 return directory.request;
}
async function gameState(agents={}){
 const {room,god,lastRoom}=gameUI;
 const [table,catalog]=await Promise.all([
    api('game?'+new URLSearchParams({room,god:god&&room&&room===lastRoom?1:0})),gameCatalog(agents)
 ]);
 // The app discards stale snapshots before installing their catalog.
 return {...table,catalog};
}
const boards={9:'3 狼 · 3 民 · 预女猎',10:'3 狼 · 4 民 · 预女猎',12:'4 狼 · 4 民 · 预女猎白'};
const memberSeat=id=>'member:'+id;
const seatMember=value=>value?.startsWith('member:')?value.slice(7):null;
const seatRequest=value=>seatMember(value)?{agent:seatMember(value)}:value;
const isGuest=value=>value?.startsWith('guest:');
const readyGuest=m=>m.live&&m.ready===true;
function availableMembers(){
 if(state.table.catalog?.legacy)return [];
 return (registeredGames.get(gameUI.gameType)?.players||[]).filter(p=>
    p.enabled&&Object.hasOwn(state.agents,p.id)&&state.agents[p.id].enabled&&state.agents[p.id].tableEligible!==false);
}
const gamePlayers=()=>availableMembers().map(p=>memberSeat(p.id));
const tableLabel=r=>r.read_only?'只读旧档':r.requires_extension?'需要本机扩展':r.status==='damaged'?'存档异常':r.status==='ended'?'已结束':r.status==='scoring'?(skippable(r.game_type)?'复盘中':'评选中'):'对局中';
function forest(){
 let trees='';
 for(let j=0;j<2;j++)for(let i=0;i<24;i++){
    const x=i*24-12+j*8,y=153+j*27+(i*41)%25,h=25+(i*71)%65;
    trees+=`<path fill="${j?'#181938':'#38355c'}" transform="translate(${x} ${y}) scale(${h/80})" d="M0-80L-14-45H-8L-21-23H-14L-27 0H-3V16H3V0H27L14-23H21L8-45H14Z"/>`;
 }
 return `<svg class="forest" viewBox="0 0 540 200" aria-hidden="true">
 <defs><linearGradient id="mist"><stop stop-color="#292650"/><stop offset="1" stop-color="#7770b1"/></linearGradient></defs>
 <rect width="540" height="200" fill="url(#mist)"/>
 <circle cx="356" cy="88" r="83" fill="#ddd8fa" opacity=".1"/><circle cx="356" cy="88" r="65" fill="#fff2c9"/>
 <path d="M0 130L100 53 160 95 230 59 356 136 500 48 540 94V200H0" fill="#504c82"/>
 ${trees}
 <path fill="#141431" d="M190 200L246 164 300 151 349 146 400 137 500 177 540 175V200Z"/>
 <path fill="#141431" d="M328 153L336 129 332 117 311 129 298 145 301 151 288 151 298 133 302 115 310 102 330 96 346 78 348 55 357 66 366 51 369 64 389 49 394 54 380 73 367 83 365 104 359 101 354 129 357 145 365 146 363 151 351 151 344 121 340 151Z M314 105Q290 97 277 125L258 130Q270 143 302 125Z"/>
 <path fill="#fff2c9" d="M365 69l6-3-3 4Z"/><path d="M162 27v10m-5-5h10m88-3v9m-4-4h8m203-14v12m-6-6h12m-43 46v9m-5-4h10" stroke="#fff2c9" stroke-width="2"/>
 </svg>`;
}
function dealSeats(size,human=true){
 const ids=gamePlayers();
 gameUI.size=size;
 gameUI.seats=Array.from({length:size},(_,i)=>human&&i===0?null:ids[i-(human?1:0)]||'empty');
}
function fillSeats(){
 const seats=gameUI.seats;
 const spare=gamePlayers().filter(id=>!seats.includes(id));
 for(let i=0;i<seats.length&&spare.length;i++){
    if(seats[i]==='empty')seats[i]=spare.shift();
 }
}
function resizeTable(size){
 const u=gameUI,removed=u.seats.splice(size);
 for(const id of removed){
    if(id!==null&&!isGuest(id))continue;
    let slot=u.seats.indexOf('empty');
    if(slot<0)slot=u.seats.findLastIndex(k=>seatMember(k));
    if(slot>=0)u.seats[slot]=id;
    else notify('席位已满，部分玩家移至等候区');
 }
 const spare=gamePlayers().filter(id=>!u.seats.includes(id));
 while(u.seats.length<size)u.seats.push(spare.shift()||'empty');
 u.size=size;
}
function toggleHost(human){
 const seats=gameUI.seats,current=seats.indexOf(null);
 if(human===(current!==-1))return;
 if(!human){
    seats[current]=gamePlayers().find(k=>!seats.includes(k))||'empty';
    return;
 }
 const slot=seats.includes('empty')?seats.indexOf('empty'):seats.findIndex(k=>!isGuest(k));
 if(slot<0){notify('请先腾出一个席位');return}
 seats[slot]=null;
}
function tableDestination(page,room){
 closeGameDialog();
 Object.assign(gameUI,{page,room,social:false,god:false,roster:false,lastTurn:'',channel:'public',replaySeat:0,ledgerRound:0,replay:null,prefill:null});
 stamp='';
 gameEl.replaceChildren();
 tableInsights.sync();
}
function openGamePage(page,room){
 tableDestination(page,room);
 return refresh(true);
}
function prefillAfterpartyGame({game_type,seats,invite,options,pledge=false}){
 if(gameUI.busy||pending)throw Error('请等待当前操作完成后再配置。');
 if(!Object.hasOwn(gameViews,game_type)||!Array.isArray(seats)||
     (invite&&(!Number.isSafeInteger(invite.id)||invite.id<1||!Number.isSafeInteger(invite.rev)||invite.rev<1)))
    throw Error('邀约已变化，请刷新后重试。');
 tableDestination('setup',0);
 // Accept no guest session, role, chat text or personal context from an old room.
 const choices=seats.map(p=>{
    if(p===null)return null;
    const id=typeof p==='string'&&!isGuest(p)?p:p?.agent;
    return typeof id==='string'&&id?memberSeat(id):'empty';
 });
 const rules={
    win:game_type==='wolf'&&options?.win==='屠城'?'屠城':'屠边',
    chief:game_type==='wolf'&&options?.sheriff===true,
    noRepeat:game_type==='millions'&&options?.no_repeat===true,
    randomLeader:game_type!=='millions'||options?.random_leader!==false
 };
 gameUI.prefill={game_type,choices,rules,invite:invite?{id:invite.id,rev:invite.rev}:null,...(pledge?{pledge:true}:{})};
 return select(agent,chat,'games');
}
function applyPrefill(plan){
 const {game_type,choices,invite,rules}=plan;
 const u=gameUI,spec=registeredGames.get(game_type);
 u.prefill=null;
 if(!spec||state.table.catalog?.legacy){
    u.page='lobby';notify('游戏配置暂不可用，请重新打开邀约。');return;
 }
 const size=invitedSize(spec.sizes,choices.length);
 const enabled=new Set([null,...spec.players.filter(p=>p.enabled).map(p=>memberSeat(p.id))]);
 const seats=Array.from({length:size},(_,i)=>enabled.delete(choices[i])?choices[i]:'empty');
 arrangements.clear();
 Object.assign(u,{gameType:game_type,size,seats,invite,social:false,hostName:'',originalInvite:invite?plan:null,...rules});
 if(choices.length>size)notify(`本游戏最多 ${size} 席，请确认保留的名单或换一款游戏。`);
 if(state.table.rooms.some(r=>r.id===state.table.current&&!r.read_only&&!['ended','damaged'].includes(r.status)))
    notify('当前房间尚未结束，邀约仍保留。请先完成原局。');
}
function openAfterpartyReplay({room,round,game_type}){
 if(gameUI.busy||pending)throw Error('请等待当前操作完成后再回放。');
 if(!Number.isSafeInteger(room)||room<1)throw Error('找不到来源房间。');
 tableDestination('room',room);
 gameUI.replay={room,round,game_type};
 return select(agent,chat,'games');
}
function selectReplay({room,round,game_type},game){
 const u=gameUI,type=game?.game_type||'wolf';
 u.replay=null;
 if(state.table.room!==room||game?.status!=='ended'||game_type&&type!==game_type||
    round!=null&&(type==='wolf'?round!==1:!game.ledger.some(r=>r.round===round))){
    u.page='lobby';notify('未找到对应的公开结算，请核对原局。');return;
 }
 u.done=true;
 if(type!=='wolf'){
    u.channel='ledger';
    u.replayRoom=room;
    u.ledgerRound=round||0;
 }
}
const draftStorage='wolf-host-turn';
function saveHostDraft(){
 const {lastTurn,draft,chosen,sealPrice,thought}=gameUI;
 try{
   sessionStorage.setItem(draftStorage,JSON.stringify({turn:lastTurn,draft,chosen,sealPrice,thought}));
 }catch{}
}
function restoreHostDraft(g,turn){
 const u=gameUI;
 u.draft='';u.chosen='';u.sealPrice='';u.thought=null;u.lastTurn=turn;
 try{
    const saved=JSON.parse(sessionStorage.getItem(draftStorage));
    if(g.action&&saved?.turn===turn){
       if(typeof saved.draft==='string')u.draft=saved.draft.slice(0,500);
       if(typeof saved.chosen==='string'&&Object.hasOwn(g.action.options,saved.chosen))u.chosen=saved.chosen;
       if(g.game_type==='millions'&&g.action.op==='seal'&&['0','1','2'].includes(saved.sealPrice)&&
          Object.keys(g.action.options).some(key=>key.endsWith(':'+saved.sealPrice)))u.sealPrice=saved.sealPrice;
       const m=saved.thought;
       if(m&&Array.isArray(m.reads)&&typeof m.note==='string'){
          u.thought={note:m.note,reads:m.reads.filter(r=>r&&Number.isInteger(r.target)&&Number.isInteger(r.suspicion))};
       }
    }else if(state.table.current===state.table.room)sessionStorage.removeItem(draftStorage);
 }catch{}
}

// Layout belongs to the client. Seat limits, titles and eligible members come from the engine registry.
const gameNames=Object.assign(Object.create(null),{wolf:'狼人杀',millions:'百万美金'});
const registeredGames=new Map();
const gameViews={
 wolf:{theme:'moonTile',genre:'身份推理',subtitle:'月夜推理 · 阵营对抗',poster:forest,
       room:roomScreen,dialog:wolfDialog,tip:'身份牌重新随机发放，上一局的判断不会带入。'},
 millions:{theme:'portTile',genre:'谈判竞标',subtitle:'雾港竞标 · 六轮决胜',poster:()=>millionsUI.harbor(),
       room:g=>millionsUI.room(g),dialog:action=>millionsUI.dialog(action),tip:'每轮独立选职位和报价，新局重新分配资产。'},
 beacon:{theme:'beaconTile',genre:'团队协作',subtitle:'三站协作 · 点亮归途',poster:()=>beaconUI.lighthouse(),
       room:g=>beaconUI.room(g),dialog:action=>beaconUI.dialog(action),tip:'每轮重新分配供能或校光专长。'}
};
let campaignEntries=[];
function registerGameTypes(games,campaigns=[]){
 // Independent campaigns must never enter gameNames, the shared table, or a guest session.
 campaignEntries=Array.isArray(campaigns)?campaigns.filter(g=>g?.mode==='campaign'&&
   /^[a-z][a-z_0-9]*$/.test(g.key)&&g.page==='/'+g.key&&g.sizes?.includes(g.default)):[];
 if(!Array.isArray(games)||games.some(g=>!Object.hasOwn(gameViews,g.key)||!g.sizes?.includes(g.default)))
    throw Error('游戏资源已更新，请重新加载页面');
 registeredGames.clear();
 for(const g of games){
    registeredGames.set(g.key,g);
    gameNames[g.key]=esc(g.name);
 }
}
function defaultSeats(type){return registeredGames.get(type)?.default??(type==='millions'?5:9)}
function seatLabel(type){
 const sizes=registeredGames.get(type)?.sizes??(type==='millions'?[3,4,5,6,7,8]:[9,10,12]);
 return (sizes.length>1&&sizes.at(-1)-sizes[0]+1===sizes.length?`${sizes[0]} – ${sizes.at(-1)}`:sizes.join('、'))+' 人';
}
function skippable(type){return registeredGames.get(type)?.skippable??type==='millions'}

const arrangements=new Map();
const invitedSize=(sizes,count)=>sizes.find(n=>n>=count)??sizes.at(-1);
function chooseTable(type){
 const u=gameUI;
 if(type!==u.gameType){
    arrangements.set(u.gameType,{size:u.size,seats:u.seats});
    u.gameType=type;u.social=false;
    if(arrangements.has(type))Object.assign(u,arrangements.get(type));
    else if(u.invite){
       const sizes=registeredGames.get(type).sizes;
       u.seats=u.seats.slice();
       resizeTable(invitedSize(sizes,u.seats.length));
    }else dealSeats(defaultSeats(type));
 }
 u.page='setup';
}
function gameTile(type,ongoing,setup){
 const spec=gameViews[type],selected=setup&&gameUI.gameType===type,live=ongoing?.game_type===type;
 const legacy=state.table.catalog?.legacy;
 const action=live?'open':'setup';
 const label=live&&ongoing.requires_extension?'需要本机扩展':live?`返回房间 #${ongoing.id}`:ongoing?'其他对局进行中':legacy?'请重启本机服务':selected?'正在配置':'配置房间';
 return `<article class="gameTile ${spec.theme} ${selected||live?'selected':''}">
  <div class="wolfPoster">${spec.poster()}<div>
    <small>${spec.genre}　/　${seatLabel(type)}</small>
    <h2>${gameNames[type]}</h2><p>${spec.subtitle}</p>
    <button data-game="${action}" data-type="${type}" data-id="${live?ongoing.id:0}" aria-label="${gameNames[type]} · ${label}" ${(legacy&&!live)||(ongoing&&(!live||ongoing.requires_extension))?'disabled':''}>${label} ${icon('next',15)}</button>
   </div></div>
  <div class="lobbyTools">${live?'':`<small>${registeredGames.get(type)?.players?.length||0} 位成员可用</small>`}<button data-game="rules" data-type="${type}" aria-label="${gameNames[type]} · 玩法说明">${icon('help',15)}玩法说明</button></div>
 </article>`;
}
function campaignTiles(){
 return campaignEntries.map(entry=>{
   const {page,sizes}=entry;
   const count=sizes.length===1?sizes[0]:`${sizes[0]} – ${sizes.at(-1)}`;
   return `<article class="gameTile campaignTile">
    <div class="wolfPoster"><img src="${page}.svg" alt=""><div>
     <small>${esc(entry.genre)}　/　${esc(count)} 人</small>
     <h2>${esc(entry.name)}</h2><p>${esc(entry.description)}</p>
     <a href="${page}" aria-label="${esc(entry.name)} · 进入战役">进入战役 ${icon('next',15)}</a>
    </div></div>
    <div class="lobbyTools"><a href="${page}#shelf">${icon('history',15)}战役存档</a>
      <a href="${page}#rules">${icon('help',15)}玩法说明</a></div>
   </article>`;
 }).join('');
}
function lobby(){
 const {rooms,current,room,archive_error}=state.table;
 const ongoing=rooms.find(r=>r.id===current&&!r.read_only&&!['ended','damaged'].includes(r.status));
 const needsExtension=rooms.find(r=>r.id===room)?.requires_extension;
 const setup=gameUI.page==='setup'&&!ongoing&&!state.table.catalog?.legacy;
 if(!gameUI.seats.length)dealSeats(defaultSeats(gameUI.gameType));
 return `<div class="gamesHome">
 <div class="gameTitle"><div><small>AGENTBOARD / GAMES</small><h1>游戏大厅</h1></div>
 ${ongoing&&!ongoing.requires_extension?`<button class="returnRoom" data-game="open" data-id="${ongoing.id}">${tableLabel(ongoing)} · 返回 ${gameNames[ongoing.game_type]} #${ongoing.id} ${icon('next',14)}</button>`:''}</div>
 ${state.table.catalog?.legacy?'<p class="archiveWarning" role="status">请重启本机服务，刷新页面后再使用工作台成员开局。</p>':''}
 ${archive_error?`<section class="archiveWarning" role="status"><div><b>房间 #${room} ${needsExtension?'需要本机扩展':'的存档异常'}</b><p>${esc(archive_error)}</p></div><button data-game="backups">数据备份 ${icon('next',15)}</button></section>`:''}
 ${state.table.catalog?.legacy?'':globalThis.window?.AgentBoardAwayHost?.home()||''}
 <div class="gameTiles">${Object.keys(gameNames).map(t=>gameTile(t,ongoing,setup)).join('')}${campaignTiles()}</div>
 ${onlinePanel()}
 ${setup?setupForm():''}
 <div class="pastRooms"><h3>游戏房间 <small>${rooms.length}</small></h3>
 ${rooms.map(r=>`<button data-game="open" data-id="${r.id}"><i class="kindDot ${r.game_type==='millions'?'portDot':r.game_type==='beacon'?'beaconDot':''}"></i><b>#${r.id}　${gameNames[r.game_type]||'未知游戏'}</b><span>${r.size} 人 · ${when(r.created)}</span><strong>${esc(r.read_only?tableLabel(r):r.result||tableLabel(r))}</strong>${icon('next',16)}</button>`).join('')||'<p>开局后，房间和复盘记录会保存在这里。</p>'}</div>
 </div>`;
}
function gameSeat(p,member){
 const label=Array.from(p.name||'我')[0];
 const team=state.agents;
 const current=state.table.current===state.table.room&&!state.table.game?.read_only&&state.table.game?.status!=='ended';
 const profile=p.agent&&team&&Object.hasOwn(team,p.agent)&&team[p.agent];
 const photo=profile&&(member||current)&&profile.enabled&&(profile.avatar||profile.portrait);
 return `<div class="avatar humanSeat hue${p.id%5}" aria-hidden="true">${esc(label)}${photo?robot(p.agent):''}</div>`;
}
// If a local portrait has gone away, the visible name and seat survive the failed request.
for(const root of [gameEl,$('#insightDialog'),$('#noteDialog')]){
 root.addEventListener('error',e=>{if(e.target.matches?.('.humanSeat img'))e.target.remove()},true);
}
function seatLabels(members){
 if(typeof rosterLabels==='function')return rosterLabels(state.agents);
 // A standalone lobby may have only the table roster.
 const counts=new Map();
 for(const p of members)counts.set(p.name,(counts.get(p.name)||0)+1);
 return new Map(members.map((p,i)=>[p.id,counts.get(p.name)>1?p.name+' · 成员 '+(i+1):p.name]));
}
function seatFields(members){
 const u=gameUI,guests=guestOptions(),seated=new Set(u.seats);
 const labels=seatLabels(members);
 const choices=[['empty','待分配'],['','我 · 房主'],...guests,...members.map(p=>
    [memberSeat(p.id),labels.get(p.id)||p.name])];
 return `<div class="seatSetup">${u.seats.map((value,j)=>{
   const member=members.find(p=>p.id===seatMember(value));
   const guest=state.table.online.members.find(m=>'guest:'+m.id===value);
   const name=labels.get(member?.id)||member?.name||guest?.name||(value===null?u.hostName.trim()||'我':'');
   const options=choices.map(([k,label,offline])=>{
      const selected=k===(value??'');
      const used=k!=='empty'&&!selected&&seated.has(k||null);
      return `<option value="${esc(k)}"${selected?' selected':''}${offline||used?' disabled':''}>${esc(label)}${used?' · '+(u.seats.indexOf(k||null)+1)+' 号已选':''}</option>`;
   }).join('');
   return `<div class="tableSeat${value==='empty'?' vacant':''}">
     <label><span>${j+1} 号</span><select data-seat="${j}" aria-label="${j+1} 号玩家">${options}</select></label>
     <div class="seatIdentity">${value==='empty'?'':gameSeat({id:j+1,name,agent:member?.id},member)}
       ${value===null?`<input id="hostNickname" maxlength="16" value="${esc(u.hostName)}" placeholder="我的昵称" aria-label="房主游戏昵称">`:
         `<b>${esc(name||'等待入座')}<small>${member?'可用':guest?readyGuest(guest)?'已报名':guest.live?'待报名':'等待重连':'可选成员或朋友'}</small></b>`}</div></div>`;
 }).join('')}</div>`;
}
function seatProblem(){
 const u=gameUI;
 if(state.table.catalog?.legacy)return '请重启本机服务，刷新页面后再开局。';
 if(!registeredGames.get(u.gameType)?.sizes.includes(u.seats.length))return '请重新选择人数。';
 const allowed=new Set([null,...gamePlayers(),...state.table.online.members.filter(readyGuest).map(m=>'guest:'+m.id)]);
 const missing=u.seats.filter(k=>!allowed.has(k)).length;
 if(missing){
    const need=u.seats.filter(k=>k!==null&&!(isGuest(k)&&allowed.has(k))).length;
    return `还缺 ${missing} 位玩家。当前可用 ${gamePlayers().length} 位成员，按现有真人席位需要 ${need} 位。可选择成员、减少人数、自己参与或邀请朋友报名。`;
 }
 if(new Set(u.seats).size!==u.seats.length)return '每位玩家只能占一个席位，请重新选择。';
 if(u.seats.includes(null)){
    const name=u.hostName.trim();
    if(['法官','系统','上帝','港务局','灯塔站'].includes(name))return '这个昵称已保留，请更换昵称。';
    if(state.table.online.members.some(m=>m.name===name&&u.seats.includes('guest:'+m.id)))return '与朋友重名，请更换昵称。';
 }
 return '';
}
function costHint(count){
 if(!count)return '全真人对局，不调用模型。';
 const actions=gameUI.gameType==='beacon'?`三轮协作和复盘最多 ${count*7} 次调用`:
       gameUI.gameType==='millions'?`常规行动和复盘最多 ${count*19} 次调用，买退答复另计`:'可能产生数十次调用';
 return `本局有 ${count} 位 AI 成员，${actions}。失败重试另计，离开页面不会暂停。`;
}
function socialTable(seats){
 return !seats.some(isGuest)&&seats.filter(seatMember).length>=2;
}
function setupForm(){
 const u=gameUI,port=u.gameType==='millions',coop=u.gameType==='beacon',members=availableMembers();
 const options=(arr,selected)=>arr.map(([v,t])=>`<option value="${esc(v)}" ${v===selected?'selected':''}>${esc(t)}</option>`).join('');
 const count=u.seats.filter(seatMember).length,guests=u.seats.some(isGuest),problem=seatProblem();
 const canFill=u.seats.includes('empty')&&members.some(p=>!u.seats.includes(memberSeat(p.id)));
 const allowSocial=socialTable(u.seats);
 return `<section class="gameSetup ${port?'portTheme':coop?'beaconTheme':''}" aria-labelledby="setupTitle">
 <div class="gameRow"><h3 id="setupTitle" tabindex="-1">${gameNames[u.gameType]} · 房间设置</h3><button data-game="lobby">取消</button></div>
 ${u.invite?`<div class="gameRow choices">
    <label>邀约游戏<select id="inviteGame">${options([...registeredGames.keys()].map(k=>[k,gameNames[k]]),u.gameType)}</select></label>
    <button data-game="restore_invite">恢复邀约配置</button>
    <button data-game="plain_game">另开普通局</button>
    <p class="inviteHint">${u.originalInvite?.pledge?'原班成员点亮三座灯塔才算兑现。换人或换游戏请另开普通局。':'可更换游戏、人数和名单。确认开局后才会使用这份邀约。'}</p></div>`:''}
 <div class="gameRow choices">${coop?beaconUI.configuration(options):port?millionsUI.configuration(options):`
 <label>游戏配置<select id="deckSize">${options(Object.entries(boards).map(([k,d])=>[+k,k+' 人 · '+d]),u.size)}</select></label>
 <label>胜利条件<select id="winRule">${options([['屠边','屠边'],['屠城','屠城']],u.win)}</select></label>
 <label><input type="checkbox" id="electChief" ${u.chief?'checked':''}> 警长竞选</label>`}</div>
 <div class="gameRow seatChoices"><b>分配席位</b><button data-game="human" aria-pressed="${u.seats.includes(null)}">我参与</button>
 <button data-game="watch" aria-pressed="${!u.seats.includes(null)}">房主旁观</button>
 ${canFill?'<button data-game="fill">用成员补空位</button>':''}
 ${state.table.online.members.some(readyGuest)?'<button class="autoSeats" data-net="assign">为已报名的朋友安排座位</button>':''}</div>
 <p>当前可用 ${members.length} 位成员，一张角色卡限一席。${gameViews[u.gameType].tip}</p>
 ${seatFields(members)}
 ${!u.invite&&count?globalThis.window?.AgentBoardAwayHost?.seats()||'':''}
 <div class="socialChoice"><label><input type="checkbox" id="gameSocial" ${allowSocial&&u.social?'checked':''} ${allowSocial?'':'disabled'}>单机社交局</label>
 <small>${guests?'有在线朋友参与，本局不使用跨局印象。':count<2?'至少选择两位 AI 成员才能开启。':'允许成员参考自己对在场同伴的印象。默认关闭。'}</small></div>
 <div class="gameRow startGame"><small id="seatStatus" role="status">${problem||costHint(count)}</small>
 <button class="cta" data-game="create" aria-describedby="seatStatus" ${problem?'disabled':''}>创建房间并开始 ${icon('next',15)}</button></div></section>`;
}
function roster(g){
 const inspect=gameUI.god&&g.minds,tag=inspect?'button':'div';
 return `<div class="rosterTitle">玩家席位 <small>${g.players.filter(p=>p.alive).length} / ${g.players.length} 存活</small></div>
 <div class="wolfSeats">${g.players.map(p=>`<${tag} ${inspect?`data-insight="inspect" data-observer="${p.id}" title="查看 ${esc(p.name)} 的判断"`:''} class="wolfSeat ${p.alive?'':'out'} ${g.actor===p.id?'acting':''}">
 <span class="seatNum">${p.id}</span>${gameSeat(p)}${guestPresence(p)}<strong>${esc(p.name)}${p.id===g.chief?' ♛':''}</strong>
 <small class="${p.role==='狼人'?'isWolf':''}">${p.alive?esc(p.role||'暗牌'):'出局'+(p.role?' · '+esc(p.role):'')}</small></${tag}>`).join('')}</div>`;
}
const channelNames={public:'大群',wolves:'狼队密谈',dm:'法官私聊',audit:'法官记录',all:'全局日志'};
function eventCaption(g,r){
 return (r.author?r.author+' 号 '+g.players[r.author-1].name:'法官')+(r.to?' → '+r.to+' 号':'');
}
function gameLog(g,logs){
 return `<div class="auditList">${logs.map((r,j)=>`<div><small>#${j+1} · 第 ${r.day} ${g.game_type==='beacon'?'轮':'天'} · ${esc(r.period)} · ${channelNames[r.ch]}</small>
 <b>${esc(eventCaption(g,r))}</b> ${esc(r.text)}</div>`).join('')}</div>`;
}
function gameMessages(g){
 const ch=gameUI.channel;
 if(ch==='all')return gameLog(g,g.logs);
 const logs=g.logs.filter(r=>r.ch===ch);
 let out=logs.map(r=>{
   const p=r.author&&g.players[r.author-1];
   const report=g.game_type!=='beacon'&&g.report_end&&r===g.logs[g.report_end];
   return `<article class="wolfMsg ${p?'':'judge'}">
   ${p?gameSeat(p):`<div class="avatar">${icon('spark',18)}</div>`}
   <div><div class="gameMeta"><b>${esc(eventCaption(g,r))}</b><time>第 ${r.day} ${g.game_type==='beacon'?'轮':'天'} · ${esc(r.period)}　${when(r.ts).split(' ').at(-1)}</time></div>
   <div class="wolfBody">${esc(r.text)}</div>
   ${report?`<details class="report"><summary>查看全局行为日志 · ${g.report_end} 条</summary>${gameLog(g,g.logs.slice(0,g.report_end))}</details>`:''}</div>
   </article>`;
 }).join('');
 if(ch==='public'&&g.summary?.scores){
    out+=`<div class="results">${g.summary.scores.map(s=>`<div><b>${s.title}</b><strong>${s.winners.map(i=>i+' 号 '+esc(g.players[i-1].name)).join('、')}</strong>
    <small>${Object.entries(s.counts).map(([i,n])=>i+'号 '+n+'票').join('　')}</small></div>`).join('')}</div>`;
 }
 return out||'<div class="quietGame">当前频道暂无消息</div>';
}
function uNoteLabel(){return gameUI.thought?'我的判断 · 已暂存':'我的判断'}
function afterpartyNotice(){
 if(state.table.catalog?.legacy)return '请重启本机服务，刷新页面后再打开赛后活动。';
 return typeof openAfterparty==='function'?'':'散场页面未加载，请刷新后重试。';
}
function completion(g){
 const {room,reviews=[]}=state.table;
 const distinct=new Set(g.players.map(p=>p.agent).filter(id=>typeof id==='string'&&id)).size;
 const reason=afterpartyNotice()||(distinct<2?'至少两位不同的 AI 成员共同参与，才能记下共同经历。':
    g.game_type&&g.game_type!=='wolf'&&!g.ledger.length?'本局没有已结算的轮次。':'');
 const suggestions=reviews.filter(r=>r.room===room).map(r=>{
    const p=g.players.find(p=>p.agent===r.agent);
    return p?`<article><b>${p.id} 号 · ${esc(p.name)}　第 ${r.round} 轮</b><p>${esc(r.body)}</p>
       <button data-game="confirm_review" data-seat-id="${p.id}" data-room="${room}" data-version="${r.rev}">记入本人角色卡</button></article>`:'';
 }).join('');
 return `<div class="gameRow gameFoot"><b>${esc(g.result)}</b>
  ${g.game_type==='millions'?'<button data-channel="ledger">查看分账</button>':''}
  ${reason?`<small>${reason}</small>`:`<button data-game="chat">聊聊这一局</button><button data-game="interview">赛后采访</button>
     <button data-game="album">回忆相册</button><button data-game="invite">再来一局</button>`}
  <button data-game="lobby">${reason?'返回大厅':'稍后再说'}</button>
  ${suggestions?`<details class="reviewChoices"><summary>个人复盘建议 · 仅房主可见</summary><p>确认后将保存为该成员的自记，可在角色卡中修改或遗忘。</p>${suggestions}</details>`:''}</div>`;
}
function afterTable(action){
 const {game:g,room}=state.table;
 if(!g||g.status!=='ended'||gameUI.room!==room||gameUI.page!=='room')return;
 const notice=afterpartyNotice();
 if(notice)return notify(notice);
 const type=g.game_type||'wolf';
 const round=type==='wolf'?1:gameUI.ledgerRound||g.ledger.at(-1)?.round;
 const interview=action==='chat'||action==='interview';
 return openAfterparty({room,round,game_type:type,tab:interview?'interview':action,...(interview?{intent:action}:{})});
}
function confirmReview(button){
 const {game,room,reviews=[]}=state.table,d=button.dataset;
 if(game?.status!=='ended'||gameUI.room!==room||gameUI.page!=='room'||+d.room!==room)return;
 const id=game.players.find(p=>p.id===+d.seatId)?.agent;
 const row=reviews.find(r=>r.agent===id&&r.room===room&&r.rev===+d.version);
 if(!row){notify('这条建议已变化，请刷新后再确认。');return}
 return gamePost('confirm_review',{room,agent:id,rev:row.rev});
}
function gameAction(g){
 const a=g.action;
 if(g.status==='ended')return completion(g);
 if(g.paused)return `<div class="waiting">${esc(g.error||'游戏已暂停，可以随时继续。')}</div>`;
 if(!a){
    const note=g.game_type==='beacon'&&g.result?'正在独立复盘 · '+g.rated+' / '+g.total:g.result?'正在评选 MVP 和背锅位 · '+g.rated+' / '+g.total:
        g.me&&!g.players[g.me-1].alive?'已出局 · 仅可旁观':(g.actor?g.actor+' 号正在行动':'法官正在主持')+' · '+g.phase;
    return `<div class="waiting"><i></i>${esc(note)}</div>`;
 }
 const opts=Object.entries(a.options).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('');
 return `<form id="playMove" class="playerAction">
 <div class="gameRow"><b>轮到你 · ${a.title}</b><button type="button" class="makeNote" data-insight="note">${uNoteLabel()}</button><small>${a.op==='plan'?'仅狼队可见':a.speech?'发至大群':'提交给法官'}</small></div>
 ${a.speech?`<textarea aria-label="本轮发言" rows="2" maxlength="500" placeholder="${a.op==='last'?'留下最后一段话…':'输入发言…'}">${esc(gameUI.draft)}</textarea>`:''}
 <div class="gameRow"><select required aria-label="行动选择"><option value="" ${a.speech?'':'selected'} disabled>选择行动</option>${opts}</select>
 <button class="cta">确认提交</button></div></form>`;
}

function modelRunHint(g){
 const use=state?.table?.usage;
 const hidden=use?.hidden||(!gameUI.god&&(g.game_type||'wolf')==='wolf'&&g.status==='playing');
 const detail=hidden?'揭晓后可见':use?.warning?'统计提示':`${use?.total?.calls??0} 次`;
 const button=`<button data-game="usage">${icon('database',15)}本局用量${use?' · '+detail:''}</button>`;
 return g.read_only?button:button+runExplanation(g);
}
function runExplanation(g){
 if(g.status==='ended'||!g.players.some(p=>p.agent))return '';
 if(!g.paused)return '<small>离开页面后仍会调用模型，暂停可中断当前请求。</small>';
 if(g.game_type==='beacon'&&g.status==='scoring')return '<small>点灯结果已确定，可继续或跳过剩余复盘。</small>';
 const locked=g.game_type==='millions'&&g.status==='scoring';
 return '<small>'+(locked?'排名已确定。可继续复盘，或保留现有结果并跳过剩余复盘。':'对局已暂停，当前不调用模型。')+'</small>';
}
function activeGuests(g){
 return g.status!=='ended'&&state.table.room===state.table.current&&state.table.online.members.some(m=>m.seat);
}
function guestControls(g){
 const net=state.table.online;
 if(!activeGuests(g))return '';
 const pending=net.network?.pendingSeats?.length??net.members.filter(m=>m.seat&&!m.live&&g.players[m.seat-1]?.alive).length;
 const message=!['ready','starting','verifying'].includes(net.phase)?
     '联机已关闭。请重新开启并给每位朋友发送专属重连链接。':
     pending?(net.reconnect?'线路已变更，请为待重连的玩家发送新链接。':'有朋友离线。可在联机管理中发送专属重连链接。'):'';
 return '<button data-net="manage">管理联机玩家</button>'+(message?'<small>'+message+'</small>':'');
}
function roomScreen(g){
 const u=gameUI,me=g.players[g.me-1],full=u.god||g.result;
 const channels=['public'];
 if(full||me?.role==='狼人')channels.push('wolves');
 if(full||me)channels.push('dm');
 if(full)channels.push('all');
 const turn=state.table.room+':'+(g.action?.turn_key||g.rev);
 if(u.lastTurn!==turn){
    restoreHostDraft(g,turn);
    if(g.action)u.channel=g.action.op==='plan'||g.action.op==='kill'?'wolves':
         ['brew','check'].includes(g.action.op)?'dm':'public';
    if(g.result&&!u.done){u.channel='public';u.done=true}
 }
 if(!channels.includes(u.channel))u.channel='public';
 const active=g.status!=='ended';
 const status=g.result?g.status==='ended'?'已结束':'赛后评选':'第 '+g.day+' 天 · '+g.period;
 const controls=`<div class="tableControls">
 <label class="godLabel"><span>上帝模式</span><input type="checkbox" id="godView" ${u.god?'checked':''}></label>
 <small>${u.god?'已开启身份透视和全局日志，仅本机可见。':'关闭时按本人权限显示，终局自动揭晓。'}</small>
 ${tableInsights.controls(g)}
 <button data-game="rules">${icon('help',15)}玩法说明</button>
 ${guestControls(g)}
 ${modelRunHint(g)}
 ${g.status==='playing'?'<button class="endGame" data-game="finish">提前结算</button>':''}</div>`;
 return `<div class="tableScreen">
 <div class="gameTop"><button data-game="lobby" title="游戏大厅">${icon('games',17)} 游戏大厅</button><b>狼人杀 <span>#${state.table.room}</span></b>
 <span class="phaseTag">${g.paused?'已暂停 · ':''}${status}</span>
 <button class="seatToggle" data-game="seats">${icon('group',16)}${u.roster?'对话':'席位'}</button>
 ${active?`<button class="playPause" data-game="${g.paused?'resume':'pause'}">${g.paused?'继续':'暂停'}</button>`:''}</div>
 <div class="gameStage ${u.roster?'showSeats':''}">
 <div class="playersSide">${roster(g)}<div class="mobileControls">${controls.replace('id="godView"','id="godMobile"')}</div></div>
 <div class="gameCenter">
 <div class="channelRow">${channels.map(k=>`<button data-channel="${k}" aria-pressed="${k===u.channel}">${channelNames[k]}${k==='dm'&&g.logs.filter(r=>r.ch==='dm').length?`<sup>${g.logs.filter(r=>r.ch==='dm').length}</sup>`:''}</button>`).join('')}</div>
 <div id="wolfChat" tabindex="0" aria-label="${channelNames[u.channel]}">${gameMessages(g)}</div>
 ${gameAction(g)}</div>
 <div class="controlSide">
 <div class="gameBanner">${forest()}<small>狼人杀　/　${g.players.length} 人</small><h3>${status}</h3></div>
 ${activeGuests(g)?'<div class="roomNet">'+networkSummary()+'</div>':''}
 <div class="tableFacts"><b>${me?g.me+' 号 · '+me.role:'观战席'}</b><span>${boards[g.players.length]}</span><span>${g.win} · ${g.sheriff?'警长竞选':'无警长'} · 暗牌</span></div>
 ${controls}</div>
 </div></div>`;
}
let pendingGameRefresh=null,roomConfirmation=null;
function closeGameDialog(){
 const d=$('#gameDialog');
 if(d?.open)d.close();
 roomConfirmation=null;
}
function confirmRoomAction(d,action){
 const {room,game}=state.table,type=game.game_type||'wolf';
 const valid=()=>{
   const table=state?.table,g=table?.game;
   if(!g||gameUI.page!=='room'||gameUI.room!==room||room!==table.room||room!==table.current)return false;
   if((g.game_type||'wolf')!==type)return false;
   if(action==='resume')return table.away_capped===true&&g.paused&&g.status!=='ended';
   if(action==='finish')return g.status==='playing';
   return action==='skip_review'&&skippable(type)&&g.status==='scoring';
 };
 roomConfirmation=valid;
 d.querySelector('#cancelFinish').onclick=closeGameDialog;
 d.querySelector('#confirmFinish').onclick=()=>{
    if(!d.open||roomConfirmation!==valid)return;
    closeGameDialog();
    if(!valid()){notify('房间或阶段已变化，请重新确认');return}
    gameUI.roster=false;
    if(action==='resume')gamePost(action,{allow_regular_calls:true});
    else gamePost(action);
 };
}
function confirmRegularCalls(){
 const d=$('#gameDialog');
 d.innerHTML='<div class="bar">继续这局游戏？</div>'+
   '<p>本次授权的游戏调用已用完。继续后将按普通牌桌规则调用模型，费用由你承担，原来的调用上限不再生效。</p>'+
   '<div class="cardActions"><button id="cancelFinish" autofocus>保持暂停</button>'+
   '<button class="cta" id="confirmFinish">同意计费并继续</button></div>';
 confirmRoomAction(d,'resume');
 d.showModal();
}
function setupFocus(){
 if(typeof document==='undefined')return;
 const el=document.activeElement;
 if(!el?.closest('.gameSetup'))return;
 const selector=el.id?'#'+el.id:el.dataset.seat!=null?`[data-seat="${el.dataset.seat}"]`:
    el.dataset.game?`[data-game="${el.dataset.game}"]`:null;
 const start=el.selectionStart,end=el.selectionEnd;
 return ()=>{
    const next=selector&&$('.gameSetup')?.querySelector(selector);
    next?.focus({preventScroll:true});
    if(start!=null)next?.setSelectionRange(start,end);
 };
}
function renderGames(){
 const u=gameUI,{room,game,catalog}=state.table;
 const restoreFocus=setupFocus(),prefill=u.prefill,replay=u.replay;
 if(catalog)registerGameTypes(catalog.games||[],catalog.campaigns);
 if(prefill)applyPrefill(prefill);
 syncOnlineMembers();
 if(!socialTable(u.seats))u.social=false;
 if(u.page==='auto')u.page=game&&!game.read_only&&game.status!=='ended'?'room':'lobby';
 if(u.page==='room')u.room=room;
 if(u.lastRoom!==room){
    closeGameDialog();
    gameEl.scrollTop=0;
    Object.assign(u,{lastRoom:room,done:false,ledgerRound:0,channel:'public',lastTurn:'',god:false,roster:false});
 }
 if(roomConfirmation&&!roomConfirmation())closeGameDialog();
 if(!u.god&&game?.minds){
    // Never paint an old omniscient response into a newly selected room.
    gameEl.replaceChildren();tableInsights.sync();refresh(true);return;
 }
 if(replay)selectReplay(replay,game);
 const old=$('#wolfChat'),top=old?.scrollTop||0,keep=old&&old.scrollHeight-old.clientHeight-top>80;
 const prev=gameEl.dataset.channel,reportOpen=$('.report')?.open,reviewOpen=$('.reviewChoices')?.open;
 const seatScroll=$('.playersSide')?.scrollTop||0,controlScroll=$('.controlSide')?.scrollTop||0;
 const inRoom=u.page==='room'&&game;
 
 const port=game?.game_type==='millions';
 gameEl.innerHTML=inRoom?gameViews[game.game_type||'wolf'].room(game):lobby();
 if(inRoom&&game.read_only){
    const blocked=['resume','pause','finish','skip_review'].map(action=>`[data-game="${action}"]`);
    gameEl.querySelectorAll([...blocked,'[data-bid-preference]','#playMove'].join(',')).forEach(node=>node.remove());
    const phase=gameEl.querySelector('.phaseTag');
    if(phase)phase.textContent='旧档只读';
    const center=gameEl.querySelector('.gameCenter');
    const warning=center.querySelector('.waiting')||document.createElement('p');
    warning.className='archiveWarning';
    warning.setAttribute('role','status');
    warning.textContent='此旧档的同一成员占用了多个席位。可查看记录，请返回大厅用不同成员另开新局。';
    if(!warning.parentNode)center.append(warning);
 }
 // Older hosts still open their own memory dialog without the afterparty script.
 if(inRoom&&typeof bondsUI!=='undefined'&&(catalog?.legacy||!afterpartyNotice()))bondsUI.gameButton(game,room);
 if(typeof usagePanel!=='undefined')usagePanel.sync();
 tableInsights.sync();
 if(pendingGameRefresh&&pendingGameRefresh.previous!==state.table){
    pendingGameRefresh=null;
    u.busy=false;gameEl.inert=false;gameEl.classList.remove('busy');
 }
 gameEl.dataset.channel=room+':'+u.channel;
 if(!inRoom){
    if(prefill)focusSetup();
    else restoreFocus?.();
    return;
 }
 if(reviewOpen&&prev===gameEl.dataset.channel&&$('.reviewChoices'))$('.reviewChoices').open=true;
 const chat=$('#wolfChat'),form=$('#playMove');
 // Build dynamic controls before measuring the bottom of the message list.
 if(form&&port)millionsUI.bind(game,form);
 if(reportOpen&&$('.report')&&prev===gameEl.dataset.channel)$('.report').open=true;
 chat.scrollTop=u.channel==='ledger'?(prev===gameEl.dataset.channel?top:0):keep&&prev===gameEl.dataset.channel?top:chat.scrollHeight;
 if(replay){
    const focus=game.game_type==='beacon'?$(`[data-voyage="${replay.round}"]`):chat;
    (focus||chat).focus({preventScroll:true});
    if(focus&&focus!==chat)focus.scrollIntoView({block:'nearest'});
 }
 $('.playersSide').scrollTop=seatScroll;
 if($('.controlSide'))$('.controlSide').scrollTop=controlScroll;
 if(form&&!port){
    const pick=form.querySelector('select');
    if(u.chosen)pick.value=u.chosen;
    else if(game.action.speech)pick.value='say';
    form.onsubmit=e=>{
       e.preventDefault();
       if(pick.value==='say'&&!u.draft.trim()){notify(game.game_type==='beacon'?'请先填写本轮协商内容':'请填写发言，或选择跳过');return}
       gamePost('move',{choice:pick.value,text:pick.value==='say'?u.draft:'',...u.thought});
    };
 }
}
function focusSetup(){
 $('#setupTitle')?.focus({preventScroll:true});
 $('.gameSetup')?.scrollIntoView({block:'start'});
}
function createTable(){
 const u=gameUI,problem=seatProblem();
 if(problem){notify(problem);return}
 const social=u.social&&socialTable(u.seats);
 const data={game_type:u.gameType,seats:u.seats.map(seatRequest),current:state.table.current||0,social};
 if(u.seats.includes(null))data.host_name=u.hostName.trim();
 if(u.gameType==='wolf')Object.assign(data,{win:u.win,sheriff:u.chief});
 if(u.gameType==='millions')Object.assign(data,{no_repeat:u.noRepeat,random_leader:u.randomLeader});
 if(u.invite)data.invite=u.invite;
 return gamePost('new',data);
}
let tableRequest;
function tableCommand(action,extra){
 if(state.table.game?.read_only&&action!=='new')throw Error('旧档只读，请返回大厅另开新局。');
 if(action!=='new'&&action!=='confirm_review')return {action,agent,room:state.table.room,rev:state.table.game?.rev,...extra};
 const key=JSON.stringify([action,extra]);
 if(tableRequest?.key!==key)tableRequest={key,id:newRequestId()};
 return {action,...extra,request_id:tableRequest.id};
}
async function gamePost(action,extra={}){
 const u=gameUI;
 if(u.busy)return;
 u.busy=true;gameEl.inert=true;
 gameEl.classList.add('busy');
 try{
    const command=tableCommand(action,extra);
    const {room}=await api('game',command);
    if(command.request_id)tableRequest=null;
    if(action==='confirm_review'){notify('已记入该成员的角色卡');return}
    u.page='room';u.room=room;
    if(action==='new'){
       u.god=false;u.roster=false;gameEl.scrollTop=0;
       u.invite=u.originalInvite=null;u.social=false;u.seats=[];arrangements.clear();
    }
    if(action==='move'||action==='finish'){
       u.draft='';u.chosen='';u.sealPrice='';u.thought=null;
       try{sessionStorage.removeItem(draftStorage)}catch{}
    }
 }catch(err){notify(err.message)}
 finally{
    // refresh() catches transport failures. Leave the old form inert until
    // a successful refresh or later poll renders a replacement snapshot.
    pendingGameRefresh={previous:state?.table};
    stamp='';
    await refresh(true);
 }
}
async function changeBidPreference(enabled){
 const t=state.table,g=t?.game,p=g?.preference;
 if(gameUI.busy||!p||g.read_only||g.game_type!=='millions'||g.status!=='playing'||t.current!==t.room||
    t.room!==gameUI.room||gameUI.page!=='room'||typeof enabled!=='boolean')return;
 return gamePost('preference',{round:p.round,version:p.version,enabled});
}
function wolfDialog(finish){
 const d=$('#gameDialog');
 d.innerHTML=`<div class="bar">${finish?'提前结算':'狼人杀 · 玩法说明'}<button class="icon" aria-label="关闭">${icon('x')}</button></div>
 ${finish?`<p>本局将以平局结束，公开身份和全局日志，并调用每个 Agent 席投票评选。确定继续吗？</p>
 <div class="cardActions"><button id="cancelFinish">取消</button><button id="confirmFinish" class="cta">确认结算</button></div>`:`
 <h4>席位和阵营</h4><p>每个席位独立游戏，可由房主、受邀朋友或已接入的 Agent 扮演。好人消灭所有狼人获胜。屠边时，狼人淘汰全部村民或全部神职即可获胜，屠城则须淘汰所有好人。</p>
 <h4>夜晚</h4><p>狼队依次密谈，随后各自暗投，得票最多者成为刀口，同票随机。可自刀、空刀。女巫解药、毒药各一瓶，一夜最多用一瓶，不可自救。预言家查验结果仅由法官私发。</p>
 <h4>白天</h4><p>可选首日竞选、退水及警下投票。警长决定顺序、持 1.5 票，出局前可移交或撕徽。轮流发言，狼人可在日常发言和放逐 PK 时自爆。放逐平票先 PK，再由其余人复投，仍平则无人出局。</p>
 <p>猎人遭刀或放逐可开枪，被毒不能开枪。白痴首次被放逐可翻牌免死，随后失去投票权。白天出局及首夜遇害有一次遗言机会，之后退出。出局 Agent 不再参与，终局后一起评选。</p>
 <h4>玩家与记忆</h4><p>每位成员使用工作台的角色卡，一局只占一个席位。身份牌每局重新分配。真人可随行动选填判断，只有自己和开启上帝模式的房主能查看。判断只在本局保留。</p>
 <h4>旁观与评选</h4><p>在控制区或窄屏的「席位」里开关上帝模式。私信、密谈与行动日志将在终局公开。每个 Agent 席各投一票 MVP 和背锅位，可自投，最高票并列当选。</p>
 <a href="https://bg.qumengs.com/zh/lrs" target="_blank" rel="noopener noreferrer">查看参考规则 ↗</a>`}`;
 d.querySelector('.icon').onclick=()=>d.close();
 if(finish)confirmRoomAction(d,'finish');
 d.showModal();
}
gameEl.addEventListener('input',e=>{
 if(e.target.matches('#playMove textarea')){gameUI.draft=e.target.value;saveHostDraft()}
 if(e.target.id==='hostNickname'){
    const u=gameUI;
    u.hostName=e.target.value;
    e.target.previousElementSibling.textContent=Array.from(u.hostName.trim()||'我')[0];
    const problem=seatProblem();
    $('#seatStatus').textContent=problem||costHint(u.seats.filter(seatMember).length);
    $('[data-game="create"]').disabled=!!problem;
 }
});
gameEl.addEventListener('change',e=>{
 const u=gameUI,el=e.target;
 if(el.id==='replaySeat')return;
 if(el.matches('#playMove select')&&state.table.game?.game_type==='millions')return;
 if(el.matches('#playMove select')){u.chosen=el.value;saveHostDraft();return}
 if(el.id==='hostNickname')return;
 if(el.matches('#godView,#godMobile')){
    u.god=el.checked;
    if(!u.god){
       stamp='';
       const side=$('.playersSide'),pos=side?.scrollTop||0;
       gameEl.replaceChildren();tableInsights.sync();
       refresh(true).then(()=>{if($('.playersSide'))$('.playersSide').scrollTop=pos});
       return;
    }
    refresh(true);return;
 }
 if(el.id==='deckSize'){resizeTable(+el.value);if(u.gameType==='wolf')u.chief=u.size>9}
 if(el.id==='inviteGame')chooseTable(el.value);
 if(el.id==='noRepeat')u.noRepeat=el.checked;
 if(el.id==='randomLeader')u.randomLeader=el.checked;
 if(el.id==='gameSocial')u.social=el.checked;
 if(el.id==='electChief')u.chief=el.checked;
 if(el.id==='winRule')u.win=el.value;
 if(el.dataset.seat!==undefined){
    const idx=+el.dataset.seat;
    const next=el.value||null;
    if(next!=='empty'&&u.seats.includes(next)&&u.seats[idx]!==next)notify('每位玩家只能占一个席位');
    else u.seats[idx]=next;
 }
 renderGames();
});
gameEl.addEventListener('click',e=>{
 const b=e.target.closest('button');
 if(!b||gameUI.busy||!state.table)return;
 const {game:action,channel,id}=b.dataset,u=gameUI;
 if(channel){u.channel=channel;renderGames();return}
 if(!action)return;
 if(action==='usage'){usagePanel.open();return}
 if(action==='backups'){$('#backups').click();return}
 if(['chat','interview','album','invite'].includes(action)){afterTable(action);return}
 if(action==='confirm_review'){confirmReview(b);return}
 if(action==='open'||action==='lobby'){
   if(action==='lobby'&&u.page==='setup')u.invite=u.originalInvite=null;
   openGamePage(action==='open'?'room':'lobby',+id||0);return;
 }
 if(action==='setup'){
    if(state.table.catalog?.legacy)return;
    chooseTable(b.dataset.type||'wolf');
 }
 if(action==='plain_game'&&u.invite){u.invite=u.originalInvite=null;renderGames();return}
 if(action==='restore_invite'&&u.originalInvite)applyPrefill(u.originalInvite);
 if(action==='fill')fillSeats();
 if(action==='watch'||action==='human')toggleHost(action==='human');
 if(action==='seats')u.roster=!u.roster;
 if(action==='create'){createTable();return}
 if(action==='resume'&&state.table.away_capped){confirmRegularCalls();return}
 if(action==='pause'||action==='resume'){gamePost(action);return}
 if(action==='skip_review'){
    const kind=state.table.game?.game_type;
    if(skippable(kind)&&state.table.game.status==='scoring')gameViews[kind].dialog('skip_review');
    return;
 }
 if(action==='rules'||action==='finish'){
    roomConfirmation=null;
    const type=b.dataset.type||state.table.game?.game_type;
    gameViews[type||'wolf']?.dialog(action==='finish');
    return;
 }
 renderGames();
 if(action==='setup')focusSetup();
});
