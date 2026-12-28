'use strict';
const $=s=>document.querySelector(s),app=$('#app');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let invite=location.hash.slice(1),data,channel='public',pending=null,signed=false,tipTimer;
const lan=location.protocol==='http:';
let latency=null,seatToken='';
if(lan){try{seatToken=sessionStorage.getItem('seat')||''}catch{}}
const recovery=invite.length===48&&invite.startsWith('back-');
if(recovery)invite=invite.slice(5);
function tell(text){
 clearTimeout(tipTimer);$('#notice').textContent=text;$('#notice').hidden=false;
 tipTimer=setTimeout(()=>$('#notice').hidden=true,3600)
}
const isPort=g=>g?.game_type==='millions';
const isBeacon=g=>g?.game_type==='beacon';
const maritime=g=>isPort(g)||isBeacon(g);
function brand(g){
 const port=maritime(g),beacon=isBeacon(g);
 document.body.className=beacon?'port beacon':port?'port':g?'':'lobby';
 document.title=(beacon?'灯塔接力':port?'百万美金 · 雾港竞标':g?'狼人杀':'游戏房间')+' · 玩家席';
 $('meta[name="theme-color"]').content=beacon?'#48263e':port?'#0c3039':g?'#282647':'#18354a';
 $('#brand').innerHTML=beacon?'灯塔接力':port?'<span class="compass" aria-hidden="true">✦</span>百万美金 <span>雾港竞标</span>':
   g?'<span class="moon">☾</span>狼人杀 <small>玩家席</small>':'AgentBoard <small>玩家席</small>';
}
function login(){
 signed=false;data=null;turn=tabKey='';brand();
 if($('#diagnose')){$('#diagnose').hidden=true;if($('#connection').open)$('#connection').close();$('#network-info').textContent=''}
 $('#network').textContent='等待加入';
 app.innerHTML=`<div class="login"><div class="hero"><small>AGENTBOARD</small><h1>游戏房间</h1></div>
 ${invite?`<h2>${recovery?'回到你的座位':'加入朋友的房间'}</h2>
 <form id="join">${recovery?'':`<label>游戏昵称<input required maxlength="16" name="nick" placeholder="输入 1 – 16 个字" autocomplete="off"></label>`}
 <button class="primary">${recovery?'恢复席位':'报名并进入等候区'}</button></form>
 <p>${lan?'局域网明文连接，请在同一标签页刷新重连。':'使用同一浏览器可自动重连。'}开局后请保持页面在线。若更换设备，请房主单独发送专属重连链接。</p>
 <p>竞标谈判与灯塔协商发言会公开。房主在上帝模式下可见密封报价、专长、秘密贡献、私信及个人判断。狼人杀结束时会公开全部游戏消息，包括狼队密谈和法官私信。请勿发送隐私。</p>`:'<h2>需要邀请</h2><p>请使用房主分享的完整邀请链接，或扫描房间二维码。若已开局，请房主发送专属重连链接。</p>'}</div>`;
 if($('#join'))$('#join').onsubmit=e=>{
    e.preventDefault();request('join',{name:e.target.elements.nick?.value,invite})
 };
}
window.addEventListener('hashchange',()=>{if(location.hash)location.reload()});
const labels={public:'大群',wolves:'狼队密谈',dm:'法官私聊',audit:'法官记录',all:'全局日志',seats:'席位'};
function face(p){
 const initial=p.agent?p.id:Array.from((p.name||'').trim())[0]||p.id;
 return `<span class="face seat-${esc(p.id)}" aria-hidden="true">${esc(initial)}</span>`;
}
function line(g,r,audit=false){
 const p=r.author?g.players[r.author-1]:null;
 const name=p?p.id+' 号 '+p.name:'法官';
 const to=r.to?' → '+r.to+' 号':'';
 return `<article class="${p?'':'judge'}"><div class="meta">${p?face(p):''}<b>${esc(name+to)}</b><time>${audit?esc(labels[r.ch])+' · ':''}第 ${esc(r.day)} 天 · ${esc(r.period)}</time></div>
 <div class="body">${esc(r.text)}</div></article>`;
}
const myRead=(g,id)=>g.my_mind?.reads?.find(r=>r.target===id);
function seats(g){
 const mind=g.my_mind;
 const summary=mind?.note||mind?.reads?.length?`<article class="my-note">
 <div class="meta"><b>我的判断</b><time>第 ${esc(mind.day)} 天 · ${esc(mind.period)}</time></div>
 ${mind.note?`<div class="body">${esc(mind.note)}</div>`:''}<small>房主可在上帝视角查看</small></article>`:'';
 return summary+g.players.map(p=>{
   const read=myRead(g,p.id);
   return `<article class="seat"><div class="seat-head ${p.alive?'':'out'}">${face(p)}<b>${esc(p.id)} 号 · ${esc(p.name)}${p.id===g.me?'（我）':''}${p.id===g.chief?' ♛':''}</b><small>${p.alive?'':'出局 ' }${esc(p.role||'暗牌')}</small></div>
   ${read?`<div class="read"><b>我的怀疑度 ${esc(read.suspicion)}/100</b> ${esc(read.judgment)}</div>`:''}</article>`;
 }).join('');
}
function feed(g){
 if(channel==='seats')return seats(g);
 if(channel==='all')return g.logs.map(r=>line(g,r,true)).join('');
 return g.logs.filter(r=>r.ch===channel).map(r=>line(g,r)+(g.report_end&&r===g.logs[g.report_end]?
   `<details><summary>查看全局行为日志 · ${esc(g.report_end)} 条</summary>${g.logs.slice(0,g.report_end).map(item=>line(g,item,true)).join('')}</details>`:'')).join('')||'<p>暂无消息</p>';
}
function signup(){
 return data.signup?`<button id="joinNext" data-signup="${esc(data.signup)}">${data.ready?'已报名 · 取消报名':'报名下一局'}</button>`:'';
}
function action(g){
 if(g.paused)return '<div class="foot">'+esc(g.error||'房主已暂停，请等待继续。')+'</div>';
 if(g.result)return `<div class="foot">${esc(g.result)} · ${g.status==='ended'?'已结束':'Agent 正在投票'}${signup()}</div>`;
 const a=g.action;
 if(!a)return `<div class="foot">${!g.players[g.me-1].alive?'已出局 · 等待终局':g.actor?esc(g.actor)+' 号 · '+esc(g.phase):'法官正在主持 · '+esc(g.phase)}</div>`;
 return `<form id="act" autocomplete="off"><div class="row"><b>轮到你 · ${esc(a.title)}</b><small>${a.op==='plan'?'仅狼队可见':a.speech?'发至大群':'提交给法官'}</small></div>
 ${a.speech?'<textarea aria-label="本轮发言" maxlength="500" rows="2" placeholder="输入发言…"></textarea>':''}
 <button type="button" id="edit-mind" aria-haspopup="dialog" aria-controls="mind"><span id="mind-label">个人判断 · 可选</span><small>房主可在上帝视角查看</small><span aria-hidden="true">›</span></button>
 <div class="row"><select required aria-label="选择行动"><option disabled value="">选择行动</option>
 ${Object.entries(a.options).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select><button class="primary">确认提交</button></div></form>`;
}

// The port uses only the seat view and the public settlement ledger.
const portTabs={public:'谈判桌',seats:'对手',log:'日志',book:'账本',rules:'规则'};
const beaconTabs={public:'协商',seats:'队友',log:'日志',book:'进度',rules:'规则'};
const jobName=k=>k==='power'?'供能':'校光';
const spoke=(g,p)=>g.period==='公开协商'&&g.logs.some(r=>r.ch==='public'&&!r.to&&r.day===g.round&&r.author===p.id);
function beaconHeader(g,me){
 const s=g.station;
 return `<section class="contract"><div class="scene">${portArt}<div class="brief">
  <span>第 ${esc(g.round)} / ${esc(g.rounds)} 轮　${esc(g.leader)} 号先手</span><h2>${esc(s.name)}</h2>
  <div>目标　供能 ${esc(s.power)} 点 · 校光 ${esc(s.focus)} 点</div></div></div>
  <div class="purse">${face(me)}<div><b>${esc(me.id)} 号 · ${esc(me.name)}</b>
  <span>我的专长 · ${jobName(me.specialty)} 2 点</span></div>
  <div><b>已点亮 ${esc(g.lit)} 座</b><span>${me.choice?'已提交 · '+jobName(me.choice):'点亮 '+esc(g.goal)+' 座获胜'}</span></div></div></section>`;
}
function beaconBook(g){
 return (g.ledger||[]).map(r=>`<article><div class="row"><b>第 ${esc(r.round)} 轮 · ${esc(r.station.name)}</b>
   <strong>${r.success?'已点亮':'未点亮'}</strong></div>供能 ${esc(r.power)}/${esc(r.station.power)} 点　校光 ${esc(r.focus)}/${esc(r.station.focus)} 点</article>`).join('')||'<p>每轮结束后公布全队合计点数。</p>';
}
const portArt=`<svg class="harbor" aria-hidden="true" viewBox="0 0 210 100" preserveAspectRatio="xMaxYMax meet" fill="none">
 <circle cx="126" cy="45" r="42" stroke="#eac687" opacity=".23"/>
 <circle cx="126" cy="45" r="33" fill="#efc996"/>
 <path d="M49 68L102 47L112 52L148 38L186 60L210 52V93H49Z" fill="#558984"/>
 <path d="M0 85L63 68L86 71L121 58L149 64L167 55L210 63V99H0Z" fill="#245760"/>
 <path d="M158 27L12 42L158 31Z" fill="#ffe9b1" opacity=".54"/>
 <path d="M148 75L155 34H165L173 75" fill="#efc996"/>
 <path d="M160 34H165L173 75H157Z" fill="#163e49"/>
 <path d="M154 40H166L167 46H153ZM151 59H170L171 65H150Z" fill="#b56d43"/>
 <path d="M151 34H169M160 16V22M154 33V25H166V33Z" stroke="#0b323e" stroke-width="2" fill="#fff8c2"/>
 <path d="M151 25L160 19L169 25ZM130 78L149 68L157 71L174 64L184 71L210 65V100H0V78Z" fill="#0c3039"/>
 <path d="M58 75L76 53V75ZM80 60L91 75H80Z" fill="#f7dbad"/>
 <path d="M78 50V76M57 76H94L89 81H62Z" stroke="#0c3039" fill="#0c3039"/>
 <path d="M37 83H79M84 87H116M100 81H152M157 91H190M96 95H131M141 84H174" stroke="#77afa3"/>
 <path d="M111 84H135M118 88H147M108 92H123M80 15Q84 14 86 17Q87 14 91 13M67 26Q70 25 72 27Q73 24 76 24" stroke="#efc996"/>
</svg>`;
function portHeader(g,me){
 const c=g.contract||{},counts=Object.entries(g.counts||{});
 const p=g.preference;
 const toggle=p&&p.round===g.round&&g.status==='playing'&&!g.result?`<div class="preference">
   <button type="button" id="auto-reject" aria-pressed="${p.enabled}" aria-describedby="reject-help">自动拒绝 · ${p.enabled?'开':'关'}</button>
   <small id="reject-help">仅本轮，${p.ceiling?'已拒最高 '+esc(p.ceiling)+' 百万。':'先手动拒绝一次。'}开启后自动拒绝后续同价或更低的买退报价。${g.offer?.to===g.me?'当前报价仍需手动答复。':''}</small>
 </div>`:'';
 const card=me.role?me.role+(me.bid!=null?' · 报价 '+me.bid:''):me.submitted?'已封标':'尚未投标';
 const available=me.withdrawn||g.result?me.cash:me.cash-(me.bid||0);
 return `<section class="contract">
   <div class="scene">${portArt}<div class="brief">
     <span>第 ${esc(g.round)} / ${esc(g.rounds)} 轮　${esc(g.leader)} 号先手</span>
     <h2>${esc(c.name)}</h2>
     <div>委托金 <strong>${esc(c.pool)}</strong> 百万　${c.bonus?'★ '+esc(c.bonus)+' +1':''}</div>
   </div></div>
   <div class="purse">${face(me)}<div><b>${esc(me.id)} 号 · ${esc(me.name)}</b>
     <span>${esc(card)}${me.withdrawn?' · 已退席':''}</span></div>
     <div><b>资产 ${esc(me.cash)} 百万</b><span>${g.result?'最终余额':'可用 '+esc(available)+' 百万'}</span></div></div>
 </section>
 ${counts.length||toggle?'<div class="counts">'+(counts.length?'<span>申报</span>':'')+counts.map(([k,n])=>`<span>${esc(k)} <b>${esc(n)}</b></span>`).join('')+toggle+'</div>':''}`;
}
function portSeats(g){
 const mind=g.my_mind;
 const note=mind?.note||mind?.reads?.length?`<article class="my-note"><div class="meta"><b>我的判断</b>
   <time>第 ${esc(mind.day)} 轮 · ${esc(mind.period)}</time></div>
   <div class="body">${esc(mind.note)}</div><small>房主可在上帝视角查看</small></article>`:'';
 return note+g.players.map(p=>{
   const read=myRead(g,p.id);
   if(isBeacon(g))return `<article><div class="seat-head">${face(p)}<b>${esc(p.id)} 号 · ${esc(p.name)}${p.id===g.me?'（我）':''}</b>
     <small>${p.submitted?'已提交':spoke(g,p)?'已发言':p.id===g.actor?'行动中':'等待中'}</small></div>
     ${read?`<div class="read">协作风险 ${esc(read.suspicion)}/100　${esc(read.judgment)}</div>`:''}</article>`;
   const status=p.withdrawn?'已退席':p.submitted?'已投标':'待投标';
   const seen=(p.id===g.me||g.result&&g.ledger?.length===g.round&&!p.withdrawn)&&p.role;
   const card=seen?p.role+(p.bid!=null?' · 报价 '+p.bid:''):status;
   return `<article class="port-seat"><div class="seat-head">${face(p)}
     <b>${esc(p.id)} 号 · ${esc(p.name)}${p.id===g.me?'（我）':''}</b><strong>${esc(p.cash)} 百万</strong></div>
     <small>${esc(card)}${seen&&p.withdrawn?' · 已退席':''}${g.no_repeat&&p.previous?' · 上轮 '+esc(p.previous):''}
     ${p.id===g.actor&&!g.result?' · 行动中':''}${p.id===g.leader?' · 先手':''}</small>
     ${read?`<div class="read"><b>竞争威胁 ${esc(read.suspicion)}/100</b> ${esc(read.judgment)}</div>`:''}</article>`;
 }).join('');
}
function portRules(g){
 if(isBeacon(g))return `<article class="guide"><b>三轮点亮至少两座灯塔，全队获胜</b>
   <p>每轮重新分配专长。先依次公开协商，再各自秘密选择供能或校光。每人只能选一项，专长贡献 2 点，另一项 1 点。</p>
   <p>两项都达标才能点亮，多余点数不能转用或结转。结算只公开全队合计。房主开启上帝模式后可查看专长、贡献和判断。</p></article>`;
 return `<article class="guide"><b>六轮后，资产最高者获胜，可并列</b>
   <p>3–8 人，每人起始 6 百万美元。所有金额均以百万美元为单位，资产包含托管中的报价。</p>
   <b>01　密封投标</b><p>选择职位，报价 0–2 并托管。全员提交后只公布各职位申报人数。${g.no_repeat?'本局禁止连任，下轮公布所有人上轮的职位，含退席者。':''}</p>
   <b>02　公开谈判</b><p>每人在场时可行动一次，选择留席、退席或出价 1–3 请求他人退席。对方立即答复，同意才转账。退席者收回报价，本轮不能再发言。</p>
   <p>开启「自动拒绝」后，以本轮手动拒绝过的最高买退价为准，后续同价或更低的报价会自动拒绝。待答复的报价仍需手动处理。可随时关闭，下一轮自动重置。</p>
   <b>03　终选与结算</b><p>留席、退席，或追加 1。退席立即公开，留场者的职位与最终报价在结算时公开。每职只有唯一最高报价者受聘并支付报价，最高同价则全落选。落选最多损失 1，护航免损。</p>
   <p>获聘者平分委托金，向下取整。热门职位获聘额外得 1。</p></article>
   <article class="guide"><b>职位能力</b>${Object.entries(g.roles||{}).map(([name,text])=>`<p><strong>${esc(name)}</strong>　${esc(text)}</p>`).join('')}</article>`;
}
let replayRound=0,replaySeat=0;
function portBook(g){
 const rounds=g.ledger||[],round=rounds.find(r=>r.round===replayRound)||rounds.at(-1);
 if(!round)return '<p>尚无已结算的轮次。结算后可查看公开发言与收支。</p>';
 const name=id=>esc(id)+' 号 · '+esc(g.players.find(p=>p.id===id)?.name);
 const controls=`<div class="replay">
   <label>公开回放<select id="replay-round">${rounds.map(r=>`<option value="${esc(r.round)}"${r===round?' selected':''}>第 ${esc(r.round)} 轮</option>`).join('')}</select></label>
   <label>追踪席位<select id="replay-seat"><option value="0">全部席位</option>
    ${g.players.map(p=>`<option value="${esc(p.id)}"${replaySeat===p.id?' selected':''}>${name(p.id)}</option>`).join('')}</select></label></div>`;
 const summary=round===rounds.at(-1)&&!replaySeat?g.summary:null;
 const ranking=summary?.ranking?.map(row=>`<div class="row"><b>${name(row.id)}${summary.winners?.includes(row.id)?' ★ 胜者':''}</b><strong>${esc(row.cash)} 百万</strong></div>`).join('');
 const history=`<article><b>${esc(round.contract.name)}　${round.share?'获聘者各得 '+esc(round.share):'无人获聘'}</b>
   ${round.rows.filter(r=>!replaySeat||replaySeat===r.id).map(r=>`<div class="row"><b>${name(r.id)}</b><strong>${r.delta>0?'+':''}${esc(r.delta)}　余额 ${esc(r.cash)}</strong>
     <small>${r.role?esc(r.role)+' · 报价 '+esc(r.bid)+' · ':''}${esc(r.outcome)}</small>
     ${r.details?`<small>分成 ${esc(r.details.share)}　热门 ${esc(r.details.hot)}　技能 ${esc(r.details.skill)}　报价 ${esc(r.details.cost)}　买退 ${esc(r.details.trade)}</small>`:''}</div>`).join('')}
 </article>`;
 const events=g.logs.filter(r=>r.day===round.round&&r.ch==='public'&&!r.to&&!['亮牌结算','终局'].includes(r.period)&&
   (!replaySeat||r.author===replaySeat||!r.author&&r.text.includes(replaySeat+' 号')));
 return controls+(ranking?`<article class="rank"><b>终局资产排名</b>${ranking}</article>`:'')+
   history+(portLines(g,events)||'<p>本轮暂无相关公开发言。</p>');
}
function portProgress(g){
 if(g.result||Object.keys(g.counts||{}).length)return '';
 const beacon=isBeacon(g),talk=beacon&&g.period==='公开协商';
 const done=p=>talk?spoke(g,p):p.submitted;
 const submitted=g.players.filter(done).length;
 return `<article class="progress"><div class="meta"><b>${beacon?esc(g.period):'密封申报'}</b>
   <small>${talk?'已发言':'已提交'} ${submitted} / ${g.players.length}</small></div>
   <div class="bidders">${g.players.map(p=>{
     const label=p.id+' 号 · '+p.name+(done(p)?talk?' 已发言':' 已提交':p.id===g.actor?' 行动中':' 等待中');
     return `<div title="${esc(label)}" aria-label="${esc(label)}" class="${done(p)?'sealed':p.id===g.actor?'acting':''}">
       ${face(p)}<small>${p.id===g.me?'我':esc(p.id)+'号'}</small></div>`;
   }).join('')}</div>
   <small>${beacon?'专长贡献 2 点，另一项 1 点。两项都达标才能点亮。':'全员提交后公布各职位人数，报价保持密封。'}</small></article>`;
}
function portFeed(g){
 if(channel==='seats')return portSeats(g);
 if(channel==='book')return isBeacon(g)?beaconBook(g):portBook(g);
 if(channel==='rules')return portRules(g);
 const log=channel==='log';
 const rows=portLines(g,g.logs.filter(r=>r.ch==='public'&&!r.to||log&&r.ch==='dm'&&r.to===g.me),log);
 return (rows+(log?'':portProgress(g)))||'<p>暂无消息。</p>';
}
function portLines(g,rows,log=false){
 return rows.map(r=>{
   const p=g.players.find(p=>p.id===r.author);
   const tag=r.ch==='public'?'公开':'私信';
   const name=p?p.id+' 号 · '+p.name:isBeacon(g)?'灯塔站':'港务局';
   return `<article class="${p?'speech':'judge'}"><div class="meta">${p?face(p):''}<b>${esc(name)}</b>
     <time>${log?tag+' · ':''}第 ${esc(r.day)} 轮 · ${esc(r.period)}</time></div>
     <div class="body">${esc(r.text)}</div></article>`;
 }).join('');
}

const portLabels={stay:'留场',withdraw:'退席',raise:'加价 +1',accept:'同意退席',reject:'拒绝',offer:'买退'};
const portTalk=a=>a.speech&&['negotiate','respond','talk'].includes(a.op);
function portAction(g,me){
 if(g.result||g.paused){
   const status=g.paused?g.error||'房主已暂停，请等待继续。':g.status==='scoring'?'AI 正在复盘 '+g.rated+' / '+g.total:'已结束';
   return `<div class="foot">${g.result?'<b>'+esc(g.result)+'</b> · ':''}${esc(status)}${signup()}</div>`;
 }
 const a=g.action,o=g.offer;
 if(!a||me.withdrawn||a.id!==g.me){
   const waiting=o?o.from+' 号出价 '+o.amount+' 百万，等待 '+o.to+' 号答复':
     (g.actor?g.actor+' 号 · ':'')+g.phase;
   return `<div class="foot">${me.withdrawn?'本轮已退席 · ':''}${esc(waiting)}</div>`;
 }
 const title=o&&a.op==='respond'?o.from+' 号出价 '+o.amount+' 百万请你退席':a.title;
 return `<form id="act" autocomplete="off">
   <div class="row"><b>轮到你 · ${esc(title)}</b>
     <button type="button" id="edit-mind" aria-haspopup="dialog" aria-controls="mind"><span id="mind-label">个人判断</span><span aria-hidden="true">›</span></button></div>
   <div id="picker"></div>
   ${portTalk(a)?`<textarea rows="1" aria-label="公开发言" maxlength="500" ${isBeacon(g)?'required placeholder="公开协商 · 说明你的分工"':'placeholder="公开发言 · 选填，最多 500 字"'}></textarea>`:''}
   <button type="submit" class="primary"></button>
 </form>`;
}
// Draft partial selections too. Never infer a legal bid from a player's balance.
function bindPort(g,me){
 const form=$('#act');
 if(!form)return;
 const a=g.action,keys=Object.keys(a.options),picker=$('#picker');
 const offers=keys.filter(k=>/^offer:[1-8]:[1-3]$/.test(k)).map(k=>k.split(':'));
 const bids=keys.filter(k=>/^[^:]+:[0-2]$/.test(k)).map(k=>k.split(':'));
 const unique=values=>[...new Set(values)];
 const submit=form.querySelector('.primary'),msg=form.querySelector('textarea');
 function group(label,field,values){
   return `<div role="group" class="picks" aria-label="${esc(label)}">${values.map(v=>
     `<button type="button" data-field="${field}" value="${esc(v)}" aria-pressed="${draft[field]===v}">${esc(field==='mode'?(portLabels[v]||a.options[v]):v)}</button>`
   ).join('')}</div>`;
 }
 function paint(){
   const list=$('#list');
   const bottom=(channel==='public'||channel==='log')&&list.scrollHeight-list.clientHeight-list.scrollTop<60;
   const {job,price,mode,target}=draft;
   let html='',key='',caption='',hint='';
   if(a.op==='talk'){
     key='say';caption='发送公开发言';
   }else if(a.op==='contribute'){
     html=group('秘密贡献','mode',keys);
     key=mode;caption='确认秘密贡献'+(keys.includes(mode)?' · '+a.options[mode]:'');
   }else if(a.op==='seal'){
     const jobs=unique(bids.map(b=>b[0]));
     const prices=unique(bids.filter(b=>!job||b[0]===job).map(b=>b[1]));
     key=job+':'+price;
     caption='密封投标';
     hint=jobs.includes(job)?g.roles[job]:g.no_repeat&&me.previous?'上轮申报了'+me.previous+'，本轮请选择其他职位。':'选择职位查看能力，提交后将托管报价。';
     html=group('选择职位','job',jobs)+`<p>${esc(hint)}</p>
       <div class="price"><b>报价 · 百万</b>${group('报价，单位百万','price',prices)}</div>`;
     if(keys.includes(key))caption+=' · '+job+' '+price+' 百万';
   }else{
     const actions=keys.filter(k=>!k.startsWith('offer:'));
     if(offers.length)actions.push('offer');
     html=group('选择行动','mode',actions);
     caption='确认行动';
     if(mode==='offer'&&offers.length){
       const ids=unique(offers.map(o=>o[1]));
       const prices=unique(offers.filter(o=>!target||o[1]===target).map(o=>o[2]));
       html+=`<div class="price"><select id="payee" aria-label="买退对象"><option value="">选择买退对象</option>
       ${ids.map(id=>`<option value="${esc(id)}"${target===id?' selected':''}>${esc(id)} 号 · ${esc(g.players.find(p=>String(p.id)===id)?.name)}</option>`).join('')}</select>
       ${group('买退金额，单位百万','price',prices)}</div>`;
       key='offer:'+target+':'+price;
       caption='发起买退';
       if(keys.includes(key))caption+=' · 给 '+target+' 号 '+price+' 百万';
       hint='金额以百万计。对方同意后才会扣款。';
     }else if(actions.includes(mode)){
       key=mode;
       caption='确认'+(portLabels[mode]||a.options[mode]);
       hint=mode==='raise'?'本轮报价将增至 '+(me.bid+1)+' 百万。':
         ['accept','withdraw'].includes(mode)?'收回报价，本轮不能再行动或发言。':
         mode==='stay'?'保留当前报价，继续竞标。':a.options[mode];
     }
     if(hint)html+=`<p>${esc(hint)}</p>`;
   }
   draft.choice=keys.includes(key)?key:'';
   picker.innerHTML=html;
   submit.textContent=caption;
   if(bottom)list.scrollTop=list.scrollHeight;
 }
 picker.onclick=e=>{
   const b=e.target.closest('button[data-field]');
   if(!b||b.disabled)return;
   const field=b.dataset.field,value=b.value;
   draft[field]=value;
   paint();saveDraft();
   const next=[...picker.querySelectorAll('button')].find(el=>el.dataset.field===field&&el.value===value);
   next?.focus({preventScroll:true});
 };
 picker.onchange=e=>{
   if(e.target.id!=='payee')return;
   draft.target=e.target.value;
   paint();saveDraft();$('#payee').focus({preventScroll:true});
 };
 paint();
 if(msg){msg.value=draft.text;msg.oninput=()=>{draft.text=msg.value;saveDraft()}}
 $('#edit-mind').onclick=openMind;
 markMind();
 if(awaiting)lockAction(true);
 form.onsubmit=e=>{
   e.preventDefault();
   if(!draft.choice||!keys.includes(draft.choice)){
     tell(a.op==='seal'?'请选择职位和报价':draft.mode==='offer'?'请选择买退对象和金额':'请选择行动');
     return;
   }
   draft.text=msg?.value||'';
   if(a.op==='talk'&&!draft.text.trim()){tell('请先填写协商发言');return}
   saveDraft();
   const changes=mindChanges(g);
   if(changes)request('move',{room:data.room,rev:g.rev,choice:draft.choice,text:draft.text,...changes});
 };
}
function renderPort(g,fresh){
 const me=g.players.find(p=>p.id===g.me),key=[data.draftId,data.room,g.me].join(':');
 const tabs=isBeacon(g)?beaconTabs:portTabs;
 const same=turn===key;
 if(!same||fresh){channel=g.result?'book':'public';replayRound=replaySeat=0}
 if(!Object.hasOwn(tabs,channel))channel='public';
 const old=$('#list'),y=old?.scrollTop||0;
 const keep=same&&tabKey===channel,chat=channel==='public'||channel==='log';
 const bottom=old&&old.scrollHeight-old.clientHeight-y<75;
 app.innerHTML=`${isBeacon(g)?beaconHeader(g,me):portHeader(g,me)}
   <nav aria-label="对局面板">${Object.entries(tabs).map(([k,v])=>
     `<button data-channel="${k}" aria-pressed="${channel===k}" class="${channel===k?'selected':''}">${v}</button>`).join('')}</nav>
   <div id="list" tabindex="0" aria-label="${tabs[channel]}">${portFeed(g)}</div>${portAction(g,me)}`;
 const list=$('#list');
 turn=key;tabKey=channel;
 const toggle=$('#auto-reject');
 if(toggle){
   const {round,version,enabled}=g.preference,room=data.room;
   toggle.disabled=!!awaiting;
   toggle.onclick=()=>request('preference',{room,round,version,enabled:!enabled});
 }
 bindPort(g,me);
 if(pending?.endpoint==='preference')lockAction(true);
 list.scrollTop=chat&&(!keep||bottom)?list.scrollHeight:keep?y:0;
}

// Keep only unsent edits in this tab, scoped to the current seat and action.
// The referee rotates turn_key on accepted moves only.
const draftStore='wolf-seat-draft';
const panel=$('#mind'),fields=$('#mind-fields');
let draft=null,turn='',tabKey='',beforeMind=null;
function closeMind(){
 if(panel.open)panel.close();
 beforeMind=null;
 fields.replaceChildren();
}
function clearDraft(){
 closeMind();
 draft=null;
 try{sessionStorage.removeItem(draftStore)}catch{}
}
function saveDraft(){
 if(!draft||!data?.draftId)return;
 try{sessionStorage.setItem(draftStore,JSON.stringify(draft))}catch{}
}
function syncDraft(g){
 const a=g?.action;
 if(!a||g.result){clearDraft();return}
 const key=(maritime(g)?g.game_type+':':'')+[data.draftId,data.room,g.me,a.turn_key||[g.day,a.op,g.logs.length].join('-')].join(':');
 if(draft?.key!==key){
   let saved;
   if(data.draftId)try{saved=JSON.parse(sessionStorage.getItem(draftStore))}catch{}
   clearDraft();
   draft={key,text:'',choice:a.speech&&!isPort(g)?'say':'',edits:{}};
   if(saved?.key===key&&typeof saved.text==='string'&&typeof saved.choice==='string'&&
      saved.edits&&typeof saved.edits==='object'&&Object.values(saved.edits).every(v=>typeof v==='string')){
     draft=saved;
     saveDraft();
   }
 }
 if(g.paused&&panel.open)cancelMind();
}
function mindFields(g){
 const edits=draft.edits;
 const port=isPort(g),metric=isBeacon(g)?'协作风险':port?'竞争威胁':'怀疑度';
 const note=edits.note??g.my_mind?.note??'';
 fields.innerHTML=`<label class="note-field">个人想法 <small>最多 120 字</small>
 <textarea data-edit="note" maxlength="120" rows="2" placeholder="我现在怎么看这局？" autocomplete="off">${esc(note)}</textarea></label>
 <div class="ratings-head"><b>${metric}</b> <small>0 到 100 的整数，${isBeacon(g)?'越高越需协助':port?'越高威胁越大':'越高越可疑'}。可跳过。</small></div>
 ${g.players.filter(p=>p.id!==g.me).map(p=>{
   const before=myRead(g,p.id);
   const score=edits['s'+p.id]??before?.suspicion??'';
   const reason=edits['j'+p.id]??before?.judgment??'';
   return `<div class="rating">
     <label for="score-${esc(p.id)}">${face(p)}<span>${esc(p.id)} 号 · ${esc(p.name)}</span></label>
     <input id="score-${esc(p.id)}" aria-label="${esc(p.id)} 号${metric}" inputmode="numeric" maxlength="3" data-edit="s${esc(p.id)}" placeholder="0–100" value="${esc(score)}" autocomplete="off">
     <input aria-label="对 ${esc(p.id)} 号的判断" data-edit="j${esc(p.id)}" maxlength="60" placeholder="理由选填，最多 60 字" value="${esc(reason)}" autocomplete="off">
   </div>`;
 }).join('')}`;
}
function openMind(){
 if(!panel.open){
   beforeMind={...draft.edits};
   mindFields(data.game);
   panel.showModal();
   fields.scrollTop=0;
 }
}
function mindChanges(g){
 const edits=draft.edits,body={},reads=[];
 const note=edits.note?.trim();
 if(note&&note!==g.my_mind?.note)body.note=note;
 for(const {id} of g.players){
   if(id===g.me||edits['s'+id]===undefined&&edits['j'+id]===undefined)continue;
   const old=myRead(g,id);
   const score=edits['s'+id]?.trim()||String(old?.suspicion??'');
   const judgment=(edits['j'+id]??old?.judgment??'').trim();
   if(!score&&!judgment)continue;
   if(!/^[0-9]{1,3}$/.test(score)||Number(score)>100){
     openMind();
     const input=$('#score-'+id);
     input.setCustomValidity('请填 0 到 100 的整数，或留空这席的评分和理由。');
     input.focus();
     input.reportValidity();
     return null;
   }
   const suspicion=Number(score);
   if(suspicion!==old?.suspicion||judgment!==old?.judgment)reads.push({target:id,suspicion,judgment});
 }
 if(reads.length)body.reads=reads;
 return body;
}
function markMind(){
 const label=$('#mind-label');
 if(!label)return;
 label.textContent=Object.keys(draft.edits).length?'个人判断 · 已编辑':maritime(data?.game)?'个人判断':'个人判断 · 可选';
}
fields.oninput=e=>{
 if(!draft||!e.target.dataset.edit)return;
 e.target.setCustomValidity('');
 draft.edits[e.target.dataset.edit]=e.target.value;
};
$('#mind-done').onclick=()=>{
 if(mindChanges(data.game)){saveDraft();markMind();closeMind()}
};
$('#mind-reset').onclick=()=>{
 draft.edits={};
 mindFields(data.game);
};
function cancelMind(){
 if(draft&&beforeMind){draft.edits=beforeMind;saveDraft();markMind()}
 closeMind();
}
panel.oncancel=cancelMind;
$('#mind-cancel').onclick=cancelMind;
function lockAction(locked){
 if($('#auto-reject'))$('#auto-reject').disabled=locked;
 const form=$('#act');
 if(!form)return;
 form.setAttribute('aria-busy',String(locked));
 for(const field of form.elements)field.disabled=locked;
}
function render(fresh=false){
 const g=data.game;
 syncDraft(g);
 brand(g);
 if(!g){
   turn=tabKey='';
   const hint=data.waitingPhase==='playing'?'本局已经开始，你暂未入座。请等候下一局。':
     data.waitingPhase==='scoring'?'本局正在复盘，请等候下一局。':
     data.signup&&!data.ready?'如想入座，请报名下一局。':
     data.waitingPhase==='ended'?'上一局已结束，请等待房主安排下一局。':
     '请等待房主安排席位，开局后会自动显示游戏和你的席位。';
   const count=Number.isInteger(data.liveCount)?'当前在线 '+data.liveCount:'已加入 '+data.waiting;
   app.innerHTML=`<div class="login"><div class="hero"><small>AGENTBOARD</small><h1>已进入等候区</h1></div><h2>${esc(data.name)}，欢迎加入</h2><p>${esc(count)} 人。${hint}</p>${signup()}</div>`;
   return;
 }
 if(maritime(g)){renderPort(g,fresh);return}
 const me=g.players[g.me-1],a=g.action,key=[data.draftId,data.room,g.rev].join(':');
 if(turn!==key){
   turn=key;
   if(a)channel=['plan','kill'].includes(a.op)?'wolves':['check','brew'].includes(a.op)?'dm':'public';
 }
 if(fresh)channel='public';
 const tabs=['public'];
 if(me.role==='狼人'||g.result)tabs.push('wolves');
 tabs.push('dm','seats');
 if(g.result)tabs.push('all');
 if(!tabs.includes(channel))channel='public';
 const old=$('#list'),y=old?.scrollTop||0,keep=old&&old.scrollHeight-old.clientHeight-y>90;
 const expanded=$('details')?.open;
 app.innerHTML=`<div class="row"><b class="identity">${face(me)}<span>${esc(g.me)} 号 · ${esc(me.name)} · ${esc(me.role)}</span></b>
 <small>#${esc(data.room)} · 第 ${esc(g.day)} 天 · ${esc(g.period)}</small></div>
 <nav>${tabs.map(k=>`<button data-channel="${k}" class="${k===channel?'selected':''}">${labels[k]}${k==='dm'?' '+g.logs.filter(r=>r.ch==='dm').length:''}</button>`).join('')}</nav>
 <div id="list">${feed(g)}</div>${action(g)}`;
 const list=$('#list');
 if(expanded&&$('details'))$('details').open=true;
 list.scrollTop=channel==='seats'?(tabKey===channel?y:0):keep&&tabKey===channel?y:list.scrollHeight;
 tabKey=channel;
 if($('#act')){
    const pick=$('#act select'),msg=$('#act textarea');
    pick.value=draft.choice;
    pick.onchange=()=>{draft.choice=pick.value;saveDraft()};
    if(msg){msg.value=draft.text;msg.oninput=()=>{draft.text=msg.value;saveDraft()}}
    $('#edit-mind').onclick=openMind;
    markMind();
    if(awaiting)lockAction(true);
    $('#act').onsubmit=e=>{
      e.preventDefault();
      draft.choice=pick.value;
      if(msg)draft.text=msg.value;
      saveDraft();
      if(draft.choice==='say'&&!draft.text.trim()){tell('请填写发言或选择跳过');return}
      const changes=mindChanges(g);
      if(changes)request('move',{room:data.room,rev:g.rev,choice:draft.choice,
        text:draft.choice==='say'?draft.text:'',...changes});
    };
 }
}
app.onclick=e=>{
 const b=e.target.closest('[data-channel],#joinNext');
 if(b?.id==='joinNext'&&b.dataset.signup===data.signup)request('join',{signup:data.signup,ready:!data.ready});
 const k=b?.dataset.channel;
 if(k){channel=k;render();$('[data-channel="'+k+'"]')?.focus({preventScroll:true})}
};
app.onchange=e=>{
 const {id,value}=e.target;
 if(id==='replay-seat')replaySeat=Number(value);
 else if(id==='replay-round')replayRound=Number(value);
 else return;
 render();$('#list').scrollTop=0;$('#'+id)?.focus({preventScroll:true});
};
const newId=n=>Array.from(crypto.getRandomValues(new Uint8Array(n)),v=>v.toString(16).padStart(2,'0')).join('');
let timer,failures=0,awaiting=null,joinId=newId(24),retryJoin=null,forceFull=false;
// A one-time recovery link can be redeemed before its HTTP reply arrives.
// Keep only the request ID in this navigation entry until the server receipt expires.
function pendingJoin(){
 try{
   const old=history.state?.pendingSeat,now=Date.now();
   if(old?.recover===recovery&&old.until>now&&old.until-now<=120000&&/^[0-9a-f]{48}$/.test(old.id)){
      joinId=old.id;
   }else{
      history.replaceState({pendingSeat:{id:joinId,recover:recovery,until:now+120000}},'');
   }
 }catch{}
 return joinId;
}
const statusEl=$('#network');
const netNames={cloudflare:'Cloudflare',localrun:'localhost.run',lan:'局域网直连'};
const netClock=ms=>ms?new Date(ms).toTimeString().slice(0,8):'暂无';
let lastSync=0;
function networkInfo(n,online=true){
 if(!n||!$('#diagnose'))return;
 if(online)lastSync=Date.now();
 $('#diagnose').hidden=false;
 const change=n.previousProvider===n.provider?'入口已更新':netNames[n.previousProvider]+' → '+netNames[n.provider];
 $('#network-info').textContent=[
   online?'':'连接中断，以下为上次同步信息。',
   '联机线路　'+(netNames[n.provider]||'已连接')+' · '+latency+' ms',
   n.changedAt?'上次换线　'+netClock(n.changedAt)+'　'+change:'',
   '最近同步　'+netClock(lastSync),
   '行动回执　'+netClock(n.receiptAt),
   '待重连　'+(n.pendingSeats?.length?n.pendingSeats.join('、')+' 号':'无')
 ].filter(Boolean).join('\n');
}
function interrupted(){
 statusEl.textContent='连接中断 · 点此重试';
 networkInfo(data?.network,false);
}
if($('#diagnose')){
 $('#diagnose').onclick=()=>$('#connection').showModal();
 $('#connection-close').onclick=()=>$('#connection').close();
}
function reconnect(){
 if(pending?.endpoint==='poll'){
   pending.ctrl.abort();
   pending=null;
 }
 if(pending)return;
 // A lost join reply has no usable seat token yet. Polling might even select
 // an older seat instead of the one named by a one-use recovery link.
 if(retryJoin)request('join',{...retryJoin});
 else if(!recovery||!invite)request();
}
function later(ms){
 clearTimeout(timer);
 timer=setTimeout(()=>request(),ms);
}
function syncData(){
 const g=data?.game;
 return {sync:1,latency,baseRoom:data?.room,baseSeat:g?.me,revealed:!!g?.result,after:forceFull?0:g?.logs.length};
}
// Keep transport metadata out of command identity. A manual retry or a page
// refresh must reuse the receipt if the player is resending the same command.
function startMove(body){
 const stamp=JSON.stringify([body.room,body.rev,body.choice,body.text,body.note,body.reads]);
 const prev=draft.retry;
 const id=prev?.stamp===stamp&&/^[0-9a-f]{32}$/.test(prev.id)?prev.id:newId(16);
 draft.retry={stamp,id};
 saveDraft();
 const g=data.game;
 awaiting={id,room:data.room,deal:data.draftId,seat:g.me,rev:g.rev,turn:g.action.turn_key,failures:0};
 body.moveId=id;
 lockAction(true);
}
function reconcile(value){
 const a=awaiting,current=value.same?data:value,g=current?.game;
 const sameSeat=current?.room===a.room&&current?.draftId===a.deal&&g?.me===a.seat;
 if(value.confirmed===a.id&&sameSeat){
   clearDraft();
   tell(maritime(g)?'行动已确认':'法官已确认本次行动');
 }else if(!sameSeat||!g.action||g.action.turn_key!==a.turn||g.rev!==a.rev){
   // A pause can change rev without advancing the turn. Keep the player's
   // edits in that case, but never reuse an ID for a different revision.
   if(draft){delete draft.retry;saveDraft()}
   tell('对局状态已变化，已同步最新席位。');
 }else{
   tell(a.error||'本次行动尚未提交，已保留草稿，可重试。');
 }
 awaiting=null;
}
async function request(endpoint='poll',body={}){
 const isPoll=endpoint==='poll',moving=endpoint==='move',setting=endpoint==='preference',checking=isPoll&&awaiting;
 if(setting&&(awaiting||body.room!==data?.room||body.round!==data.game?.round||body.version!==data.game?.preference?.version))return;
 if(moving&&(awaiting||!draft||!data?.game?.action||body.room!==data.room||body.rev!==data.game.rev))return;
 if(pending){
   if(endpoint==='poll'||pending.endpoint!=='poll')return;
   pending.ctrl.abort();
 }
 clearTimeout(timer);
 const job=pending={endpoint,ctrl:new AbortController()};
 const signing=!!body.signup;
 const submit=signing?$('#joinNext'):setting?null:app.querySelector('form button.primary');
 const caption=submit?.textContent;
 if(submit&&!isPoll)submit.disabled=true;
 if(moving){
    startMove(body);
    Object.assign(body,syncData());
 }else if(setting){
    lockAction(true);
    Object.assign(body,syncData());
 }else if(isPoll)body={...syncData(),version:forceFull?undefined:data?.version,wait:signed&&!forceFull&&!awaiting};
 else if(!signing)body.joinId=pendingJoin();
 let next=0,checkSetting=setting;
 try{
   for(let attempt=0;attempt<(isPoll||setting?1:3);attempt++){
     if(pending!==job)return;
     if(!isPoll){
       statusEl.textContent=setting?'正在保存偏好':attempt?'正在重试 '+attempt+'/2':moving?(maritime(data?.game)?'等待确认':'等待法官确认'):signing?'正在更新报名':'正在加入';
       if(submit)submit.textContent=attempt?'重试中…':'提交中…';
     }
     const start=performance.now(),ctrl=job.ctrl=new AbortController();
     const timeout=setTimeout(()=>ctrl.abort(),checking||setting?6500:isPoll?26000:16000);
     let value,r;
     try{
       r=await fetch('/'+endpoint,{method:'POST',headers:{'Content-Type':'application/json',...(lan&&seatToken?{'X-Seat':seatToken}:{})},
            body:JSON.stringify(body),signal:ctrl.signal,cache:'no-store',credentials:'same-origin'});
       if(r.status>=500||r.status===429||!r.headers.get('content-type')?.includes('application/json'))throw Error('gateway');
       value=await r.json();
     }catch{
       if(pending!==job)return;
       if(!isPoll&&!setting&&attempt<2){
         await new Promise(done=>setTimeout(done,900*(attempt+1)));
         continue;
       }
       if(endpoint==='join'&&!signing)retryJoin={...body};
       failures++;
       interrupted();
       if(!isPoll)tell(setting?'未收到偏好确认，正在核对。':moving?'未收到回执，正在同步确认，请勿重复提交。':signing?'未收到报名回执，正在核对。':'暂时无法连接，稍后可点重试。');
       if(failures===3)tell('多次连接失败，请让房主检查线路。若邀请地址已更换，请索取专属重连链接。');
       if(signed||isPoll)next=Math.min(8000,800*2**Math.min(failures,4));
       return;
     }finally{clearTimeout(timeout)}
     if(pending!==job)return;
     if(endpoint==='join')retryJoin=null;
     if(!r.ok){
       if(setting){tell(value.error||'偏好未确认，正在核对。');return}
       // An old move can arrive when a new game has no seat for this
       // player. Only the subsequent poll can invalidate their session.
       if(moving){
         if(r.status!==401)awaiting.error=value.error||'请核对本次操作。';
         return;
       }
       if(r.status===401){
         awaiting=null;
         clearDraft();
         if(signed||!$('#join'))login();
         statusEl.textContent='等待加入';
         if(!isPoll||checking)tell(value.error);
       }else{
         if(r.status===403)networkInfo(data?.network,false);
         statusEl.textContent=r.status===403?'入口已变更':'请核对操作';
         tell(value.error||'请重新打开完整邀请链接。');
         if(signed){forceFull=true;next=isPoll?3000:100}
       }
       return;
     }
     failures=0;
     if(lan&&value.session){
       seatToken=value.session;
       try{sessionStorage.setItem('seat',seatToken)}catch{}
       delete value.session;
     }
     latency=Math.max(1,Math.round(performance.now()-start-(value.waited||0)));
     signed=true;
     statusEl.textContent='● 已连接 · '+latency+' ms';
     if(invite){invite='';history.replaceState(null,'','/')}
     if(value.offset){
       if(value.offset!==data?.game?.logs.length||value.room!==data?.room||value.game?.me!==data?.game?.me){
         forceFull=true;next=100;return;
       }
       value.game.logs=data.game.logs.concat(value.game.logs);
     }
     // A receipt with no fresh snapshot cannot replace the old action form.
     if(value.same&&awaiting&&value.confirmed===awaiting.id){
       forceFull=true;next=100;return;
     }
     if(awaiting)reconcile(value);
     if(!value.same){
       const fresh=!!value.game?.result&&!data?.game?.result;
       // A presence-only update must not close the keyboard during composition.
       const g=value.game,old=data?.game;
       const presence=isPoll&&!checking&&!forceFull&&g&&old&&value.draftId===data.draftId&&value.room===data.room&&
         g.me===old.me&&g.rev===old.rev&&value.signup===data.signup&&g.preference?.version===old.preference?.version;
       data=value;
       if(!presence)render(fresh);
     }
     forceFull=false;
     checkSetting=false;
     networkInfo(data?.network);
     next=document.hidden?4000:350;
     return;
   }
 }catch{
   forceFull=true;
   statusEl.textContent='重新同步中';
   next=2000;
 }finally{
   if(pending===job){
     pending=null;
     if(submit&&!isPoll){submit.disabled=false;submit.textContent=caption}
     if(checking&&awaiting){
       // A lost check should not lock the form indefinitely while offline.
       if(++awaiting.failures>=2){
         awaiting=null;
         tell('暂时无法核对回执，草稿已保留。可重试相同操作。');
       }else next=650;
     }
     if(moving||checking||setting)lockAction(!!awaiting);
     if(setting)$('#auto-reject')?.focus({preventScroll:true});
     if(signing)$('#joinNext')?.focus({preventScroll:true});
     if(checkSetting||moving&&awaiting){
       forceFull=true;
       statusEl.textContent=setting?'正在核对偏好':'正在核对回执';
       request();
     }else if(next)later(next);
   }
 }
}
statusEl.onclick=reconnect;
window.addEventListener('online',reconnect);
window.addEventListener('offline',()=>{if(signed)interrupted()});
window.addEventListener('pageshow',e=>{if(e.persisted)reconnect()});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&signed)reconnect()});
login();
if(!recovery)request();
