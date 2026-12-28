"use strict";
const tableInsights=(()=>{
const inspector=$('#insightDialog'),notepad=$('#noteDialog');
const closeBtn=`<button type="button" class="icon" data-close aria-label="关闭">${icon('x',18)}</button>`;
const heading=(title,hint='')=>`<div class="castHead"><div><h2>${title}</h2>${hint?`<small>${hint}</small>`:''}</div>${closeBtn}</div>`;
for(const box of [inspector,notepad]){
  box.addEventListener('click',e=>{if(e.target.closest('[data-close]'))box.close()});
  box.addEventListener('close',()=>{if(!box.open)box.replaceChildren()});
}

// God-only summaries come from the referee, never from votes or guessed roles.
const inspect={seat:1,matrix:false,room:0};
const scoreClass=n=>!Number.isInteger(n)?'unknown':n>=85?'extreme':n>=65?'high':n<=15?'trusted':n<=35?'low':'neutral';
function matrix(g){
 const heads=g.players.map(p=>`<th scope="col" title="${esc(p.name)}">${p.id}</th>`).join('');
 return `<div class="readMatrix"><table>
   <thead><tr><th>观察者 →</th>${heads}</tr></thead><tbody>${g.players.map(p=>{
      const reads=g.minds[p.id]?.reads||[];
      return `<tr><th scope="row"><button data-observer="${p.id}">${gameSeat(p)}${p.id} ${esc(p.name)}</button></th>
      ${g.players.map(t=>{
          if(t.id===p.id)return '<td class="selfCell">·</td>';
          const r=reads.find(row=>row.target===t.id);
          const desc=esc(`${p.id} 号 ${p.name} 对 ${t.id} 号 ${t.name} · ${r?.suspicion??'未记录'} ${r?.judgment||''}`);
          return `<td><button data-observer="${p.id}" data-target="${t.id}" class="score ${scoreClass(r?.suspicion)}" title="${desc}" aria-label="${desc}">${r?.suspicion??'—'}</button></td>`;
      }).join('')}</tr>`;
   }).join('')}</tbody>
   </table></div><p class="castTip">横看一位玩家对各席的${g.game_type==='beacon'?'需要协助的程度':g.game_type==='millions'?'竞争威胁评分':'怀疑度'}。点任一分数查看具体判断。破折号表示尚未记录。</p>`;
}
function perspective(g,p,m){
 const seen=m.day?`第 ${m.day} ${['beacon','millions'].includes(g.game_type)?'轮':'天'} · ${m.period} 更新`:p.agent?'本局尚无判断':'本人尚未填写';
 return `<div class="perspective">
  <div class="observer">
   ${gameSeat(p)}<div><h3>${p.id} 号 · ${esc(p.name)}</h3>
   <small>${esc(g.game_type==='beacon'?beaconUI.job(p.specialty):p.role||(g.game_type==='millions'?'未申报':'暗牌'))} · ${p.agent?'工作台成员':'真人'}${p.alive?'':' · 已出局'}</small></div>
   <small>${esc(seen)}</small>
  </div>
  <div class="observerNote"><b>个人判断</b><p>${esc(m.note||(p.agent?'还没有提交局势判断。':'真人可在自己的回合自愿填写。'))}</p></div>
  <div class="readRows">${g.players.filter(t=>t.id!==p.id).map(t=>{
     const r=m.reads.find(item=>item.target===t.id);
     return `<article class="readRow ${scoreClass(r?.suspicion)}" data-read="${t.id}">
       <div>${gameSeat(t)}<b>${t.id} · ${esc(t.name)}</b><strong>${r?.suspicion??'—'}</strong></div>
       <div class="readTrack">${r?`<i style="width:${Number(r.suspicion)}%"></i>`:''}</div>
       <p>${esc(r?.judgment||(r?'已评分，未写短评':'尚未判断'))}</p></article>`;
   }).join('')}</div>
 </div>`;
}
function inspectNow(seat,overview=false,live=false){
 const g=state?.table?.game;
 if(!gameUI.god||!g?.minds||gameUI.page!=='room')return;
 const focused=inspector.querySelector(':focus')?.dataset;
 const p=g.players[seat-1]||g.players[0],m=g.minds[p.id];
 const pos=live?inspector.querySelector('.mindContent')?.scrollTop||0:0;
 const left=live?inspector.querySelector('.readMatrix')?.scrollLeft||0:0;
 const tabLeft=live?inspector.querySelector('.perspectiveTabs')?.scrollLeft||0:0;
 Object.assign(inspect,{seat:p.id,matrix:overview,room:state.table.room});
 const active=state.table.room===state.table.current&&!g.result&&!g.paused;
 inspector.innerHTML=heading('玩家判断',`上帝模式 · 仅房主可见　#${state.table.room} · ${active?'随行动更新':g.result?'保留揭晓前的判断':'已暂停'}`)+
   `<div class="mindTools"><div class="castTabs"><button data-mode="player" aria-pressed="${!overview}">个人视角</button>
    <button data-mode="table" aria-pressed="${overview}">全桌热力图</button></div>
    <div class="readLegend"><span class="trusted">${g.game_type==='beacon'?'0 分工清晰':g.game_type==='millions'?'0 低威胁':'0 信任'}</span><span class="neutral">50 未定</span><span class="extreme">${g.game_type==='beacon'?'100 急需协助':g.game_type==='millions'?'100 高威胁':'100 怀疑是狼'}</span></div></div>
    <div class="mindContent">${overview?matrix(g):`
      <div class="perspectiveTabs">${g.players.map(t=>`<button data-observer="${t.id}" title="${esc(t.name)}" aria-label="查看 ${t.id} 号 ${esc(t.name)} 的判断" aria-pressed="${t.id===p.id}">${gameSeat(t)}<span>${t.id}</span></button>`).join('')}</div>
      ${perspective(g,p,m)}`}</div>`;
 if(!inspector.open)inspector.showModal();
 else if(focused?.mode)inspector.querySelector(`[data-mode="${focused.mode}"]`)?.focus({preventScroll:true});
 else if(focused?.observer)inspector.querySelector(`[data-observer="${p.id}"]`)?.focus({preventScroll:true});
 inspector.querySelector('.mindContent').scrollTop=pos;
 if(overview)inspector.querySelector('.readMatrix').scrollLeft=left;
 else if(live)inspector.querySelector('.perspectiveTabs').scrollLeft=tabLeft;
 else inspector.querySelector('.perspectiveTabs [aria-pressed=true]')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
inspector.addEventListener('click',e=>{
 const b=e.target.closest('button');
 if(!b)return;
 const d=b.dataset;
 if(d.mode||d.observer){
    inspectNow(+d.observer||inspect.seat,d.mode==='table');
    const hit=inspector.querySelector(`[data-read="${+d.target}"]`);
    if(hit){hit.classList.add('readFocus');hit.scrollIntoView({block:'nearest'})}
 }
});

// Human participants choose what to share. Drafts travel with the matching action only.
function openNote(){
 const g=state.table.game;
 if(!g?.me||!g.action||g.paused)return;
 const u=gameUI,m=g.my_mind||{note:'',reads:[]},draft=u.thought||m;
 notepad.dataset.turn=u.lastTurn;
 notepad.innerHTML=heading('我的判断','自愿填写，随本次行动提交。仅自己和开启上帝模式的房主可见。')+
 `<form id="humanNote"><section>
   <label>局势判断<textarea rows="2" maxlength="120" name="note" placeholder="下一轮想核实什么？">${esc(draft.note)}</textarea></label>
   <p>${g.game_type==='beacon'?'队友的分工需要协助吗？0 代表分工清晰，100 代表急需协助。':g.game_type==='millions'?'各席对你夺冠的威胁有多大？0 表示很低，100 表示极高。':'你认为各席是狼的可能性有多高？0 表示确信不是狼，100 表示确信是狼。'}留空保留原判断。</p>
   ${g.players.filter(p=>p.id!==g.me).map(p=>{
      const r=draft.reads.find(item=>item.target===p.id)||m.reads.find(item=>item.target===p.id);
      return `<div class="humanRead" data-subject="${p.id}">${gameSeat(p)}<b>${p.id} · ${esc(p.name)}</b>
       <input type="number" min="0" max="100" step="1" aria-label="${p.id} 号${g.game_type==='beacon'?'协助需求':g.game_type==='millions'?'威胁度':'怀疑度'}" placeholder="0–100" value="${r?.suspicion??''}">
       <input type="text" maxlength="60" aria-label="对 ${p.id} 号的判断" placeholder="一句观察（选填）" value="${esc(r?.judgment)}"></div>`;
   }).join('')}</section><div class="castFoot"><button type="button" data-close>取消</button><button type="submit" class="castPrimary">暂存本回合</button></div></form>`;
 notepad.showModal();
}
notepad.addEventListener('submit',e=>{
 e.preventDefault();
 if(notepad.dataset.turn!==gameUI.lastTurn){notepad.close();return}
 const reads=[];
 for(const row of $$('#humanNote [data-subject]')){
   const [score,remark]=row.querySelectorAll('input');
   const judgment=remark.value.trim();
   if(!score.value&&judgment){
     score.setCustomValidity('写短评时请同时填写分数');score.reportValidity();score.oninput=remark.oninput=()=>score.setCustomValidity('');return;
   }
   if(score.value!=='')reads.push({target:+row.dataset.subject,suspicion:+score.value,judgment});
 }
 gameUI.thought={reads,note:$('#humanNote textarea').value.trim()};
 saveHostDraft();
 notepad.close();
 const label=$('[data-insight="note"]');
 if(label)label.textContent='我的判断 · 已暂存';
});
function sync(){
 if(inspector.open){
    if(gameEl.childElementCount===0||!gameUI.god||gameUI.page!=='room'||state.table.room!==inspect.room||!state.table.game?.minds)inspector.close();
    else inspectNow(inspect.seat,inspect.matrix,true);
 }
 if(notepad.open&&(!gameEl.childElementCount||gameUI.page!=='room'||notepad.dataset.turn!==gameUI.lastTurn||!state.table.game?.action))notepad.close();
}
function controls(g){
 if(!gameUI.god||!g.minds)return '';
 const available=g.players.filter(p=>g.minds[p.id].reads.length||g.minds[p.id].note);
 const first=available[0]?.id||1;
 return `<div class="observeTools"><button data-insight="inspect" data-observer="${first}">${icon('card',16)}查看玩家判断</button>
  <button data-insight="matrix" data-observer="${first}">全桌热力图 ${icon('next',14)}</button>
  <small>${available.length} / ${g.players.length} 位已记录 · 点席位查看</small></div>`;
}
gameEl.addEventListener('click',e=>{
 const b=e.target.closest('[data-insight]');
 if(!b||gameUI.busy||!state?.table)return;
 const d=b.dataset;
 if(d.insight==='inspect'||d.insight==='matrix')inspectNow(+d.observer,d.insight==='matrix');
 if(d.insight==='note')openNote();
});
return {controls,sync};
})();
