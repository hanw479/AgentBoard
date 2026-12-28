"use strict";
const millionsUI=(()=>{
// A compact night-port illustration shared by the lobby and the live commission.
function harbor(){
 const windows=Array.from({length:15},(_,i)=>`<rect x="${311+8*i}" y="121" width="4" height="3" rx="1"/>`).join('');
 const lines=Array.from({length:24},(_,i)=>`<path d="M${249+(i*47)%276} ${160+i%7*6}h${10+(i*13)%47}"/>`).join('');
 return `<svg class="harborArt" viewBox="0 0 540 200" aria-hidden="true">
 <defs><linearGradient id="baySky" x2="0" y2="1"><stop stop-color="#0d4554"/><stop offset=".62" stop-color="#4b958c"/><stop offset="1" stop-color="#e8b975"/></linearGradient></defs>
 <rect width="540" height="200" fill="url(#baySky)"/>
 <circle cx="401" cy="88" r="72" fill="#f6ce8e" opacity=".15"/><circle cx="401" cy="88" r="60" stroke="#ffde9c" stroke-width="1" opacity=".55" fill="none"/>
 <circle cx="401" cy="88" r="51" fill="#ffd78e"/>
 <g fill="none" stroke="#ead4a0" opacity=".65" stroke-width="1.5"><path d="M236 80h119m72-15h113M310 53h52m-42 4h20m104-11h46"/></g>
 <path d="M0 112H212V93H230V72H241V119H277V80H301V116H312V124H338V103H358V121H430V114H450V94H462V122H482V97H498V52H517V99H522V75H540V169H0Z" fill="#286166"/>
 <g stroke="#164454" fill="none" stroke-width="3"><path d="M290 145V65L344 85L270 79M281 147l9-82 10 82M289 66l-16 12m57 3v25M510 137V51l-48 31 68-9m-15 58-5-80 15 95m-52-67v21"/></g>
 <path d="M0 149H540V200H0Z" fill="#0f3947"/>
 <path d="M248 139h238l-29 17H274Z" fill="#0d2635"/>
 <path d="M302 139v-20h34v-13h33v-6h33v8h33v23l32-5v12z" fill="#143440"/>
 <path d="M303 117h138v4H303zM320 127h108v3H320zM345 105h63v3h-63z" fill="#f6c989"/>
 <path fill="#163847" d="M346 106V80H365V106M376 102V80h18v22M411 110V62h2v48M401 73h22v2h-22z"/>
 <path fill="#bd7152" d="M346 84h19v9h-19zm30 0h18v9h-18z"/>
 <path fill="#102631" d="M278 132q108 9 211-8l-18 21-14 10H297Z"/>
 <g fill="#ffdb98">${windows}<path d="M293 135q107 6 190-7l-4 3q-88 13-184 6Z"/></g>
 <g stroke="#71b8ac" stroke-width="2" opacity=".4">${lines}</g>
 <path d="M377 161h78m-93 7h60m-27 7h43m-43 8h24m2 8h15" stroke="#ecbc78" stroke-width="2" opacity=".85"/>
 <path d="M310 34q9 0 13 5 4-7 12-8M344 47q6-2 10 2 3-5 10-6M485 26q6 0 10 4 2-5 10-6" fill="none" stroke="#142e3f" stroke-width="2" stroke-linecap="round"/>
 </svg>`;
}
function configuration(options){
 const u=gameUI;
 const variants=[3,4,5,6,7,8].map(n=>[n,`${n} 人 · ${n<5?3:n<7?4:5} 个职位`]);
 return `<label>游戏配置<select id="deckSize">${options(variants,u.size)}</select></label>
 <label title="首轮从随机席位开始，以后每轮顺延"><input id="randomLeader" type="checkbox" ${u.randomLeader?'checked':''}> 随机首席</label>
 <label title="下一轮公开所有人上轮的职位，不能连续选择同一职位"><input id="noRepeat" type="checkbox" ${u.noRepeat?'checked':''}> 禁止连任</label>
 <div class="portSetupInfo"><b>雾港竞标</b>每人起始 6 百万 · 6 轮后资产最高者获胜${u.noRepeat?' · 下一轮公开上轮全部职位，含退席者':''}</div>`;
}

const channels={public:'谈判大厅',dm:'私信',ledger:'分账簿 · 回放',all:'全局日志'};
const cash=n=>`${n>0?'+':''}${n}`;
function roster(g){
 const inspect=gameUI.god&&!!g.minds,tag=inspect?'button':'div';
 return `<div class="rosterTitle">竞标人 <small>资产 / 百万</small></div>
 <div class="bidSeats">${g.players.map(p=>{
   const extra=p.withdrawn?'已退席':p.role?`${p.role} · ${p.bid??'—'}`:p.submitted?'已密封':'待申报';
   const details=inspect&&p.withdrawn&&p.role?`${extra} · ${p.role} ${p.bid}`:extra;
   return `<${tag} class="bidSeat ${p.id===g.actor?'acting':''} ${p.withdrawn?'left':''}" ${inspect?`data-insight="inspect" data-observer="${p.id}" title="查看 ${esc(p.name)} 的判断"`:''}>
    <span class="bidFace">${gameSeat(p)}<span>${p.id}</span></span>
    <span class="bidIdentity"><b>${guestPresence(p)}${esc(p.name)}${p.id===g.me&&p.name!=='我'?' · 我':''}</b>
    <small>${esc(details)}${p.previous?` · 上轮${esc(p.previous)}`:''}</small></span>
    <strong>${p.cash}${p.id===g.leader?'<small>首席</small>':''}</strong></${tag}>`;
 }).join('')}</div>`;
}
function commission(g){
 const c=g.contract;
 const labels=Object.entries(g.roles).map(([job,hint])=>`<span title="${esc(hint)}" class="${c.bonus===job?'bonus':''}">${job===c.bonus?'★ ':''}${esc(job)} <b>${g.counts[job]??'–'}</b></span>`).join('');
 return `<section class="commission">
   ${harbor()}<div class="commissionTitle"><div><small>第 ${g.round} / ${g.rounds} 轮 · ${g.leader} 号主持</small><h3>${esc(c.name)}</h3></div>
   <div class="commissionPool"><b>${c.pool}</b> 百万</div></div>
   <div class="commissionRoles">${labels}</div>
   <small>${Object.keys(g.counts).length?'各职位初始申报人数':'全员申报后显示各职位人数'} · ★ 热门获聘 +1</small>
 </section>`;
}
function trail(ledger,seat){
 const points=[6,...ledger.map(e=>e.rows.find(r=>r.id===seat).cash)];
 if(points.length<2)return '';
 const min=Math.min(...points)-1,max=Math.max(...points)+1;
 const values=points.map((v,i)=>`${2+72*i/(points.length-1)},${21-20*(v-min)/(max-min)}`).join(' ');
 return `<svg class="balanceTrail" viewBox="0 0 76 24" role="img" aria-label="各轮资产 ${points.join('、')} 百万"><polyline points="${values}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}
function balances(g,selected=g.ledger.at(-1),seat=0){
 if(!selected)return '';
 // A past round must not inherit today's ranking, cash or later points of the curve.
 const ledger=g.ledger.filter(r=>r.round<=selected.round);
 const summary=selected.round===g.rounds?g.summary:null;
 const standing=summary?.ranking||[...selected.rows].sort((a,b)=>b.cash-a.cash);
 return `<section class="standings"><h3>${summary?'终局排名':'资产走势'}<small>截至第 ${selected.round} 轮 · 百万</small></h3>
   ${standing.filter(row=>!seat||row.id===seat).map(row=>{
     const p=g.players[row.id-1],top=summary&&summary.winners.includes(row.id);
     return `<div class="assetRow ${top?'winner':''}"><span>${top?'★':standing.findIndex(t=>t.cash===row.cash)+1}</span>${gameSeat(p)}
       <b>${p.id} 号 · ${esc(p.name)}</b>${trail(ledger,p.id)}<strong>${row.cash}</strong>
       <small class="${row.cash<6?'negative':'positive'}">${cash(row.cash-6)}</small></div>`;
   }).join('')}</section>`;
}
function replayEvents(g,round,seat){
 const inspect=gameUI.god&&!!g.minds;
 const lines=g.logs.filter(r=>{
   if(r.day!==round||['亮牌结算','终局','赛后复盘'].includes(r.period))return false;
   if(r.ch==='dm')return inspect&&r.to&&(!seat||r.to===seat);
   if(r.ch!=='public'||r.to)return false;
   // Referee announcements name both parties. Player speech belongs to its author only.
   return !seat||r.author===seat||(!r.author&&r.text.includes(`${seat} 号`));
 });
 return `<section class="bookPage replayEvents"><h3>本轮经过<small>${inspect?'上帝模式 · 含私信':'仅公开记录'}</small></h3>
   ${lines.length?`<ol>${lines.map(r=>{
     const sender=r.author?`${r.author} 号 · ${g.players[r.author-1].name}`:r.to?`私信 → ${r.to} 号`:'港务局';
     return `<li class="${r.to?'portPrivate':''}"><small>${esc(r.period)} · ${esc(sender)}</small><div>${esc(r.text)}</div></li>`;
   }).join('')}</ol>`:'<p>本轮没有相关记录。</p>'}</section>`;
}
function selectedBook(g){
 return g.ledger.find(r=>r.round===gameUI.ledgerRound)||g.ledger.at(-1);
}
function ledger(g){
 const selected=selectedBook(g);
 if(!selected)return `<div class="emptyLedger">${icon('history',27)}<b>${g.status==='ended'?'本局没有已结算的轮次':'首轮结算后可查看分账和回放'}</b><small>报价在成交前由港务局托管，账面资产含托管金额。</small></div>`;
 const c=selected.contract,seat=gameUI.replaySeat||0;
 const rows=selected.rows.filter(r=>!seat||r.id===seat);
 const hired=selected.rows.filter(r=>r.outcome==='获聘').length;
 const returned=c.pool-selected.share*hired;
 return `<div class="portLedger">
 <div class="replayHead"><b>逐轮回放</b><label>追踪<select id="replaySeat">
   <option value="0">全桌</option>
   ${g.players.map(p=>`<option value="${p.id}" ${seat===p.id?'selected':''}>${p.id} 号 · ${esc(p.name)}</option>`).join('')}
 </select></label></div>
 <div class="ledgerTabs" role="group" aria-label="切换回放轮次">
   <button data-ledger-step="-1" aria-label="上一轮" ${selected===g.ledger[0]?'disabled':''}>${icon('next',16)}<span>上一轮</span></button>
   ${g.ledger.map(r=>`<button data-ledger="${r.round}" aria-pressed="${selected.round===r.round}" aria-label="第 ${r.round} 轮">${r.round}</button>`).join('')}
   <button data-ledger-step="1" aria-label="下一轮" ${selected===g.ledger.at(-1)?'disabled':''}><span>下一轮</span>${icon('next',16)}</button>
 </div>
 <section class="bookPage">
 <h3 aria-live="polite">第 ${selected.round} 轮 · ${esc(c.name)}<small>热门 · ${esc(c.bonus)}</small></h3>
 <p>委托金 <b>${esc(c.pool)}</b> 百万 · ${hired?`${hired} 人获聘，每人 ${selected.share} 百万`:'无人获聘'} · ${returned} 百万回港</p>
 <div class="ledgerRow labels"><b>竞标人</b><span>职位 / 报价</span><span>结果</span><span>净变动</span><span>资产</span></div>
 ${rows.map(r=>{
    const d=r.details;
    return `<div class="ledgerItem"><div class="ledgerRow">
      <b>${r.id} · ${esc(g.players[r.id-1].name)}</b>
      <span>${r.role&&r.outcome!=='退席'?`${esc(r.role)} / ${esc(r.bid)}`:'—'}</span>
      <span>${esc(r.outcome)}</span><strong class="${r.delta<0?'negative':'positive'}">${cash(r.delta)}</strong><span>${r.cash}</span></div>
      ${seat?`<div class="replayChange">本轮资产　${r.cash-r.delta} → ${r.cash} 百万</div>`:''}
      ${d?`<div class="ledgerMath">分成 ${esc(d.share)}　热门 ${esc(cash(d.hot))}　技能 ${esc(cash(d.skill))}　报价 ${esc(cash(d.cost))}　买退 ${esc(cash(d.trade))}</div>`:''}
    </div>`;
 }).join('')}
 <p class="unitFoot">金额单位为百万。退席者收回托管，分账簿不公开其申报内容。</p>
 </section>${replayEvents(g,selected.round,seat)}${balances(g,selected,seat)}</div>`;
}
function transcript(g){
 const ch=gameUI.channel;
 if(ch==='ledger')return ledger(g);
 const items=g.logs.filter(r=>ch==='all'||r.ch===ch);
 const contents=items.map(r=>{
   const p=r.author&&g.players[r.author-1];
   const sender=p?`${p.id} 号 · ${p.name}`:'港务局';
   const recipient=r.to?` → ${r.to} 号`:'';
   return `<article class="wolfMsg ${p?'':'judge'} ${r.to?'portPrivate':''}">
    ${p?gameSeat(p):`<div class="avatar">${icon(r.to?'lock':'spark',17)}</div>`}
    <div><div class="gameMeta"><b>${esc(sender+recipient)}</b>
    <time>第 ${r.day} 轮 · ${esc(r.period)}　${esc(when(r.ts).split(' ').at(-1))}</time></div>
    <div class="wolfBody">${esc(r.text)}</div></div></article>`;
 }).join('');
 const summary=ch==='public'&&g.summary?balances(g):'';
 return (contents||`<div class="quietGame">${ch==='dm'?'你的密封申报和终选回执将显示在这里。':'暂无消息'}</div>`)+summary;
}
function myPosition(g){
 const p=g.players[g.me-1];
 if(!p)return '旁观席';
 const status=p.withdrawn?'已退席':p.role?`${p.role} · 报价 ${p.bid}`:'待申报';
 const free=p.cash-(!p.withdrawn&&!g.result?(p.bid??0):0);
 return `${p.id} 号 · ${g.result?'资产 '+p.cash+' 百万':status+' · 可用 '+free+' 百万'}`;
}
function canSetPreference(g){
 return g?.game_type==='millions'&&g.status==='playing'&&g.me&&g.preference?.round===g.round;
}
function bidPreference(g){
 if(!canSetPreference(g))return '';
 const p=g.preference;
 const limit=p.ceiling?` ≤ ${p.ceiling} 百万`:'同价或更低买退';
 const help='仅本轮有效。你手动拒绝买退后，自动拒绝此后同价或更低的买退。当前待答复的提议仍由你决定。';
 return `<button type="button" data-bid-preference aria-pressed="${p.enabled}" title="${help}"
   aria-label="本轮自动拒绝我已拒绝过的同价或更低买退${p.ceiling?'，当前上限 '+p.ceiling+' 百万':''}">自动拒绝${limit} <b>${p.enabled?'开':'关'}</b></button>`;
}
function footer(g){
 if(g.status==='ended')return completion(g);
 if(g.paused)return `<div class="waiting" role="status">${g.status==='scoring'?`复盘 ${g.rated} / ${g.total} 已暂停 · `:''}${esc(g.error||(g.status==='scoring'?'可以继续或跳过剩余复盘。':'本局已暂停，点击继续恢复。'))}</div>`;
 if(g.status==='scoring')return `<div class="waiting"><i></i>${esc(g.result)} · 玩家复盘 ${g.rated} / ${g.total}</div>`;
 if(!g.action){
   const actor=g.players[g.actor-1],msg=g.players[g.me-1]?.withdrawn?'本轮已退席 · ':'';
   return `<div class="waiting"><i></i>${msg}${actor?`${actor.id} 号 ${esc(actor.name)} · `:''}${esc(g.phase)}</div>`;
 }
 const a=g.action;
 return `<form id="playMove" class="playerAction portAction" autocomplete="off">
   <div class="gameRow"><b>轮到你 · ${esc(a.title)}</b><small>${a.speech?'发至谈判大厅':a.op==='final'?'退席立即公开，留场结算亮牌':'亮牌前仅本席和上帝视角可见'}</small>
   <button type="button" class="makeNote" data-insight="note">${uNoteLabel()}</button></div>
   ${a.speech?`<textarea aria-label="本轮发言" rows="2" maxlength="500" placeholder="说说你的条件或回应（可选）…">${esc(gameUI.draft)}</textarea>`:''}
   <div class="portOptions"></div><div class="gameRow"><small id="bidHint"></small><button class="cta" type="submit">确认提交 ${icon('next',14)}</button></div>
 </form>`;
}
// Options come from the referee. The controls only construct keys it offered.
function bind(g,form){
 const a=g.action,keys=Object.keys(a.options),box=form.querySelector('.portOptions');
 const hint=form.querySelector('#bidHint'),commit=form.querySelector('button[type=submit]');
 const preset=gameUI.chosen;
 let selected=keys.includes(preset)?preset:'';
 let job=selected.split(':')[0],price=selected.split(':')[1]||gameUI.sealPrice||'0';
 let offered=selected.startsWith('offer:')?selected:keys.find(k=>k.startsWith('offer:'));
 const splitOffers=keys.filter(k=>k.startsWith('offer:')).map(k=>k.split(':'));
 const modes=keys.filter(k=>!k.startsWith('offer:'));
 const optionButtons=(items,option,active)=>items.map(([key,label])=>`<button type="button" data-bid-field="${option}" data-value="${esc(key)}" aria-pressed="${active===key}">${esc(label)}</button>`).join('');
 function render(){
   const log=$('#wolfChat'),follow=gameUI.channel!=='ledger'&&log.scrollHeight-log.scrollTop-log.clientHeight<32;
   if(a.op==='seal'){
      const jobs=[...new Set(keys.map(k=>k.split(':')[0]))];
      const prices=keys.filter(k=>k.startsWith((job||jobs[0])+':')).map(k=>k.split(':')[1]);
      if(!prices.includes(price))price=prices[0];
      box.innerHTML=`<div class="bidGroup" role="group" aria-label="选择职位">${optionButtons(jobs.map(k=>[k,k===g.contract.bonus?'★ '+k:k]),'job',job)}</div>
       <div class="bidGroup bidAmount" role="group" aria-label="密封报价"><small>报价 / 百万</small>${optionButtons(prices.map(k=>[k,k]),'price',price)}</div>`;
      hint.textContent=job?g.roles[job]:g.no_repeat&&g.round>1?'请选择职位，上轮职位不可连任。':'请先选择职位，报价可为零。';
   }else{
      const mode=selected.startsWith('offer:')?'offer':selected;
      let html=optionButtons([...modes.map(k=>[k,a.options[k]]),...(offered?[['offer','出价请人退席']]:[])],'mode',mode);
      if(mode==='offer'){
         const [,target,amount]=offered.split(':');
         const targets=[...new Set(splitOffers.map(row=>row[1]))];
         const prices=splitOffers.filter(row=>row[1]===target).map(row=>row[2]);
         html+=`<div class="bidOffer"><label>邀请<select aria-label="买退对象" id="bidTarget">${targets.map(t=>`<option ${t===target?'selected':''} value="${t}">${t} 号 · ${esc(g.players[+t-1].name)}</option>`).join('')}</select></label>
         <label>支付<select aria-label="买退金额" id="bidCost">${prices.map(v=>`<option ${v===amount?'selected':''} value="${v}">${v} 百万</option>`).join('')}</select></label></div>`;
      }
      box.innerHTML=`<div class="bidGroup">${html}</div>`;
      hint.textContent=mode==='offer'?'对方同意后立即付款，对方收回报价并退席。':
        mode==='accept'||mode==='withdraw'?'退席后本轮不能再行动，下轮重新参加。':
        a.op==='respond'?`${g.offer.from} 号愿付 ${g.offer.amount} 百万请你退席。自动拒绝仅用于后续买退。`:
        a.op==='final'?'同职最高报价并列时，该职无人获聘。':'请选择行动，可附带一句公开发言。';
   }
   commit.disabled=!keys.includes(selected);
   gameUI.chosen=selected;
   if(follow)log.scrollTop=log.scrollHeight;
 }
 box.onclick=e=>{
   const b=e.target.closest('[data-bid-field]');
   if(!b)return;
   const field=b.dataset.bidField,value=b.dataset.value;
   if(field==='mode')selected=value==='offer'?offered:value;
   else{
     if(field==='job')job=value;
     if(field==='price')gameUI.sealPrice=price=value;
     selected=job?job+':'+price:'';
   }
   render();saveHostDraft();
   box.querySelector(`[data-bid-field="${field}"][aria-pressed=true]`)?.focus({preventScroll:true});
 };
 box.onchange=e=>{
    const key=e.target.id;
    if(!['bidTarget','bidCost'].includes(key))return;
    offered=selected=`offer:${form.querySelector('#bidTarget').value}:${form.querySelector('#bidCost').value}`;
    render();saveHostDraft();form.querySelector('#'+key)?.focus({preventScroll:true});
 };
 form.onsubmit=e=>{
    e.preventDefault();
    if(!keys.includes(selected)||gameUI.busy)return;
    gamePost('move',{choice:selected,text:a.speech?gameUI.draft:'',...gameUI.thought});
 };
 render();
}
function room(g){
 const u=gameUI,active=g.status!=='ended',net=state.table.online;
 if(u.replayRoom!==state.table.room){
   u.replayRoom=state.table.room;
   u.replaySeat=0;
   u.ledgerRound=0;
 }
 const turn=state.table.room+':'+(g.action?.turn_key||g.rev);
 const tabs=['public',...(g.me||u.god?['dm']:[]),'ledger',...(u.god?['all']:[])];
 if(u.lastTurn!==turn){
   restoreHostDraft(g,turn);
   if(g.action&&g.action.speech&&u.channel!=='all')u.channel='public';
 }
 if(!tabs.includes(u.channel))u.channel='public';
 const status=g.status==='ended'?'已结束':g.paused?'已暂停':g.phase;
 const friends=state.table.room===state.table.current&&net.members.some(m=>m.seat);
 const controls=`<div class="tableControls">
 <label class="godLabel"><span>上帝模式</span><input type="checkbox" id="godView" ${u.god?'checked':''}></label>
 <small>${u.god?'透视全桌职位、报价与私信。仅房主可见。':'开启后可查看密封报价、私信和玩家判断。'}</small>
 ${tableInsights.controls(g)}
 <button data-game="rules" data-type="millions">${icon('help',15)}玩法说明</button>
 ${active&&friends?`<div class="roomNet">${esc(networkSummary())}</div><button data-net="manage">管理联机玩家</button>
 ${net.members.some(m=>m.seat&&!m.live)?'<small>有朋友离线，请在联机管理中发送专属重连链接。</small>':''}`:''}
 ${modelRunHint(g)}
 ${g.status==='playing'?'<button class="endGame" data-game="finish">提前结束</button>':g.status==='scoring'?'<button class="endGame" data-game="skip_review">跳过剩余复盘</button>':''}</div>`;
 return `<div class="tableScreen portTheme portRoom">
 <div class="gameTop"><button data-game="lobby">${icon('games',17)} 游戏大厅</button><b>百万美金 <span>#${state.table.room}</span></b>
 <span class="phaseTag">${esc(status)}</span>
 <button class="seatToggle" data-game="seats">${icon('group',16)}${u.roster?'对话':'席位'}</button>
 ${active?`<button class="playPause" data-game="${g.paused?'resume':'pause'}">${g.paused?'继续':'暂停'}</button>`:''}</div>
 <div class="gameStage ${u.roster?'showSeats':''}">
  <div class="playersSide">${roster(g)}<div class="mobileControls">${controls.replace('id="godView"','id="godMobile"')}</div></div>
  <div class="gameCenter">${commission(g)}
    <div class="portMe"><span>${esc(myPosition(g))}</span>${u.god?'<strong>上帝模式</strong>':''}${bidPreference(g)}<button data-game="rules" data-type="millions">${icon('help',14)}玩法</button></div>
    <div class="channelRow">${tabs.map(k=>`<button data-channel="${k}" aria-pressed="${k===u.channel}">${channels[k]}${k==='ledger'&&g.ledger.length?`<sup>${g.ledger.length}</sup>`:''}</button>`).join('')}</div>
    <div id="wolfChat" tabindex="0" aria-label="${channels[u.channel]}" class="${u.channel==='ledger'?'ledgerArea':''}">${transcript(g)}</div>
    ${footer(g)}
  </div>
  <div class="controlSide">
    <div class="portDesk"><b>雾港竞标</b><span>${g.players.length} 人 · ${g.no_repeat?'禁止连任':'职位可连任'}</span></div>
    <div class="jobList">${Object.entries(g.roles).map(([job,note])=>`<div><b>${esc(job)}</b><small>${esc(note)}</small></div>`).join('')}</div>
    ${controls}
  </div>
 </div></div>`;
}
function redrawReplay(selector){
 renderGames();
 $('#wolfChat').scrollTop=0;
 const target=$(selector);
 (target?.disabled?$('[data-ledger][aria-pressed=true]'):target)?.focus({preventScroll:true});
}
gameEl.addEventListener('change',e=>{
 if(e.target.id!=='replaySeat'||gameUI.busy)return;
 const g=state.table?.game,seat=Number(e.target.value);
 if(g?.game_type!=='millions'||(seat!==0&&!g.players.some(p=>p.id===seat)))return;
 gameUI.replaySeat=seat;
 redrawReplay('#replaySeat');
});
gameEl.addEventListener('click',async e=>{
 if(gameUI.busy)return;
 const g=state.table?.game;
 if(g?.game_type!=='millions')return;
 if(e.target.closest('[data-bid-preference]')&&canSetPreference(g)){
   const room=state.table.room;
   await changeBidPreference(!g.preference.enabled);
   if(state.table?.room===room&&!gameUI.busy)$('[data-bid-preference]')?.focus({preventScroll:true});
   return;
 }
 const b=e.target.closest('[data-ledger]'),step=e.target.closest('[data-ledger-step]');
 if(!b&&!step)return;
 const selected=step?g.ledger[g.ledger.indexOf(selectedBook(g)) + Number(step.dataset.ledgerStep)]:
                     g.ledger.find(r=>r.round===Number(b.dataset.ledger));
 if(!selected)return;
 gameUI.ledgerRound=selected.round;
 redrawReplay(step?`[data-ledger-step="${step.dataset.ledgerStep}"]`:`[data-ledger="${selected.round}"]`);
});
function dialog(finish){
 const d=$('#gameDialog'),skip=finish==='skip_review';
 d.innerHTML=`<div class="bar">${skip?'跳过剩余复盘':finish?'提前结束本局':'百万美金 · 雾港竞标'}<button class="icon" aria-label="关闭">${icon('x')}</button></div>
 ${finish?`<p>${skip?'将保留本局排名和已完成的复盘，停止剩余模型调用。仍可查看已完成的复盘建议。':'将退还未结算的托管金额，已成交的买退保留。本局不计胜负，也不调用模型进行赛后复盘。'}</p>
   <div class="cardActions"><button id="cancelFinish">取消</button><button id="confirmFinish" class="cta">${skip?'确认跳过':'确认结束'}</button></div>`:`
   <p>3 至 8 位竞标人各带 6 百万入港。六轮之后，资产最多的人获胜，可以并列。所有金额都是游戏计分，单位为百万。</p>
   <h4>一　密封申报</h4>
   <p>每轮由一位首席先行动，其余按席号顺延。选一个职位，并报价 0 至 2。港务局托管这笔钱，账面资产包含托管。所有人选完后只公布各职位的申报人数。</p>
   <p>可在房间设置开启「禁止连任」。开启后，下一轮会公布所有人上轮的职位，包括退席者，每人必须换一个职位。</p>
   <h4>二　公开谈判</h4>
   <p>轮到你时可以留场、主动退席，或出 1 至 3 请另一人退席。对方可以附言并立即接受或拒绝。接受即转账，不能反悔。口头承诺不会触发付款。退席收回报价，本轮不再发言或分成。</p>
   <p>真人席可开启「自动拒绝」。以本轮手动拒绝过的最高买退价为准，之后任何人的同价或更低提议都会被拒绝。已在等待答复的提议仍由你决定。可以随时关闭，每轮开始时重置。</p>
   <h4>三　密封终选</h4>
   <p>选择留场、退席，或在余额允许时追加 1。主动退席立即公开，留场者的职位与最终报价在结算时公开。若只剩一人则直接结算。同一职位只录用唯一最高报价者。最高价并列，整个职位落空。获聘者支付报价，落选者最多损失 1。</p>
   <h4>四　分账与奖励</h4>
   <p>所有获聘者平分委托金，向下取整，余数归港。热门职位获聘额外 +1。举例来说，12 百万由三人分，每人 4；热门鉴宝以 2 获聘，净收益为 4 + 1 + 2 − 2 = 5。</p>
   <p><b>领航</b>　全场只有自己获聘时 +2。<br><b>鉴宝</b>　热门鉴宝获聘再 +2。<br><b>护航</b>　落选全额退还报价。<br><b>报务</b>　5 人起可选，至少两人退席时获聘 +2。<br><b>经纪</b>　7 人起可选，成功买退他人且获聘 +2。</p>
   <h4>视角和复盘</h4>
   <p>打开「分账簿 · 回放」选择已结算轮次，回看公开谈判、分账和资产走势。选择一位竞标人，可跨轮追踪其发言和交易。房主可以在控制区或窄屏的「席位」里开启上帝模式，查看私信、密封信息和竞争威胁判断。联机玩家只能看自己的私信与判断。成员可根据公开结算提出个人建议。房主确认后，建议才会记入本人的角色卡。</p>
   <p>本作借鉴秘密选角、协商退席和分账机制，采用原创海港委托、密封报价和职位能力。</p>
   <a href="https://bg.qumengs.com/zh/millions" target="_blank" rel="noopener noreferrer">参考玩法 ↗</a>`}`;
 d.querySelector('.icon').onclick=()=>d.close();
 if(finish)confirmRoomAction(d,skip?'skip_review':'finish');
 d.showModal();
 d.scrollTop=0;
}
return {harbor,configuration,room,bind,dialog};
})();
