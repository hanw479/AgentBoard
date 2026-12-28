'use strict';
const beaconUI=(()=>{
const job=code=>code==='power'?'供能':code==='focus'?'校光':'待分配';
function lighthouse(){
 return `<svg viewBox="0 0 380 218" class="lightArt" aria-hidden="true">
 <defs>
 <linearGradient id="duskSky" x2="0" y2="1"><stop stop-color="#402853"/><stop offset=".42" stop-color="#ba6464"/><stop offset=".82" stop-color="#ffb974"/></linearGradient>
 <linearGradient id="signalLight"><stop stop-color="#fff3ac" stop-opacity="0"/><stop offset="1" stop-color="#fff6c5" stop-opacity=".9"/></linearGradient>
 </defs>
 <path fill="url(#duskSky)" d="M0 0H380V218H0Z"/>
 <circle cx="304" cy="128" r="47" fill="#ffc47b" opacity=".37"/>
 <circle cx="304" cy="128" r="36" fill="#ffe1a1"/>
 <path fill="#4d345b" opacity=".6" d="M0 94L38 60 92 111 136 81 208 132 260 120 301 142 365 122 380 124V180H0Z"/>
 <path fill="#592f50" d="M0 149H380V218H0Z"/>
 <path fill="none" stroke-linecap="round" stroke="#fcab79" stroke-width="3" d="M164 154H256M310 155H344M130 161H223M277 163H328M292 169H336M334 183H360M248 157H286M221 173H245M358 167H379M360 157H368"/>
 <path fill="url(#signalLight)" d="M55 13L274 60V69L55 131Z"/>
 <path fill="#ffcf83" opacity=".3" d="M274 60V69L380 100V37Z"/>
 <path fill="#31243f" d="M234 168L256 143 264 70H284L294 144 319 151 345 181 380 191V218H140L192 193Z"/>
 <path fill="#ffe7b9" d="M267 75H282L290 145H262Z"/>
 <path fill="#d89a75" d="M267 75H274L273 145H262Z"/>
 <path fill="#a33f44" d="M266 88H284L285 100H265ZM263 116H286L288 130H262Z"/>
 <path fill="#39223d" d="M259 71H289V77H259ZM261 55L274 43 287 55V58H261ZM264 58H284V70H264Z"/>
 <path stroke="#34223b" stroke-width="2" d="M274 44V33M274 35L284 38 274 40Z"/>
 <path fill="#fff7b9" d="M266 58H282V70H266Z"/>
 <circle cx="274" cy="64" r="15" fill="#ffe06d" opacity=".45"/>
 <path stroke="#37263d" stroke-width="3" d="M276 81V86M277 107V114M277 134V143"/>
 <path fill="#302341" d="M236 129L248 119 262 128V144H236Z"/>
 <path fill="#ffc765" d="M243 130H248V137H243ZM251 130H256V137H251Z"/>
 <path stroke="#342542" stroke-width="2" fill="none" d="M209 53q7-2 10 2 2-7 10-8M195 65q5-4 9 1 1-6 7-6M326 82q3-3 8 1 3-7 9-7"/>
 <path stroke="#ffdc99" stroke-width="2" d="M305 23v8m-4-4h8m45 8v7m-4-4h8m-128-16v7m-3-4h6"/>
 <path fill="#241d37" d="M84 218L157 191 193 203 237 175 260 176 283 155 307 169 329 188 354 189 380 204V218Z"/>
 </svg>`;
}
function configuration(options){
 const sizes=registeredGames.get('beacon').sizes.map(n=>[n,`${n} 人 · 三轮合作`]);
 return `<label>参与人数<select id="deckSize">${options(sizes,gameUI.size)}</select></label>
  <small>每轮先协商，再秘密贡献。点亮两座灯塔即可全队获胜。</small>`;
}
function seats(g){
 const inspect=gameUI.god&&g.minds,tag=inspect?'button':'div';
 return `<div class="rosterTitle">维修队 <small>${g.players.length} 人</small></div>
 <div class="wolfSeats">${g.players.map(p=>{
   const sub=p.choice?'已选'+job(p.choice):p.submitted?'已提交':p.id===g.leader?'本轮首席':'';
   return `<${tag} class="wolfSeat ${p.id===g.actor?'acting':''}" ${inspect?`data-insight="inspect" data-observer="${p.id}" aria-label="查看 ${esc(p.name)} 的判断"`:''}>
      ${gameSeat(p)}${guestPresence(p)}<div><strong>${p.id} · ${esc(p.name)}${p.id===g.me&&p.name!=='我'?'（我）':''}</strong>
      <small>${[p.specialty?'擅长'+job(p.specialty):'',sub].filter(Boolean).join(' · ')||'协作队员'}</small></div>
      </${tag}>`;
 }).join('')}</div>`;
}
function ledger(g){
 if(!g.ledger.length)return '<div class="quietGame">各席提交后，将在这里公布本轮总点数。</div>';
 return `<div class="lightLog">${g.ledger.map(row=>`<section data-voyage="${row.round}" tabindex="-1"><div><strong>${row.round} · ${esc(row.station.name)}</strong>
 <b>${row.success?'已点亮':'未点亮'}</b></div>
 <p>供能 ${row.power} / ${row.station.power} 点　校光 ${row.focus} / ${row.station.focus} 点</p></section>`).join('')}
 ${g.result?`<strong>${esc(g.result)}</strong>`:''}</div>`;
}

function room(g){
 const u=gameUI,me=g.players[g.me-1],active=g.status!=='ended',net=state.table.online;
 const turn=state.table.room+':'+(g.action?.turn_key||g.rev);
 if(u.lastTurn!==turn){
    restoreHostDraft(g,turn);
    if(g.action||g.result&&!u.done)u.channel='public';
    if(g.result)u.done=true;
 }
 const tabs={public:'公开协商',...(me||u.god?{dm:'私人通知'}:{}),ledger:'航程',...(u.god?{all:'全局日志'}:{})};
 if(!Object.hasOwn(tabs,u.channel))u.channel='public';
 const status=g.status==='ended'?'已结束':g.paused?'已暂停':g.status==='scoring'?'复盘中':g.period;
 const online=active&&net.members?.some(m=>m.seat);
 const controls=`<div class="tableControls">
   <label class="godLabel"><span>上帝模式</span><input type="checkbox" id="godView" ${u.god?'checked':''}></label>
   <small>${u.god?'仅房主可见全队专长、选择、私信与判断。':'公开记录只包含每轮合计。开启后可查看全队分工和个人判断。'}</small>
   ${tableInsights.controls(g)}
   <button data-game="rules" data-type="beacon">${icon('help',15)}玩法说明</button>
   ${online?`<div class="roomNet">${esc(networkSummary())}</div><button data-net="manage">管理联机玩家</button>`:''}
   ${modelRunHint(g)}
   ${g.status==='playing'?'<button class="endGame" data-game="finish">提前结束</button>':g.status==='scoring'?'<button class="endGame" data-game="skip_review">跳过剩余复盘</button>':''}
 </div>`;
 return `<div class="tableScreen beaconRoom">
 <div class="gameTop"><button data-game="lobby">${icon('games',17)} 游戏大厅</button><b>灯塔接力 <span>#${state.table.room}</span></b>
 <span class="phaseTag">${esc(status)}</span>
 <button class="seatToggle" data-game="seats">${icon('group',16)}${u.roster?'对话':'席位'}</button>
 ${active?`<button class="playPause" data-game="${g.paused?'resume':'pause'}">${g.paused?'继续':'暂停'}</button>`:''}</div>
 <div class="gameStage ${u.roster?'showSeats':''}">
 <div class="playersSide">${seats(g)}<div class="mobileControls">${controls.replace('id="godView"','id="godMobile"')}</div></div>
 <div class="gameCenter">
 <section class="lightMission">
  <div><strong>第 ${g.round} / 3 轮 · ${esc(g.station.name)}</strong><span>已点亮 ${g.lit} 座</span></div>
  <div><span>供能 <b>${g.station.power}</b> 点　校光 <b>${g.station.focus}</b> 点</span>
   <span>${me?`${g.me} 号 · 擅长${job(me.specialty)}`:'观战席'}${u.god?' · 透视':''}</span></div>
 </section>
 <div class="channelRow">${Object.entries(tabs).map(([k,t])=>`<button data-channel="${k}" aria-pressed="${u.channel===k}">${t}</button>`).join('')}</div>
 <div id="wolfChat" tabindex="0" aria-label="${tabs[u.channel]}">${u.channel==='ledger'?ledger(g):gameMessages(g)}</div>
 ${gameAction(g)}</div>
 <div class="controlSide"><div class="gameBanner">${lighthouse()}<small>灯塔接力　/　${g.players.length} 人</small><h3>${esc(g.station.name)}</h3></div>
 <div class="tableFacts"><b>三站点亮两座</b><span>擅长项贡献 2 点，另一项贡献 1 点。供能和校光必须分别达标。</span>
 <span>本轮由 ${g.leader} 号带队</span></div>${controls}</div></div></div>`;
}
function dialog(action){
 const d=$('#gameDialog'),skip=action==='skip_review';
 d.innerHTML=`<div class="bar">${skip?'跳过剩余复盘':action?'提前结束本局':'灯塔接力 · 玩法说明'}<button class="icon" aria-label="关闭">${icon('x')}</button></div>
 ${action?`<p>${skip?'保留已公布的点灯结果和完成的复盘。不再请求剩余队员复盘。':'本局立即结束，不计胜负，不再调用模型复盘。已完成的各轮记录仍可查看。'}</p>
 <div class="cardActions"><button id="cancelFinish">取消</button><button id="confirmFinish" class="cta">${skip?'确认跳过':'结束本局'}</button></div>`:`
 <h4>三轮点亮至少两座灯塔</h4><p>2 至 6 位队员同队行动。每轮从轮值首席开始，每人公开发言一次，然后各自秘密选择供能或校光。三轮全部完成后结算。</p>
 <h4>协商分工</h4><p>每轮法官私发一项专长。选擅长的任务贡献 2 点，另一项贡献 1 点。供能和校光同时达标才算点亮，多出的点数无法转用。必要时可约定让一位队员改做另一项。</p>
 <h4>举个例子</h4><p>若目标为供能 3 点、校光 2 点，两人擅长校光，一人擅长供能。让一位校光队员改做供能，合计正好是 3 点和 2 点。</p>
 <h4>隐私和复盘</h4><p>航程只公布各轮总量。房主可以开上帝模式查看个人选择与笔记。有可核实的公开结算时，成员可提出个人建议。房主确认后，建议才会记入本人的角色卡。</p>`}`;
 d.querySelector('.icon').onclick=()=>d.close();
 if(action)confirmRoomAction(d,skip?'skip_review':'finish');
 d.showModal();
}
return {room,configuration,lighthouse,job,dialog};

})();
