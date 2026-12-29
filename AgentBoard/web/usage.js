'use strict';
const usagePanel=(()=>{
 const dlg=$('#usageDialog'),body=$('#usageBody');
 const names=Object.assign(Object.create(null),{seal:'密封申报',negotiate:'谈判',respond:'答复买退',final:'密封终选',review:'复盘',
    plan:'狼队密谈',kill:'选刀',check:'查验',brew:'用药',award:'赛后评选',run:'竞选',campaign:'竞选发言',
    elect:'选举',talk:'发言',vote:'投票',last:'遗言',duel:'平票发言',revote:'复投',shoot:'开枪',transfer:'移交警徽',
    contribute:'秘密贡献'});
 let room=0,revision=0;
 const number=n=>Number.isFinite(n)?n.toLocaleString('zh-CN'):'—';
 const seconds=ms=>ms>=1000?(ms/1000).toFixed(1)+' 秒':number(ms)+' 毫秒';
 const counter=(label,n)=>`<div><span>${label}</span><b>${n}</b></div>`;
 const tally=s=>`${number(s.succeeded)} / ${number(s.failed)} / ${number(s.cancelled)}`;
 const close=()=>{room=0;body.innerHTML='';if(dlg.open)dlg.close()};
 async function sync(){
    if(!dlg.open)return;
    const table=state?.table,g=table?.game,ticket=++revision,god=!!gameUI.god;
    if(gameUI.page!=='room'||table?.room!==room||!g){close();return}
    let usage=table.usage; // An older host still supplies an inline summary.
    if(!usage){
       const current=()=>dlg.open&&ticket===revision&&state?.table?.room===room&&!!gameUI.god===god;
       if(!body.innerHTML||!god&&g.status==='playing')body.textContent='正在读取用量…';
       try{
          const result=await api('game-usage',{room,god});
          if(!current())return;
          if(result.room!==room||!result.usage)throw Error('stale');
          usage=result.usage;
       }catch{
          if(current())body.textContent='暂时无法读取用量，请关闭后重新打开。';
          return;
       }
    }
    const t=usage.total;
    const hidden=usage.hidden||(!gameUI.god&&(g.game_type||'wolf')==='wolf'&&g.status==='playing');
    $('#usageTitle').textContent=`本局模型用量 · #${room}`;
    if(hidden||!t){
       body.innerHTML='<p class="usageHint">为保护夜间身份，狼人杀对局中的用量会在揭晓后显示。开启上帝模式可提前查看。</p>';
       return;
    }
    const active=body.querySelector?.('.usageRows');
    const y=active?.scrollTop||0,x=active?.scrollLeft||0,focused=active&&document.activeElement===active;
    const summary=`${usage.warning?`<p class="usageHint" role="status">${esc(usage.warning)}</p>`:''}<div class="usageGrid">
      ${counter('请求次数',number(t.calls))}${counter('其中重试',number(t.retries))}${counter('累计耗时',seconds(t.elapsed_ms))}
      ${counter('成功',number(t.succeeded))}${counter('失败',number(t.failed))}${counter('取消',number(t.cancelled))}
    </div>`;
    if(usage.limited||(!gameUI.god&&g.status==='playing')){
       body.innerHTML=summary+'<p class="usageHint">为保护秘密行动，输入规模、模型明细和用量回执会在结算后显示。开启上帝模式可提前查看。</p>';
       return;
    }
    body.innerHTML=summary+`<h3>输入规模</h3><p>用户输入 ${number(t.input_chars)} 个字符，估算 ${number(t.estimated_input_tokens)} 个 Token。仅计算发往模型的用户 JSON，逐次按 UTF-8 字节数除以 3 向上取整。</p>
    <h3>供应商回执 <span>${number(t.measured_calls)} / ${number(t.calls)} 次</span></h3>
    ${t.measured_calls?`<div class="usageGrid measured">${counter('输入 Token',number(t.input_tokens))}${counter('输出 Token',number(t.output_tokens))}${counter('合计 Token',number(t.total_tokens))}</div><p>仅合计实际收到的字段，缺失项用横线表示。回执可能含提示词、推理等用量。合计优先沿用供应商口径，可能与输入和输出之和不同。</p>`:
       '<p>暂未收到用量回执。实测栏只显示供应商返回的 Token 数。</p>'}
    ${usage.rows.length?
       `<h3>按模型与行动</h3><div class="usageRows" tabindex="0" role="region" aria-label="用量明细，可横向滚动">
       <table><thead><tr><th>模型 · 行动</th><th>成功 / 失败 / 取消</th><th>重试</th><th>耗时</th><th>输入字符</th><th>估算输入</th><th>实测输入</th><th>实测输出</th><th>实测合计</th><th>回执 / 请求</th></tr></thead>
       <tbody>${usage.rows.map(r=>`<tr><th scope="row">${esc(r.model||r.provider||'未指定')}<small>${esc(names[r.action]||r.action)}</small>${r.binding?'<small>接入版本 '+esc(r.binding)+'</small>':''}</th>
       <td>${tally(r)}</td><td>${number(r.retries)}</td><td>${seconds(r.elapsed_ms)}</td><td>${number(r.input_chars)}</td><td>${number(r.estimated_input_tokens)}</td><td>${number(r.input_tokens)}</td><td>${number(r.output_tokens)}</td><td>${number(r.total_tokens)}</td><td>${number(r.measured_calls)} / ${number(r.calls)}</td></tr>`).join('')}</tbody></table></div>`:
       '<p class="usageHint">没有已记录的模型调用。旧存档的历史用量无法补算。</p>'}`;
    const next=body.querySelector?.('.usageRows');
    if(next){next.scrollTop=y;next.scrollLeft=x;if(focused)next.focus({preventScroll:true})}
 }
 $('#usageClose').onclick=close;
 dlg.onclose=()=>{if(!dlg.open){room=0;body.innerHTML=''}};
 return {sync,open(){room=state.table.room;if(!dlg.open)dlg.showModal();sync()}};
})();
