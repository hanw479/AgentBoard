"use strict";
const guestOptions=()=>state.table.online.members.map(m=>['guest:'+m.id,m.name+(readyGuest(m)?' · 已报名':m.live?' · 待报名':' · 离线'),!readyGuest(m)]);
function syncOnlineMembers(){
 const n=state.table.online;
 if(!n)return;
 if(shareDlg.open&&shareDlg.querySelector("#copyInvite")&&(n.phase!=="ready"||shareDlg.dataset.linkId!==n.check))shareDlg.close();
 const options=guestOptions().map(x=>x[0]);
 // Leaving the lobby must not silently assign a paid model to the empty seat.
 const locals=gamePlayers();
 gameUI.seats=gameUI.seats.map(k=>k===null||locals.includes(k)||options.includes(k)?k:'empty');
}
function assignGuests(){
 const slots=gameUI.seats;
 const live=state.table.online.members.filter(readyGuest).map(m=>'guest:'+m.id);
 let left=0;
 for(const peer of live){
    if(slots.includes(peer))continue;
    let i=slots.indexOf('empty');
    if(i<0)i=slots.findIndex(k=>k&&!live.includes(k));
    if(i<0)left++;
    else slots[i]=peer;
 }
 return left;
}
const routeNames={auto:'智能联机',cloudflare:'Cloudflare',localrun:'localhost.run',lan:'局域网直连'};
const routeStates={starting:'连接中',verifying:'测试中',tested:'可用',ready:'已连接',unstable:'重试中',failed:'未连接',closed:'已关闭'};
const delayLabel=ms=>ms?ms+' ms':'—';
const receiptClock=ms=>new Date(ms).toTimeString().slice(0,8);
function memberLabel(m){
 return [m.seat?m.seat+' 号':'',m.live?'在线 · '+delayLabel(m.ms):'离线',
   m.live&&!state.table.online.locked&&!m.seat&&typeof m.ready==='boolean'?(m.ready?'已报名':'待报名'):'',
   m.receiptAt?'回执 '+receiptClock(m.receiptAt):''].filter(Boolean).join(' · ');
}
function pendingLabel(d){
 return d?.pendingSeats?.length?'待重连 '+d.pendingSeats.join('、')+' 号':'';
}
function networkSummary(){
 const n=state.table.online,live=n.members.filter(m=>m.live).length;
 const selected=n.lines?.find(r=>r.name===n.provider);
 const line=n.phase==='ready'?[routeNames[n.provider],routeStates[selected?.state]||'已连接',delayLabel(selected?.ms)]:['联机未就绪'];
 const d=n.network;
 return [...line,live+' 人在线',d?.receiptAt?'最近行动回执 '+receiptClock(d.receiptAt):'',pendingLabel(d)].filter(Boolean).join(' · ');
}
function updateNetworkTimes(){
 const n=state.table.online;
 if(n.phase!=='ready')return;
 for(const el of gameEl.querySelectorAll('.netSummary,.roomNet'))el.textContent=networkSummary();
 for(const r of n.lines||[]){
    const el=gameEl.querySelector('[data-route="'+r.name+'"] strong');
    if(el)el.textContent=delayLabel(r.ms);
 }
 for(const m of n.members){
    const el=gameEl.querySelector('[data-member="'+m.id+'"]');
    if(el)el.textContent=memberLabel(m);
 }
 if(n.mode==='lan'&&gameEl.querySelector('.netHint')&&n.members.some(m=>m.ms)){
   gameEl.querySelector('.netHint').textContent='局域网延迟取在线玩家最近的同步耗时中位数。';
 }
}
function onlinePanel(){
 const n=state.table.online,live=n.phase==='ready',starting=['starting','verifying'].includes(n.phase);
 const btn=(k,label,cls='')=>`<button class="${cls}" data-net="${k}">${label}</button>`;
 const stats=(n.lines||[]).map(r=>`<div class="route ${r.state}" data-route="${r.name}">
 <i class="presence ${['ready','tested'].includes(r.state)?'live':r.state==='unstable'?'offline':''}"></i>
 <b>${routeNames[r.name]}</b><span>${routeStates[r.state]}</span><strong>${delayLabel(r.ms)}</strong></div>`).join('');
 const d=n.network;
 const summary=live?networkSummary():[starting?routeNames[n.mode]+' · 连接中':n.phase==='failed'?'连接中断':n.locked?'联机已关闭':'未开启 · 仅本机游戏',
   pendingLabel(d),d?.receiptAt?'最近行动回执 '+receiptClock(d.receiptAt):''].filter(Boolean).join(' · ');
 const change=d?.changedAt?(d.previousProvider===d.provider?routeNames[d.provider]+' 更换了入口':
   routeNames[d.previousProvider]+' → '+routeNames[d.provider]):'';
 const hint=n.mode==='lan'?'局域网延迟取在线玩家最近的同步耗时中位数，等待首位玩家连接。':'公网延迟为本机经隧道加载玩家页的时间，每 15 秒更新。';
 return `<section class="netPanel">
 <div class="netTop"><i>${icon('group',19)}</i><div><b>邀请朋友联机</b>
 <small class="netSummary">${summary}</small></div>
 <div class="netActions">${live&&!n.locked?btn('qr','邀请链接与二维码','cta'):''}
 ${!live&&!starting?btn('auto','智能联机','cta')+btn('lan','局域网直连')+btn('manual','手动选线'):btn('stop',starting?'取消连接':'关闭联机')}</div></div>
 ${stats?'<div class="routes">'+stats+'</div>':''}
 ${change?'<p class="netChange">上次换线 '+receiptClock(d.changedAt)+'　'+esc(change)+'</p>':''}
 <p>${esc(n.note||(live?(n.locked?'本局已锁定。更换设备时，请单独发送专属重连链接。':n.mode==='lan'?'仅限同一可信局域网。请让朋友扫码后保持页面在线。':'分享邀请，等朋友输入昵称后，在房间设置中为他们安排席位。'):'智能联机会同时测试 Cloudflare 与 localhost.run，保留响应最快的可用线路。同一 Wi-Fi 下可选局域网直连。'))}</p>
 ${live&&n.reconnect&&(n.locked?d?.pendingSeats?.length:n.members.some(m=>!m.live))?'<p class="warnRoute">旧邀请已失效，请给待重连的玩家分别发送专属重连链接。</p>':''}
 ${live?'<p class="netHint">'+(n.mode==='lan'&&n.members.some(m=>m.ms)?'局域网延迟取在线玩家最近的同步耗时中位数。':hint)+'</p>':''}
 ${live&&!n.locked&&n.members.some(m=>m.live&&m.ready===false)?'<p>在线朋友需在玩家页点击「报名下一局」，才能再次入座。</p>':''}
 ${live?`<div class="peerList">${n.members.map(m=>`<div>
 <span class="presence ${m.live?'live':''}"></span><strong>${esc(m.name)}</strong>
 <small data-member="${esc(m.id)}">${esc(memberLabel(m))}</small>
 <button data-net="ticket" data-peer="${esc(m.id)}">专属重连</button>
 ${n.locked?'':`<button data-net="kick" data-peer="${esc(m.id)}">移除</button>`}</div>`).join('')}</div>`:''}
 </section>`;
}
function guestPresence(p){
 if(state.table.room!==state.table.current||state.table.game.status==='ended')return '';
 const friend=state.table.online.members.find(m=>p.peer?m.id===p.peer:m.seat===p.id);
 if(!friend)return '';
 const live=friend.live;
 return '<span class="presence '+(live?'live':'offline')+'" role="img" title="'+(live?'在线':'离线')+'" aria-label="'+(live?'在线':'离线')+'"></span>';
}
const shareDlg=$('#shareDialog');
let netBusy=false;
function showShare(html){
 shareDlg.innerHTML=html;
 if(!shareDlg.open)shareDlg.showModal();
 shareDlg.querySelector('[data-dismiss]').onclick=()=>shareDlg.close();
}
function shareTop(title){
 return `<div class="bar">${esc(title)}<button data-dismiss class="icon" aria-label="关闭">${icon('x')}</button></div>`;
}
async function netRequest(action,peer,provider='cloudflare'){
 if(netBusy)return;
 netBusy=true;
 try{
   const info=await api('online',{agent,action,peer,provider});
   if(info.qr){
      const special=action==='ticket';
      shareDlg.dataset.linkId=state.table.online.check;
      const member=state.table.online.members.find(m=>m.id===peer);
      showShare(shareTop(special?'专属重连 · '+member?.name:'邀请朋友加入')+`
       <p>${special?'仅发给该玩家，10 分钟内一次有效。使用后原设备下线。':'用手机相机扫码，或将完整链接发给朋友。开局后自动停止接受新玩家。'}</p>
       <img alt="玩家加入二维码" src="${esc(info.qr)}">
       <input readonly aria-label="玩家邀请链接" value="${esc(info.url)}">
       <div class="cardActions">${special?'':'<button id="swapInvite">更换邀请</button>'}<button class="cta" id="copyInvite">复制链接</button></div>`);
      $('#copyInvite').onclick=async()=>{
        try{await navigator.clipboard.writeText(info.url);$('#copyInvite').textContent='已复制'}
        catch{shareDlg.querySelector('input').select();$('#copyInvite').textContent='已选中，请手动复制'}
      };
      if(!special)$('#swapInvite').onclick=async()=>{await netRequest('rotate');await netRequest('qr')};
   }else{
      if(shareDlg.open)shareDlg.close();
      await refresh(true);
   }
 }catch(err){shareDlg.close();notify(err.message)}
 finally{netBusy=false}
}
gameEl.addEventListener('click',e=>{
 const btn=e.target.closest('[data-net]');
 if(!btn||netBusy||gameUI.busy)return;
 const {net,peer}=btn.dataset;
 if(net==='manage'){
    openGamePage('lobby',0);return;
 }
 if(net==='assign'){
    const left=assignGuests();gameUI.social=false;renderGames();
    notify(left?'还有 '+left+' 位朋友未入座，请调整人数':'已按报名名单安排席位');return;
 }
 if(net==='auto'){netRequest('start',undefined,'auto');return}
 if(net==='manual'||net==='lan'){
    const lan=net==='lan';
    showShare(shareTop(lan?'局域网直连':'手动选线')+(lan?
      '<p>仅在可信的家庭或私人网络使用。玩家通过 HTTP 明文连接本机，网络内其他人可能看到游戏信息。请确认朋友连接同一局域网，且路由器允许设备互访。无需公网隧道。</p><div class="cardActions"><button class="cta" data-line="lan">开启局域网</button></div>':
      '<p>只连接指定的公网服务。临时域名可能延迟生效或更换，免费线路可能限速。</p><div class="cardActions"><button data-line="cloudflare">Cloudflare</button><button data-line="localrun">localhost.run</button></div>'));
    shareDlg.querySelectorAll('[data-line]').forEach(b=>b.onclick=()=>netRequest('start',undefined,b.dataset.line));
    return;
 }
 if(net==='stop'||net==='kick'){
    const stop=net==='stop';
    showShare(shareTop(stop?'关闭联机':'移除玩家')+`<p>${stop?'将关闭玩家入口并使现有邀请失效。有远程玩家的对局会暂停，重新开启后需发送专属重连链接。':'该玩家会退出等候区，原邀请链接会失效，其他已入座玩家不受影响。'}</p>
    <div class="cardActions"><button class="cta" id="agreeNet">${stop?'确认关闭':'确认移除'}</button></div>`);
    $('#agreeNet').onclick=()=>netRequest(net,peer);
    return;
 }
 netRequest(net,peer);
});
