"use strict";
const el = key => document.querySelector(key);
const esc = value => String(value ?? '').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const icons = {
  upload:'M12 15V3m-5 5 5-5 5 5M4 14v5q0 2 2 2h12q2 0 2-2v-5',
  back:'M14 5l-7 7 7 7', next:'M9 5l7 7-7 7', library:'M4 4h6v16H4zm9 1 5-1 3 15-5 1z',
  sun:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
  moon:'M20.8 14A9 9 0 0 1 10 3.2 9 9 0 1 0 20.8 14Z',
  dice:'M12 2 3 7v10l9 5 9-5V7zM3 7l9 4 9-4m-9 4v11M7 13v.3m10-1v.2m-2 3v.2',
  bookmark:'M6 4q0-1 1-1h10q1 0 1 1v17l-6-4-6 4Z',
  play:'M6 4l13 8-13 8Z', pause:'M8 5v14m8-14v14', close:'M6 6l12 12M6 18 18 6',
  people:'M9 12a4 4 0 1 0 0-8 4 4 0 1 0 0 8m-7 8a7 7 0 0 1 14 0M16 5q6 3 1 7m1 2q4 2 4 6',
  compass:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M16 8l-3 6-5 2 3-6Z',
  eye:'M1 12q11-15 22 0-11 15-22 0zm14 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  book:'M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4q-6-1-10 2v15',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4 2.7q-1 .4-1 2M12 17h.01',
};
function icon(name,size=17){
  return `<svg width="${size}" height="${size}" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[name]}"/></svg>`;
}
function choices(items,value) {
  return items.map(x=>`<option value="${esc(x)}" ${x===value?'selected':''}>${esc(x)}</option>`).join('');
}
function when(date) {
  return new Date(date).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
}
function stageText(g) {
  if(g.pf){
    const c=g.pf.combat, who=c.actors[c.actor]?.name||'选手';
    return {opening:'主持人准备开场',act:`${who} 选择行动`,human:'轮到你行动',
      judge:`${who} 的骰点已保存，等待主持叙述`,ended:g.won?'小队通过试炼':'本次试炼未通过'}[g.task];
  }
  const who = g.actor ? `${g.actor} 号${g.cards[g.actor-1]?' · '+g.cards[g.actor-1].name:''}` : '';
  return {character:`${who} 准备职业和专长`, opening:'主持人布置秘密任务并开场', act:`${who} 行动`,
    human:'轮到你行动', judge:`主持人裁定 ${who} 的行动`, ending:'主持人书写结局',
    ended:g.won?'团队目标达成':'团队目标未达成'}[g.task];
}
function rollText(r) {
  const special = r.die===20?'大成功':r.die===1?'大失败':r.passed?'成功':'失败';
  return `${r.skill} · ${r.difficulty}　D20 ${r.die} + ${r.bonus} = ${r.total}　目标 ${r.target}　${special}`;
}
function estimate(form) {
  if(form.mode!=='ai')return {prep:0,total:0};
  const prep=1, human=Number(form.human);
  if(form.system==='pf2e'){
    // Include the independent guard, three one-action moves per turn and the GM narration.
    const rounds=ui.home.pf.max_rounds;
    return {prep,total:prep+rounds*3*(2*(form.size+1)-human)};
  }
  return {prep,total:prep+form.rounds*(2*form.size-human)+1};
}
const ui = {home:null, form:null, id:'', state:null, timer:0, epoch:0, busy:false, reveal:false, stamp:'', toast:0};
// Standalone campaigns don't load the workbench. Reserve real nicknames
// before numbering duplicates. The option value always stays the member ID.
function agentLabels(){
  const names=ui.state?.agent_names??ui.home?.agent_names??{};
  const ids=ui.state?.agent_names?Object.keys(names):ui.home?.agents??Object.keys(names);
  const rows=ids.map((id,i)=>[id,Object.hasOwn(names,id)&&names[id]||'成员 '+(i+1)]);
  const counts=new Map(), next=new Map(), labels=new Map();
  for(const [,name] of rows)counts.set(name,(counts.get(name)||0)+1);
  for(const [id,name] of rows){
    let label=name;
    if(counts.get(name)>1){
      let n=next.get(name)||0;
      do{label=name+' · '+(++n)}while(counts.has(label));
      next.set(name,n);
    }
    labels.set(id,label);
  }
  return labels;
}
function agentName(id){
  return agentLabels().get(id)||'暂时不可用';
}
function slots(f){
  const keys=f.system==='pf2e'?['gm','npc']:['gm'];
  for(let i=Number(f.human);i<f.size;i++)keys.push(i);
  return keys;
}
function slotValue(f,key){
  return typeof key==='number'?f.seats[key]:f[key];
}
function setSlot(f,key,value){
  if(typeof key==='number')f.seats[key]=value;
  else f[key]=value;
}
function fillSlots(f,agents){
  if(f.mode!=='ai')return;
  const available=new Set(agents), empty=[];
  for(const key of slots(f)){
    const previous=slotValue(f,key);
    // A disabled member needs an explicit replacement before a paid request.
    if(previous&&!agents.includes(previous))continue;
    if(!available.delete(previous))empty.push(key);
  }
  const next=available.values();
  for(const key of empty)setSlot(f,key,next.next().value||'');
}
function assignmentError(f){
  if(f.mode!=='ai')return '';
  const ids=slots(f).map(key=>slotValue(f,key)), agents=ui.home.agents;
  if(ids.length>agents.length){
    return `本场需要 ${ids.length} 位不同成员，目前有 ${agents.length} 位。请${f.size>1?'减少人数、':''}${f.human?'':'选择「我参与」、'}启用更多成员或改用离线体验。`;
  }
  if(ids.some(id=>id&&!agents.includes(id)))return '有成员已停用或不再可用，请重新选择对应席位。';
  return new Set(ids).size===ids.length&&ids.every(id=>agents.includes(id))?'':'请为每个位置选择不同的可用成员。';
}
function agentChoices(f,key){
  const value=slotValue(f,key), agents=ui.home.agents, labels=agentLabels();
  const missing=value?'成员已不可用':'缺少成员';
  return (agents.includes(value)?'':`<option value="" selected disabled>${missing}</option>`)+agents.map(id=>{
    const other=slots(f).find(k=>k!==key&&slotValue(f,k)===id);
    const label=other==='gm'?'主持':other==='npc'?'守卫':(other+1)+' 号';
    return `<option value="${esc(id)}" ${value===id?'selected':''}>${esc(labels.get(id))}${other===undefined?'':'（与'+label+'互换）'}</option>`;
  }).join('');
}
function memberPicker(f,key,mine=false){
  const id=slotValue(f,key), available=ui.home.agents.includes(id);
  const cards=ui.home.agent_cards;
  const card=available&&cards&&Object.hasOwn(cards,id)?cards[id]:null;
  const name=mine?'我':available?agentName(id):'待选';
  const photo=!mine&&card?.avatar?`<img alt="" src="/api/campaign?avatar=${encodeURIComponent(id)}&amp;v=${encodeURIComponent(card.avatar)}">`:'';
  const field=typeof key==='number'?'seat.'+key:key;
  const label=key==='gm'?'AI 主持':key==='npc'?'守卫成员':(key+1)+' 号成员';
  const status=mine?'本人':available?'可用':id?'已停用':'待分配';
  return `<label class="memberPicker"><span class="memberBadge" aria-hidden="true">${esc(Array.from(name)[0])}${photo}</span>
    <span class="seatLabel">${label} · ${status}</span>
    <select name="${field}" aria-label="${label}" ${mine?'disabled':''}>${mine?'<option>我</option>':agentChoices(f,key)}</select></label>`;
}
function defaultForm(info) {
  const book=info.worldbooks?.find(b=>b.id===info.stories[0].id);
  const builds=info.pf?.builds||[];
  const count=info.agents.length;
  const f={story:info.stories[0].id, title:info.stories[0].title, premise:'',
    size:count?Math.max(1,Math.min(info.game.default,count-1)):info.game.default,
    system:'classic', alternateTitle:'港湾试炼', npc:'', extended_rules:false, extended_world:false,
    builds:info.game.sizes.map((_,i)=>builds[i%builds.length]?.id), tailored:{},
    rounds:book?.rounds||3, mode:count?'ai':'demo', gm:'', human:count===1, manual:false,
    books:[...(book?.suggested||[])], savedBooks:{}, worldbooks:[], reference:false, local_lore:false, roundsEdited:false,
    seats:info.game.sizes.map(()=>''),
    hero:{name:'',job:'',trait:'',bond:'',skill:info.skills[0]}};
  fillSlots(f,info.agents);
  return f;
}
function configuration(f) {
  const error=assignmentError(f);
  if(error)throw new Error(error);
  const demo=f.mode==='demo';
  const selected=f.worldbooks?.length?{worldbooks:f.worldbooks.map(({id,rev})=>({id,rev}))}:{};
  if(f.system==='pf2e'){
    const pin=ui.home.pf.versions;
    return {action:'create',ruleset_id:'pf2e',ruleset_version:pin.ruleset_version,story:'harbor',
      title:f.title,mode:f.mode,gm:demo?'demo':f.gm,npc:demo?'demo':f.npc,
      seats:Array.from({length:f.size},(_,i)=>f.human&&!i?null:demo?'demo':f.seats[i]),
      builds:f.builds.slice(0,f.size).map((id,i)=>id==='custom'?{...f.tailored[i].options}:id),
      extended_rules:f.extended_rules,extended_world:f.extended_world,...selected,
      ...(!f.extended_rules&&!f.extended_world?{pin}:{})};
  }
  return {action:'create', story:f.story, title:f.title, premise:f.premise,
    books:f.books.filter(Boolean), reference:!demo&&f.reference===true,...selected,
    ...(f.local_lore&&ui.home.classic?.local_lore?{local_lore:true}:{}),
    mode:f.mode, gm:demo?'demo':f.gm, rounds:f.rounds, hero:f.human&&f.manual?f.hero:null,
    seats:Array.from({length:f.size},(_,i)=>f.human&&!i?null:demo?'demo':f.seats[i])};
}
function art(id) {
  if(id==='harbor')return harborArt();
  const scene=/^[a-z]{1,24}$/.test(id)&&id!=='train'&&id!=='custom'?'#'+id:'';
  return `<img class="art" alt="" src="/trpg.svg${scene}">`;
}
// Original harbor illustration. The same scene is used for the cover and the save thumbnail.
function harborArt(){
  return `<svg class="art port" aria-hidden="true" viewBox="0 0 740 340" preserveAspectRatio="xMidYMid slice">
    <rect width="740" height="340" fill="#8875ae"/>
    <path d="M0 99L180 77 490 89 740 51V288H0Z" fill="#d9909b"/>
    <path d="M0 145L433 106 540 124 740 99V270H0Z" fill="#f9b381"/>
    <circle cx="523" cy="144" r="80" fill="#ffe9af"/>
    <path d="M325 118l124-21 8 6 64 1-70 8 60 4zm217-50 73-4 18-7 105 5-74 6 61 4-131 6z" fill="#ffdfb3"/>
    <path d="M0 180L120 137 231 184 322 93 368 165 413 145 505 194 668 119 740 132V251H0Z" fill="#92638b"/>
    <path d="M0 241V161L108 186V120l16-36 15 36v65l129 12v-38l34-3v-25l8-8 9 8v44l26-2v-28l5-55 6 54v31l26 9v15l19 2v-41l7-17 6 17v29h17v22h16v-18l12-11 12 11v6h113v-16h15v-18l6-12 6 12v22h47v-87l16-41 13 41v84l84-16v102z" fill="#584a77"/>
    <path d="M0 227L740 211V340H0Z" fill="#706396"/>
    <path fill="#ffbc87" d="M384 229l266-6-114 9 55 3-113 8 40 4-90 17 184-17-60-5 87-12-168 1zM377 279l197-21-84 17 65 1-187 23 89-17zM515 313l144-18-50 13z"/>
    <g fill="#292744"><path d="M632 224l5-89 8-8v-16l-7-3 20-28 19 28-8 3v16l7 8 5 89zM610 226v-24l45-23 38 8v-23l18-10 11 8v24l18-5v53z"/>
    <path d="M445 223l135-13-15 20-96 3zm65-3V86h3v134zM469 213l37-108-2 104zM520 108l50 89-49 7q17-41-1-96"/>
    <path d="M511 89l46 4-11 4 5 6-40-4zM0 340v-69l106-24h162l78 38 99 21 69 34zM740 280l-107 3-96 57h203z"/>
    <path d="M608 318l4-62 14-2 3 65zm91-15-4-84 18 1 3 80z"/></g>
    <path fill="#ffd789" d="M650 111h14v16h-14zm-3 42h6v11h-6zm13 23h6v11h-6zm43 4h6v8h-6zM498 93h7v6h-7z"/>
    <g stroke="#312844" fill="none" stroke-width="4"><path d="M618 266q52 33 85-34 14 19 38 17"/>
    <path stroke-width="3" d="M425 74q12-4 18 3 4-10 14-11m-43-13q8-3 14 2 3-7 10-9m133 59q9-4 14 3 3-7 12-8"/></g>
  </svg>`;
}
const pfAttributes={str:'力量',dex:'敏捷',con:'体质',int:'智力',wis:'感知',cha:'魅力'};
const pfSkills={arcana:'奥法',academia_lore:'学术学识',intimidation:'威吓',acrobatics:'杂技',crafting:'手艺',
  diplomacy:'交涉',medicine:'医疗',occultism:'神秘',society:'社群',stealth:'隐秘',athletics:'运动',
  performance:'表演',deception:'欺骗',nature:'自然',survival:'生存',religion:'宗教',thievery:'巧手'};
const signed=n=>n>=0?'+'+n:String(n);
function pfStats(card){
  const list=fields=>fields.map(esc).join('、');
  return `<div class="abilityGrid">${Object.entries(card.attributes).map(([key,val])=>
    `<span>${esc(pfAttributes[key]||key)}<b>${esc(signed(val))}</b></span>`).join('')}</div>
    <p>${esc(card.ancestry)} · ${esc(card.background)} · ${esc(card.class_name)} ${card.level} 级 · 速度 ${card.speed} 尺</p>
    <p><b>专长</b> ${list(card.feats)}</p>
    <p><b>装备</b> ${list(card.equipment)}</p>
    <p><b>演武法术</b> ${list(card.spells)}</p>
    <p><b>一环准备</b> ${list(card.prepared_names)}</p>
    <details class="training"><summary>属性提升和技能 ${icon('next',14)}</summary>
      <p>${Object.entries(card.boosts).map(([key,keys])=>
        `${esc(({ancestry:'族裔',background:'背景',wizard:'职业',free:'自由'})[key]||key)} · ${list(keys.map(x=>pfAttributes[x]||x))}`).join('<br>')}</p>
      <p>${Object.entries(card.skills).map(([key,val])=>esc((pfSkills[key]||key)+' '+signed(val))).join('　')}</p>
    </details>`;
}
function pfPicker(f){
  const meta=ui.home.pf, build=seatBuild(f,f.preview||0);
  return `<div class="cover pfCover">${art('harbor')}<div><span>格拉里昂 · 阿布萨洛姆港</span>
    <h2>港湾试炼</h2><p>铜钟响，沙漏倒转。你和同伴要在三分钟内击退浮台守卫，争取登上探险船的机会。</p></div></div>
    <section class="library panel buildPreview" aria-live="polite">
      <h2>${icon('people',20)}${(f.preview||0)+1} 号 · ${esc(build.title)} <small>生命 ${build.hp}</small></h2>
      <p class="hint">${esc(build.description)}</p>${pfStats(build)}
    </section>
    <details class="brief panel pfSources" ${meta.local_rules||meta.local_world?'open':''}>
      <summary>规则和世界书 ${icon('next',16)}</summary>
      <p>PF2e 重制版 · ${esc(meta.versions.ruleset_version)} · 格拉里昂 ${esc(meta.versions.worldbook_version)}。开局后锁定版本。本场只自动结算菜单中的动作。</p>
      ${meta.local_rules?`<label class="check"><input type="checkbox" name="extended_rules" form="create" ${f.extended_rules?'checked':''}>启用本机扩展规则索引</label>`:''}
      ${meta.local_world?`<label class="check"><input type="checkbox" name="extended_world" form="create" ${f.extended_world?'checked':''}>启用本机世界书与地理索引</label>`:''}
      ${(meta.local_rules||meta.local_world)?'<p>含本机资料的存档需要相同的索引才能恢复。AI 跑团会向所选模型发送该身份可见的内容。</p>':''}
    </details>`;
}
function pfSeats(f){
  const ai=f.mode==='ai', options=ui.home.pf.builds;
  const seats=f.builds.slice(0,f.size).map((id,i)=>{
    const mine=f.human&&!i;
    return `<div class="pfSeat">
      <button type="button" data-do="preview" data-id="${i}" aria-label="预览 ${i+1} 号构筑" aria-pressed="${i===(f.preview||0)}">${mine?'我':i+1}</button>
      <select name="build.${i}" aria-label="${i+1} 号构筑">${options.map(b=>`<option value="${esc(b.id)}" ${b.id===id?'selected':''}>${esc(b.title)}</option>`).join('')}
        ${f.tailored[i]?`<option value="custom" ${id==='custom'?'selected':''}>自选学者</option>`:''}</select>
      <button type="button" class="tailor" data-do="tailor" data-id="${i}" aria-label="调整 ${i+1} 号构筑" aria-haspopup="dialog">调整</button>
      ${ai?memberPicker(f,i,mine):''}
    </div>`;
  }).join('');
  return `<section class="pfSeats"><h3>席位与构筑</h3>${seats}</section>
    <p class="hint">${ai?`开场调用主持一次。每次行动由主持叙述一次，AI 行动另调用一次。全程最多 ${estimate(f).total} 次，各席只收到自己的私密资料。`:
      '本机自动扮演其余角色和主持，不调用模型。'}每回合 3 个动作，最多 ${ui.home.pf.max_rounds} 轮。</p>`;
}
function seatBuild(f,i){
  return f.builds[i]==='custom'?f.tailored[i]:ui.home.pf.builds.find(b=>b.id===f.builds[i])||ui.home.pf.builds[0];
}
const buildFields={background:'背景自由提升',free:'第四项自由提升',general:'传承通用专长',
  weapon:'联结武器',attack:'攻击戏法',prepared:'一环第二槽',training:'天生技能'};
const buildValues={...pfAttributes,fleet:'健步',toughness:'健壮',dagger:'匕首',club:'木棒',arc:'电弧',
  projectile:'念动射弹',barrage:'力能弹幕',armor:'秘法护甲',scout:'隐秘、运动',speaker:'欺骗、表演',naturalist:'自然、宗教'};
function tailor(i){
  const current=seatBuild(ui.form,i);
  dialog(`调整 ${i+1} 号构筑`,`<form id="pfBuild" data-seat="${i}">
    <p class="hint">一级人类学者法师。族裔提升智力与敏捷，背景和职业各提升智力，前三项自由提升为智力、敏捷和体质。</p>
    <div class="row">${Object.entries(ui.home.pf.choices).map(([k,values])=>
      `<label>${esc(buildFields[k])}<select name="${esc(k)}">${values.map(v=>`<option value="${esc(v)}" ${v===current.options[k]?'selected':''}>${esc(buildValues[v])}</option>`).join('')}</select></label>`).join('')}</div>
    <div id="buildSummary" role="status"></div>
    <button type="submit" class="primary" disabled>采用构筑</button>
  </form>`,'tailor');
  updateBuild(el('#pfBuild'));
}
async function updateBuild(form){
  const ticket=ui.buildTicket=(ui.buildTicket||0)+1;
  const panel=el('#buildSummary'), save=el('#pfBuild button');
  ui.buildResult=null;
  save.disabled=true;
  try{
    const build=Object.fromEntries(new FormData(form));
    const card=await api('',{action:'preview_build',build});
    if(ticket!==ui.buildTicket||form!==el('#pfBuild'))return;
    panel.innerHTML=`<div class="buildPreview">
      <p><b>生命 ${card.hp}　防御 ${card.ac}　武器攻击 ${signed(card.attack)}　法术 DC ${card.spell_dc}</b></p>
      <p>强韧 ${signed(card.fortitude)} · 反射 ${signed(card.reflex)} · 意志 ${signed(card.will)}</p>
      ${pfStats(card)}</div>`;
    ui.buildResult=card;
    save.disabled=false;
  }catch(err){
    if(ticket===ui.buildTicket&&form===el('#pfBuild'))panel.textContent=err.message;
  }
}
function applyBuild(form){
  const i=Number(form.dataset.seat), f=ui.form;
  if(!ui.buildResult||form!==el('#pfBuild'))return;
  f.tailored[i]=ui.buildResult;
  f.builds[i]='custom';
  f.preview=i;
  ui.buildResult=null;
  el('#modal').close();
  drawHome(`[data-do="tailor"][data-id="${i}"]`);
}

const loreClasses={history:'历史',organization:'组织',world:'世界',region:'地区',city:'城市',person:'人物',
  culture:'文化',religion:'宗教',index:'索引',scene:'场景',location:'地点',lore:'设定'};
function loreEntries(entries,names){
  return entries.map(e=>`<div class="entry">
      <strong>${esc(e.book)}</strong><small>${esc(loreClasses[e.category]||'设定')} · ${esc(e.keyword)}${e.truncated?' · 摘录':''}</small>
      <p>${esc(e.text)}</p>
      ${e.references.map(r=>`<button type="button" data-do="reference" data-id="${esc(r.stable_id)}">${esc(r.name)} · ${r.edition?'重制版':'旧版只读'} ${icon('next',12)}</button>`).join('')}
      ${e.rule_ids.map(id=>ruleLink(id,names[id])).join('')}
      <small>${pfSource(e.source)}</small></div>`).join('');
}
function pfLore(g){
  const t=g.pf.tokens, trace=g.pf.narration;
  const reasons={limit:'条数或节点上限',cooldown:'已有计时',budget:'容量不足',secondary:'副词条件',
    history_budget:'近期剧情预算',delay:'尚未到期'};
  const filtered=counts=>Object.entries(counts).map(([key,n])=>`${esc(reasons[key]||key)} ${esc(n)}`).join(' · ');
  const reason={constant:'常驻',link:'关联',sticky:'延续',keyword:'关键词'};
  const traceView=trace?`<details class="training"><summary>上次主持调用 · ${trace.hits.length} 条设定 · ${trace.rules.length} 条规则 ${icon('next',14)}</summary>
    <p>检索 ${esc(trace.elapsed_ms)} 毫秒。世界书 ${trace.tokens.lore}，规则 ${trace.tokens.rules}，角色与战况 ${trace.tokens.character}，近期剧情 ${trace.tokens.events}。按 UTF-8 字节估算，含格式与生成预留后剩余 ${trace.tokens.remaining}。</p>
    ${filtered(trace.filtered)?`<p>过滤 · ${filtered(trace.filtered)}</p>`:''}
    ${trace.hits.map(h=>`<p>${esc(h.title||h.id)} · ${esc(reason[h.reason]||h.reason)}${h.truncated?' · 摘录':''}<small>${pfSource(h.source)}</small></p>`).join('')}
    ${trace.rules.map(id=>ruleLink(id,g.pf.rule_names[id])).join('')}
    </details>`:'';
  return `<p class="sources">公开预览 · ${g.worldbook.length} 条 · 约 ${t.lore} Token</p>
    ${traceView}
    <details class="training"><summary>本次检索预算 ${icon('next',14)}</summary>
      <p>按 UTF-8 字节保守估算。公开预览使用 ${t.used}，预留 ${t.reserve}，剩余 ${t.remaining}。各席调用另计。</p>
      ${filtered(g.pf.filtered)?`<p>过滤 · ${filtered(g.pf.filtered)}</p>`:''}
    </details>${loreEntries(g.worldbook,g.pf.rule_names)}`;
}
function classicEntries(result){
  const labels={constant:'常驻',sticky:'延续',link:'关联',keyword:'关键词'};
  return result.worldbook.map((entry,i)=>{
    const hit=result.lore.hits[i], label=labels[hit.reason]||'情景';
    const source=hit.source&&hit.source!==entry.book?hit.source.replace('https://zh.wikisource.org/zh-hans/','维基文库 · '):'';
    return `<div class="entry"><strong>${esc(entry.keyword)}</strong><small>${esc(entry.book)}${entry.keyword===label?'':' · '+esc(label)}${hit.truncated?' · 摘录':''}</small>
      <p>${esc(entry.text)}</p>${source?`<small>${esc(source)}</small>`:''}</div>`;
  }).join('');
}
function classicLore(g){
  const {tokens,filtered,nodes,version}=g.lore;
  const names={cooldown:'计时中',limit:'达到上限',budget:'容量不足',secondary:'副关键词不符',delay:'尚未到期'};
  const reasons=Object.entries(filtered).map(([k,n])=>`${esc(names[k]||k)} ${esc(n)}`).join(' · ');
  return `<p class="sources">${g.books.map(esc).join(' · ')}</p>
    <details class="training" data-card="classicBudget"><summary>公开预览 · 约 ${esc(tokens.lore)} Token ${icon('next',14)}</summary>
      <p>${esc(version)} · 检查了 ${esc(nodes)} 条。按 UTF-8 字节保守估算，含格式使用 ${esc(tokens.used)}，可用总额 ${esc(tokens.context)}。各席实际输入按模型容量另计。</p>
      ${reasons?`<p>过滤 · ${reasons}</p>`:''}
    </details>${classicEntries(g)||'<p>当前情景暂无匹配的公开条目。</p>'}`;
}
function loreDialog(g){
  const search=g.pf||g.lore?`<form id="pfBrowse" role="search"><label>查阅公开设定或地名
    <input name="query" maxlength="100" placeholder="${g.pf?'如 阿布萨洛姆':'输入关键词或别名'}" required autocomplete="off"></label>
    <button class="primary">查阅</button></form><p class="hint">本次查询不会写入剧情或交给模型。</p>
    <div id="loreResults" class="brief lore" role="status"></div><h3>当前场景</h3>`:'';
  dialog('世界书',`${search}<div class="brief lore currentLore">${loreBody(g)}</div>`,'lore');
  if(g.lore)el('#pfBrowse input')?.focus({preventScroll:true});
}
async function lookupLore(query){
  const panel=el('#loreResults'), ticket=ui.loreTicket=(ui.loreTicket||0)+1;
  panel.textContent='正在查阅…';
  try{
    const r=await api('',{action:'lookup_lore',id:ui.id,query});
    if(ticket!==ui.loreTicket||panel!==el('#loreResults'))return;
    if(r.lore&&r.turn!==ui.state.game.turn){
      panel.textContent='场景已推进，请重新查阅。';
      return;
    }
    panel.innerHTML=`<small>${r.worldbook.length} 条${r.lore?'公开结果':'非常驻命中'} · 本地检索 ${esc(r.diagnostics.elapsed_ms)} 毫秒</small>
      ${(r.lore?classicEntries(r):loreEntries(r.worldbook,r.rule_names))||'<p>没有匹配的公开条目。</p>'}`;
  }catch(err){
    if(ticket===ui.loreTicket&&panel===el('#loreResults'))panel.textContent=err.message;
  }
}
function pfSource(source){
  if(!source)return '';
  if(/^https:\/\/(github\.com|[\w.-]*paizo\.com|2e\.aonprd\.com)\//i.test(source)&&
     !/[^A-Za-z0-9%:.&+_#/?=-]/.test(source)){
    const host=source.split('/')[2].toLowerCase();
    if(['github.com','2e.aonprd.com','paizo.com'].includes(host)||host.endsWith('.paizo.com'))
      return `<a href="${esc(source)}" target="_blank" rel="noopener noreferrer">${esc(host)} ↗</a>`;
  }
  return esc(source);
}
const ruleKinds={spell:'法术',action:'动作',feat:'专长',archetype:'原型',class:'职业',condition:'状态',weapon:'武器',
  item:'物品',ancestry:'族裔',background:'背景',heritage:'传承',classfeature:'职业特性',definition:'规则定义',npc:'生物'};
function ruleLink(id,text=''){
  return `<button type="button" data-do="rule" data-id="${esc(id)}">${esc(text||id)} ${icon('next',12)}</button>`;
}
function pfEvidence(rows){
  return rows.map(r=>{
    const cost=Array.isArray(r.action_cost)?r.action_cost.join(' / '):r.action_cost;
    const facts=[r.level!=null?'等级 '+r.level:null,cost!=null&&cost!==''?'动作 '+cost:null,
      r.rarity,...(r.traditions||[]),...(r.traits||[])].filter(Boolean);
    return `<article class="ruleResult">
      <small>${esc(ruleKinds[r.kind]||r.kind)} · ${r.remaster?'重制版':'旧版资料，仅供查阅'}</small>
      <h3>${esc(r.name)}</h3>${r.aliases?.length?`<p>${r.aliases.map(esc).join(' · ')}</p>`:''}
      <p>${facts.map(esc).join(' · ')}</p>
      ${r.prerequisites?.length?`<p><b>前置条件</b> ${r.prerequisites.map(p=>esc(typeof p==='string'?p:JSON.stringify(p))).join('、')}</p>`:''}
      <details><summary>规则字段与来源 ${icon('next',15)}</summary>
        ${Object.keys(r.mechanics||{}).length?`<pre>${esc(JSON.stringify(r.mechanics,null,2))}</pre>`:'<p>只支持检索，未提供可自动执行的字段。</p>'}
        ${r.unsupported?.length?`<p>未解析字段 · ${r.unsupported.map(esc).join('、')}</p>`:''}
        <p>${esc(r.publication)} · ${esc(r.license)} · ${pfSource(r.source)}</p>
        ${r.remaster&&r.links?.length?`<div class="proof"><p>关联条目</p>${r.links.map(id=>ruleLink(id)).join('')}</div>`:''}
        <small>数据版本 ${esc(r.version)}<br>SHA-256 ${esc(r.hash)}</small></details>
      <code>${esc(r.stable_id)}</code>
    </article>`;
  }).join('');
}
function rulebook(query='',reference=false){
  dialog('规则查阅',`<form id="pfLookup" role="search">
    <label>规则名或稳定编号<input name="query" value="${esc(query)}" placeholder="如 侦测魔法 或 Detect Magic" maxlength="100" autocomplete="off"></label>
    <label>类别<select name="kind"><option value="">全部</option>
      ${Object.entries(ruleKinds).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label>
    <button class="primary">查询</button>
    <details class="pfFilters"><summary>属性筛选 ${icon('next',14)}</summary>
      <div class="row">
        <label>法术环级<select name="rank"><option value="">不限</option>${choices([1,2,3,4,5,6,7,8,9,10])}</select></label>
        <label>施法传承<select name="tradition"><option value="">不限</option><option value="arcane">奥术</option>
          <option value="divine">神术</option><option value="occult">异能</option><option value="primal">原能</option></select></label>
        <label>稀有度<select name="rarity"><option value="">不限</option><option value="common">普通</option>
          <option value="uncommon">罕见</option><option value="rare">稀有</option><option value="unique">独特</option></select></label>
        <label>特征<input name="trait" placeholder="如 attack" maxlength="64" autocomplete="off"></label>
      </div></details></form>
    <p class="hint">仅查阅本场锁定的规则。名称相同的记录分开列出，查到条目不会自动获得能力。</p>
    <div id="pfResults" role="status"></div>`,'rulebook');
  if(query)lookupRule(query,'',reference);
  else el('#pfLookup input').focus();
}
async function lookupRule(query,kind,reference=false,filters={}){
  const panel=el('#pfResults'), ticket=ui.lookupTicket=(ui.lookupTicket||0)+1;
  panel.textContent='正在查阅…';
  try{
    const response=await api('',{action:'lookup_rule',id:ui.id,query,...(kind?{kind}:{}),reference,filters});
    if(ticket!==ui.lookupTicket||panel!==el('#pfResults'))return;
    const note=response.mode==='exact'&&response.results.length>1?'有多个同名条目，请按类别和编号区分。':
      response.results.length===8?'已列出前 8 条，可缩小筛选范围。':'';
    panel.innerHTML=response.results.length?`<p class="hint">${note}</p>`+pfEvidence(response.results):'<p class="muted">当前版本中没有匹配项。</p>';
  }catch(err){
    if(ticket===ui.lookupTicket&&panel===el('#pfResults'))panel.textContent=err.message;
  }
}
function pfDetails(card){
  if(!card?.attributes)return '';
  return `<div class="buildPreview">
    <p>${esc(card.heritage)} · ${esc(card.school)} · ${esc(card.thesis)}</p>
    <p>法术 DC ${card.spell_dc} · 法术攻击 ${signed(card.spell_attack)} · 武器攻击 ${signed(card.attack)}</p>
    <p>强韧 ${signed(card.fortitude)} · 反射 ${signed(card.reflex)} · 意志 ${signed(card.will)}</p>
    <p>一环 ${card.slots}/${card.max_slots} · 专注 ${card.focus}/${card.max_focus} · 联结 ${card.bond} · 反应 ${card.reaction?'可用':'已用'}</p>
    ${pfStats(card)}
    <details class="training"><summary>法术书与已准备戏法 ${icon('next',14)}</summary>
      <p>${card.spellbook.map(esc).join(' · ')}</p><p>已准备 · ${card.cantrips.map(esc).join(' · ')}</p>
    </details></div>`;
}
function pfParty(g,inDialog=false){
  const {combat,details}=g.pf;
  return `<section class="party panel pfParty"><h2>${icon('people',20)}场上角色 <span class="count">${g.count+1}</span></h2>
    ${Object.entries(combat.actors).map(([key,card])=>{
      const foe=key==='foe', n=foe?0:Number(key.slice(1)), role=g.missions.find(m=>m.seat===n);
      const mine=n>0&&n===g.owner;
      return `<details class="player ${combat.actor===key?'active':''}" data-card="${inDialog?'dialog-':''}${esc(key)}" ${mine?'open':''}>
        <summary><span class="avatar ${foe?'gm':'c'+(n-1)}">${esc([...card.name][0])}</span>
          <span class="who"><strong>${esc(card.name)}${mine?' · 我':''}</strong><small>${foe?'对方':n+' 号'} · 防御 ${card.ac}${card.frightened?' · 恐惧 '+card.frightened:''}${card.shield?' · 护盾':''}</small></span>
          <span class="skill">${card.hp} / ${card.max_hp} HP</span>${icon('next',15)}</summary>
        <p>${esc(card.class_name)} ${card.level} 级 · ${mine?'本人':g.mode==='demo'?'离线角色':esc(agentName(foe?g.npc:g.seats[n-1]))}</p>
        ${role?`<div class="private"><strong>个人任务 · ${role.achieved?'已达成':g.task==='ended'?'未达成':'进行中'}</strong><p>${esc(role.goal)}</p></div>`:''}
        ${pfDetails(details[key])}
      </details>`;
    }).join('')}
    ${g.truth?`<div class="private"><strong>裁判目标</strong><p>${esc(g.truth)}</p></div>`:''}
    ${(g.pf.personal||[]).map(h=>`<div class="private"><strong>私密资料 · ${esc(h.title)}</strong><p>${esc(h.text)}</p></div>`).join('')}
    ${g.owner?'':`<button type="button" data-do="reveal" aria-pressed="${g.revealed}">${icon('eye')}${g.revealed?'关闭主持视角':'查看主持视角'}</button>`}
  </section>`;
}
function pfMove(g){
  return `<form id="pfMove"><label>选择行动
    <select name="choice" required>${g.pf.choices.map(m=>
      `<option value="${esc(m.id)}">${esc(m.label)}${m.cost?' · '+m.cost+' 动作 · '+esc(g.pf.combat.actors[m.target]?.name):''}</option>`).join('')}</select></label>
    <button type="submit" class="primary">确认行动</button></form>`;
}
function pfEvent(e,g){
  if(!e.event)return eventMarkup(e,g.cards);
  const r=e.event, p=g.pf.combat.actors[r.actor], check=r.check;
  const style=r.degree?(r.degree.includes('成功')?'pass':'fail'):'';
  const dice=r.rolls.map(d=>`D${d.sides} · ${d.value}`).join('　');
  return `<article class="event adjudged">
    <span class="avatar ${p.id==='foe'?'gm':'c'+(Number(p.id.slice(1))-1)}">${esc([...p.name][0])}</span>
    <div><strong>${esc(p.name)} · ${esc(r.label)}</strong><small>${r.cost?r.cost+' 动作':'回合结束'}</small>
      <div class="adjudication">${check?`<span class="roll ${style}">${icon('dice')}${esc(check.name)}　${check.die} ${signed(check.modifier)} = ${check.total}　DC ${check.dc}　${esc(r.degree)}</span>`:''}
      ${r.hp_after!=null?`<span class="roll">HP ${r.hp_before} → ${r.hp_after}</span>`:''}</div>
      <p>${esc(r.text)}</p>
      <p class="pfNarration">${esc(e.text)}</p>
      <details class="proof" data-card="event-${r.sequence}"><summary>${icon('book',14)}核对裁定 · ${r.rule_ids.length} 条规则 ${icon('next',13)}</summary>
        ${dice?`<p>原始骰点　${esc(dice)}</p>`:''}
        ${r.map!=null?`<p>多重攻击调整 ${esc(signed(r.map))}</p>`:''}
        ${r.rule_ids.map(id=>ruleLink(id,g.pf.rule_names[id])).join('')}</details>
    </div></article>`;
}
function pfRoom(s){
  const g=s.game, {pin,combat,scene,evidence,details}=g.pf;
  const active=combat.actors[combat.actor], me=details['p'+g.owner];
  const foe=combat.actors.foe;
  let round=0;
  const log=g.history.map(e=>{
    let heading='';
    if(e.event&&e.event.round!==round){
      round=e.event.round;
      heading=`<h3>第 ${round} 轮</h3>`;
    }
    return heading+pfEvent(e,g);
  }).join('');
  return `<div class="room pfRoom">
    <div class="title"><div><a class="return" href="#home">${icon('back',15)}所有战役</a><h1>${esc(g.title)}</h1></div>
      <button class="secondary" data-do="saves">${icon('bookmark')}存档点 ${s.checkpoints.length}</button></div>
    <div class="session">
      <div class="journal panel">
        <div class="bar"><strong>${icon('book',19)}演武记录</strong><span>第 ${g.round} 轮</span>
          <button type="button" class="quick" data-do="lookup" aria-haspopup="dialog">${icon('library',16)}世界书</button>
          <button type="button" class="quick" data-do="team" aria-haspopup="dialog">${icon('people',16)}角色</button>
          <button type="button" class="quick" data-do="rulebook" aria-haspopup="dialog">${icon('book',16)}规则</button></div>
        <div class="feed" role="region" tabindex="0" aria-label="演武记录">${log||feed(g)}</div>
        <div class="turnStrip">
          <strong>${g.task==='ended'?esc(scene.status):esc(active?.name)}</strong>
          ${g.task==='ended'?'':`<span class="pips" aria-hidden="true">${[1,2,3].map(n=>`<i class="${n<=combat.actions?'lit':''}"></i>`).join('')}</span><span>剩余 ${combat.actions} 动作</span>`}
          ${me?`<span class="mine">一环 ${me.slots}/${me.max_slots}　专注 ${me.focus}/${me.max_focus}</span>`:''}
        </div>${controller(s)}</div>
      <aside>
        <section class="overview">${art('harbor')}<div><div><strong>${esc(scene.quest)}</strong><span>${esc(scene.status)}</span></div>
          <small>PF2e · ${g.mode==='demo'?'离线演武':'主持 '+esc(agentName(g.gm))}　${g.turn} 次行动</small>
          <progress aria-label="守卫生命" value="${foe.hp}" max="${foe.max_hp}"></progress>
          <small>${esc(foe.name)}　${foe.hp} / ${foe.max_hp} HP　防御 ${foe.ac}</small></div></section>
        ${pfParty(g)}
        ${evidence.length?`<details class="brief panel proof" data-card="proof" open>
          <summary>最近裁定 · ${evidence.length} 条规则 ${icon('next',16)}</summary>
          ${evidence.map(r=>ruleLink(r.stable_id,r.name)).join('')}</details>`:''}
        ${lorePanel(g)}
        <details class="brief panel" data-card="story"><summary>场景与版本 ${icon('next',16)}</summary>
          <p>${esc(g.premise)}</p><p>${esc(pin.ruleset_version)} · ${pin.extended_rules?'本地扩展库':'内置规则库'}<br>${esc(pin.rules_version)}</p>
          <p>数据指纹 ${esc(pin.dataset_fingerprint)}</p>
          <p>格拉里昂 ${esc(pin.worldbook_version)} · ${pin.extended_world?'本地扩展':'内置'}<br>${esc(pin.worldbook_hash)}</p></details>
        ${g.mode==='ai'?usage(s.usage):''}
      </aside>
    </div></div>`;
}

function recoveries(items=[]) {
  if(!items.length)return '';
  return `<div class="repair"><h3>从完好的存档点恢复</h3>
    <p class="muted">恢复会新建战役，保留损坏的原档。</p>
    ${items.map(item=>`<div class="repairItem"><strong>${esc(item.title)}</strong>
      ${item.checkpoints.map(m=>`<div class="mark"><div>${esc(m.label)}<small>${when(m.created)}</small></div>
        <button type="button" class="secondary" data-do="recover" data-id="${esc(item.id)}" data-point="${m.id}"
                data-rev="${m.rev}" aria-label="从${esc(m.label)}恢复${esc(item.title)}">恢复副本</button></div>`).join('')}</div>`).join('')}</div>`;
}
function focusShelf() {
  const panel=el('#shelf');
  panel?.focus({preventScroll:true});
  panel?.scrollIntoView({block:'start'});
}
function watchShelf() {
  clearTimeout(ui.timer);
  if(ui.id||document.hidden||!el('#shelf'))return;
  ui.timer=setTimeout(refreshShelf,ui.home.archives.some(a=>a.running)?2000:15000);
}
async function refreshShelf(afterWrite=false) {
  if(ui.id||(ui.busy&&!afterWrite)||!ui.home||!el('#shelf'))return;
  clearTimeout(ui.timer);
  const ticket=++ui.epoch;
  try{
    const {archives,damaged,recovery,incompatible,agents,agent_names,agent_cards}=await api();
    if(ticket!==ui.epoch||ui.id)return;
    const current=shelf();
    const directory={agents,agent_names,agent_cards};
    if(agents&&Object.keys(directory).some(key=>JSON.stringify(directory[key])!==JSON.stringify(ui.home[key]))){
      Object.assign(ui.home,directory);
      const form=el('#create'), active=document.activeElement;
      if(form){
        const focus=form.contains(active)?focusKey():'';
        const range=focus&&typeof active.selectionStart==='number'?[active.selectionStart,active.selectionEnd]:null;
        form.outerHTML=setup();
        const next=focus&&el(focus);
        if(next){
          next.focus({preventScroll:true});
          if(range)next.setSelectionRange(...range);
        }
      }
    }
    Object.assign(ui.home,{archives,damaged,recovery,incompatible});
    const html=shelf();
    if(current===html)return;
    const panel=el('#shelf'), active=document.activeElement;
    const key=focusKey(), contained=panel.contains(active);
    panel.outerHTML=html;
    const jump=el('.jump');
    if(jump)jump.textContent='存档 '+archives.length;
    if(contained)(key&&el(key)||el('#shelf')).focus({preventScroll:true});
  }catch{
    // The editable setup form stays usable while the local service reconnects.
  }finally{
    if(ticket===ui.epoch)watchShelf();
  }
}
function shelf() {
  const {archives,damaged} = ui.home;
  return `<section class="shelf" id="shelf" tabindex="-1" aria-label="战役存档"><h2>${icon('library',21)}战役存档 <span class="count">${archives.length}</span></h2>
    ${damaged?`<p class="warn">${damaged} 份存档暂时无法读取，其余战役可以继续。</p>`:''}
    ${ui.home.incompatible?`<p class="warn">${ui.home.incompatible} 份存档需要原规则或世界书版本。恢复匹配的本地库后即可继续。</p>`:''}
    ${recoveries(ui.home.recovery)}
    ${archives.length?archives.map(a=>`<a class="save" href="#${a.id}">
      ${art(a.story)}<div><strong>${esc(a.title)}</strong><small>${a.ruleset_id==='pf2e'?'PF2e · ':''}${a.mode==='demo'?'离线':'AI'} · ${a.count} 人 · ${a.turn}${a.ruleset_id==='pf2e'?'':'/'+a.rounds*a.count} 次行动 · ${when(a.updated)}</small></div>
      <span>${a.running?'推进中':a.blocked_reason?'仅查看':a.task==='ended'?'看结局':'继续'}</span>${icon('next')}</a>`).join(''):
    damaged?'':'<p class="muted">还没有战役。创建后每一步都会自动保存在本机。</p>'}
  </section>`;
}
function gallery() {
  return '<div class="gallery">'+ui.home.stories.map(s=>
    `<button type="button" data-do="story" data-id="${esc(s.id)}" aria-pressed="${ui.form.story===s.id}">
       ${art(s.id)}<span><small>${esc(s.theme)}</small><strong>${esc(s.title)}</strong></span></button>`).join('')+'</div>';
}
// The book list is operator-only. Home and campaign creation only need the selected revisions.
function shelfControls(f){
  if(!ui.home.book_shelf)return '';
  return `<section class="bookSetup" aria-labelledby="bookSetupTitle">
    <div class="bookLine"><h3 id="bookSetupTitle">我的世界书</h3>
      <button type="button" data-do="uploadBook" aria-haspopup="dialog">${icon('upload')}导入 JSON</button></div>
    <button type="button" class="secondary chooseBooks" data-do="manageBooks" aria-haspopup="dialog">
      ${icon('library')}选择与管理 <span>${f.worldbooks.length} / ${ui.home.book_shelf.max_selected}</span>${icon('next',14)}</button>
    <div id="bookSelection" aria-live="polite">${selectionText(f)}</div>
  </section>`;
}
function selectionText(f){
  if(!f.worldbooks.length)return '<p class="hint">可选用 SillyTavern 世界书。开局时锁定所选版本。</p>';
  return `<ol>${f.worldbooks.map(row=>`<li>${esc(row.title)}${bookVersion(row)}</li>`).join('')}</ol>
    ${f.system==='pf2e'?'<p class="hint">PF2e 主持叙事只使用公开条目。</p>':''}
    <p class="hint">开局时保存副本。${f.mode==='ai'?'命中的内容会发送给对应模型，请确认已获授权。':'离线体验不会调用模型。'}</p>`;
}
function bookVersion(b){
  if(b.damaged)return '';
  return `<small class="bookVersion">版本 ${esc(b.source_sha256.slice(0,8))} · 未标注条目${b.shared?'公开':'仅主持可见'}</small>`;
}
function bookCounts(meta){
  const {public:everyone=0,gm=0,character=0}=meta.counts;
  return `公开 ${everyone} · 主持 ${gm} · 角色 ${character}`;
}
function bookReport(meta){
  const reasons={empty:'空正文',disabled:'已禁用',regex:'正则',macro_or_script:'宏或脚本',
    probability:'概率触发',unsupported_filter:'不支持的条件',unsupported_scope:'不支持的范围'};
  const rejected=Object.entries(meta.skipped).map(([k,n])=>`${esc(reasons[k]||'其他')} ${n}`).join(' · ');
  return `<section class="bookReport"><strong>可用 ${meta.enabled} / ${meta.total} 条</strong>
    <span>${bookCounts(meta)} · 常驻 ${meta.constant}</span>
    ${meta.disabled?`<p>跳过 ${meta.disabled} 条 · ${rejected}</p>`:''}
    <details><summary>兼容性与来源</summary>
      <p>entries ${meta.format==='object'?'对象':'数组'} · ${meta.unknown} 个未完整支持的字段。未识别的内容仅随原文件保存，规则和脚本不会执行。</p>
      <small>原文件 SHA-256 · ${esc(meta.source_sha256)}</small></details></section>`;
}
function bookResults(result){
  const {page,count,page_size:size,rows}=result;
  const first=page*size;
  const pages=Math.ceil(count/size);
  const logic={and_any:'命中任一项',and_all:'命中全部',not_all:'不同时命中',not_any:'均不命中'};
  return `<div class="bookLine"><strong tabindex="-1" id="matchCount">${count?`${first+1}–${first+rows.length} / ${count} 条`:'没有匹配条目'}</strong>
    ${pages>1?`<div class="bookActions"><button type="button" data-wb="prev" ${page?'':'disabled'}>上一页</button>
    <button type="button" data-wb="next" ${page+1<pages?'':'disabled'}>下一页</button></div>`:''}</div>
    ${rows.map((r,i)=>{
      const who=r.audience==='public'?'公开':r.audience==='gm'?'主持':'角色 · '+r.actor;
      const hit=r.constant?'常驻':r.keywords.join('、')||'仅关联';
      const notes=[r.world&&`世界 · ${r.world}`,r.scene&&`场景 · ${r.scene}`,r.campaign?'指定战役':'',r.delay&&`延迟 ${r.delay}`,
        r.sticky&&(r.sticky==='scene'?'场景内延续':`延续 ${r.sticky}`),r.cooldown&&`冷却 ${r.cooldown}`,r.priority&&`优先级 ${r.priority}`].filter(Boolean);
      return `<article class="bookEntry">
        <div class="bookLine"><strong>${esc(r.title||hit)}</strong><small>${esc(who)}</small></div>
        ${r.title?`<small>${esc(hit)}</small>`:''}
        ${r.secondary.length?`<small>${esc(logic[r.logic]||r.logic)} · ${esc(r.secondary.join('、'))}</small>`:''}
        ${notes.length?`<small>${esc(notes.join(' · '))}</small>`:''}
        <p id="bookText${i}">${esc(r.text)}${r.more?'…':''}</p>
        ${r.more?`<button type="button" data-wb="full" data-index="${i}" aria-controls="bookText${i}" aria-expanded="false">展开全文</button>`:''}</article>`;
    }).join('')}`;
}
function bookRow(b,selected){
  if(b.damaged)return `<li class="bookRow" data-id="${esc(b.id)}">
    <div><strong>${esc(b.title)}</strong><small>记录损坏，请移除后重新导入原文件。</small></div>
    <div class="bookActions"><button type="button" class="removeBook" data-wb="remove">移除</button></div></li>`;
  return `<li class="bookRow" data-id="${esc(b.id)}">
    <label class="check"><input type="checkbox" name="includeBook" ${selected?'checked':''} ${b.active?'':'disabled'}>
      <span><strong>${esc(b.title)}</strong><small>${b.active?'':'已停用 · '}${b.enabled} 条 · ${bookCounts(b)}</small>${bookVersion(b)}</span></label>
    <div class="bookActions" role="group" aria-label="${esc(b.title)}">
      <button type="button" data-wb="preview">预览</button>
      <button type="button" data-wb="rename">改名</button>
      <button type="button" data-wb="active">${b.active?'停用':'恢复'}</button>
      <button type="button" class="removeBook" data-wb="remove">移除</button>
    </div></li>`;
}

function manageBooks(pickFile){
  const form=ui.form, modal=el('#modal'), limit=ui.home.book_shelf;
  dialog('我的世界书',`<div id="bookManager">
    <input type="file" id="bookFile" accept=".json,application/json" aria-label="选择 JSON 世界书" hidden>
    <p id="bookAlert" class="warn" role="alert" tabindex="-1" hidden></p>
    <p id="bookStatus" class="hint" role="status"></p>
    <div id="bookBody"></div></div>`,'books');
  const root=el('#bookManager'), file=el('#bookFile'), body=el('#bookBody');
  const alert=el('#bookAlert'), status=el('#bookStatus');
  let books=[], draft='', current=null, page=0, query='', filter='', busy=false, loaded=false;
  const alive=()=>root.isConnected&&modal.open&&ui.form===form&&!ui.id;
  const request=(action,params={})=>api('',{action:'book_'+action,...params});
  const ref=b=>({id:b.id,rev:b.rev});
  // Closing the dialog never confirms an import. A lost discard is bounded by the server TTL.
  const release=token=>{if(token)request('discard',{token}).catch(()=>{})};
  const cleanup=()=>{
    if(modal.open&&root.isConnected)return;
    modal.removeEventListener('close',cleanup);
    release(draft);draft='';
  };
  modal.addEventListener('close',cleanup);

  function error(message){
    alert.textContent=message;alert.hidden=false;alert.focus();
  }
  function update(){
    el('#bookSelection').innerHTML=selectionText(form);
    el('.chooseBooks span').textContent=form.worldbooks.length+' / '+limit.max_selected;
    const n=el('#bookTotal');
    if(n)n.textContent=`本局已选 ${form.worldbooks.length} / ${limit.max_selected} 本`;
  }
  async function run(message,fn){
    if(busy||!alive())return;
    busy=true;alert.hidden=true;status.textContent=message;
    body.setAttribute('aria-busy','true');
    const locked=[...body.querySelectorAll('input[type=checkbox]:enabled')];
    const fields=[...body.querySelectorAll('input:not([type=checkbox])')];
    locked.forEach(node=>{node.disabled=true});
    fields.forEach(node=>{node.readOnly=true});
    try{
      const note=await fn();
      if(alive())status.textContent=note||'';
    }catch(e){
      if(!alive())return;
      status.textContent='';
      error(e.uncertain?'未收到回执，请返回书架刷新后核对。':e.message);
    }finally{
      locked.forEach(node=>{node.disabled=false});
      fields.forEach(node=>{node.readOnly=false});
      busy=false;body.removeAttribute('aria-busy');
    }
  }
  function filterList(){
    const input=body.querySelector('#filterBooks');
    if(!input){filter='';return}
    filter=input.value;
    const term=filter.trim().normalize('NFKC').toLowerCase();
    let count=0;
    body.querySelectorAll('.bookRow').forEach((row,i)=>{
      const book=books[i];
      row.hidden=![book.title,book.source_sha256||''].some(v=>v.normalize('NFKC').toLowerCase().includes(term));
      if(!row.hidden)count++;
    });
    el('#bookFilterCount').textContent=term?`找到 ${count} / ${books.length} 本`:'';
  }
  function list(focus=''){
    current=null;
    body.innerHTML=`<div class="bookLine"><strong id="bookTotal"></strong>
      <div class="bookActions"><button type="button" data-wb="refresh">刷新</button>
      <button type="button" class="primary" data-wb="upload">${icon('upload')}导入 JSON</button></div></div>
      <p class="hint">${loaded&&books.length?'勾选要带进本局的书，勾选顺序对应战役中的编号。':'选择 SillyTavern 独立世界书，预览后再决定是否导入。'}单本及本局合计最多 ${limit.max_bytes/1048576} MiB。</p>
      ${books.length>4?`<label>筛选书架<input id="filterBooks" type="search" placeholder="输入书名或版本号" maxlength="100" value="${esc(filter)}">
        <small id="bookFilterCount" role="status"></small></label>`:''}
      ${!loaded?'':books.length?`<ul class="bookList">${books.map(b=>bookRow(b,form.worldbooks.some(s=>s.id===b.id))).join('')}</ul>`:
        '<div class="emptyBooks">'+icon('book',32)+'<h3>书架还是空的</h3><p>导入的资料保存在本机，已有战役保持不变。</p></div>'}
      <button type="button" class="secondary" data-do="close">完成</button>`;
    update();filterList();
    const preferred=focus&&body.querySelector(focus);
    (preferred&&!preferred.closest('[hidden]')?preferred:body.querySelector('[data-wb="upload"]')).focus();
  }
  async function refresh(preferred='',message=''){
    const result=await request('list');
    if(!alive())return;
    books=result.books;loaded=true;
    const before=form.worldbooks.length;
    form.worldbooks=form.worldbooks.filter(s=>books.some(b=>b.id===s.id&&b.rev===s.rev&&b.active));
    list(preferred);
    if(before!==form.worldbooks.length)message+=' 已取消选择变更或停用的书，请重新核对。';
    return message;
  }
  function preview(data,title){
    page=0;query='';
    body.innerHTML=`<div class="bookLine"><button type="button" data-wb="return">${icon('back')}返回书架</button>
        <strong>${draft?'导入预览':esc(title)}</strong></div>
      ${draft?`<form id="publishBook">
        <label>书架名称<input name="label" maxlength="64" value="${esc(title)}" required></label>
        <label class="check"><input type="checkbox" name="shareBook">未标注范围的条目向全体公开</label>
        <p class="hint">未勾选时仅主持可见。已有的公开、角色和主持限制不变。${form.system==='pf2e'?'PF2e 主持叙事只使用公开条目。':''}请仅导入有权使用的资料。</p>
        <div class="report">${bookReport(data.summary)}</div>
        <div class="bookActions"><button type="submit" class="primary" ${data.summary.enabled?'':'disabled'}>确认导入</button>
          <button type="button" data-wb="upload">换个文件</button></div></form>`:
        bookReport(data.summary)+`<p class="hint">这里可查阅 ${data.summary.visible} 条无额外限制的公开条目。要核对其余内容，请重新选择原文件预览。</p>`}
      <form id="bookSearch" role="search"><label>搜索条目<input name="query" type="search" maxlength="100" placeholder="关键词或正文"></label>
        <button class="secondary">查找</button></form>
      <section id="bookResults" aria-labelledby="matchCount">${bookResults(data)}</section>`;
    body.querySelector('input').focus({preventScroll:true});
    modal.scrollTop=0;
  }
  // Keep the operator's chosen visibility authoritative after any lost response.
  const previewRef=()=>draft?{token:draft,shared:el('[name="shareBook"]').checked}:ref(current);
  async function search(next=0,sharing=false){
    const value=el('#bookSearch input').value.trim();
    if(value!==query)next=0;
    const data=await request('preview',{...previewRef(),page:next,query:value});
    if(!alive())return;
    page=next;query=value;
    if(draft){
      el('#publishBook button[type=submit]').disabled=!data.summary.enabled;
      el('#publishBook .report').innerHTML=bookReport(data.summary);
    }
    el('#bookResults').innerHTML=bookResults(data);
    if(!sharing)el('#matchCount').focus();
  }

  file.addEventListener('cancel',()=>{
    if(!draft&&!loaded)run('正在读取书架…',()=>refresh());
  });
  file.addEventListener('change',()=>{
    const chosen=file.files?.[0];
    file.value='';
    if(!chosen||busy)return;
    if(!/\.json$/i.test(chosen.name)||!chosen.size||chosen.size>limit.max_bytes)
      return error('请选择不超过 '+limit.max_bytes/1048576+' MiB 的非空 .json 文件。');
    run('正在本机校验文件…',async()=>{
      const data=await api('/worldbook',chosen);
      if(!alive())return release(data.token);
      release(draft);
      draft=data.token;
      preview(data,Array.from(chosen.name.replace(/\.json$/i,'')).slice(0,64).join(''));
    });
  });
  body.addEventListener('input',event=>{
    if(event.target.id==='filterBooks')filterList();
  });
  body.addEventListener('change',event=>{
    const node=event.target;
    if(node.name==='shareBook'){
      return run('正在核对可见范围…',async()=>{
        try{await search(0,true)}
        catch(err){
          node.checked=!node.checked;
          if(alive()&&err.uncertain){
            el('#publishBook button[type=submit]').disabled=true;
            throw new Error('可见范围未核实，请重新选择范围或点击查找后再确认。');
          }
          throw err;
        }
        if(alive()&&node.isConnected){node.disabled=false;node.focus({preventScroll:true})}
      });
    }
    if(node.name!=='includeBook')return;
    const book=books.find(b=>b.id===node.closest('.bookRow').dataset.id);
    const selected=form.worldbooks.filter(b=>b.id!==book.id);
    if(node.checked)selected.push(book);
    if(node.checked&&form.worldbooks.some(b=>b.source_sha256===book.source_sha256&&b.id!==book.id)){
      node.checked=false;
      return error('同一份世界书只能选用一种可见范围。');
    }
    if(selected.length>limit.max_selected||selected.reduce((size,b)=>size+b.size,0)>limit.max_bytes){
      node.checked=false;
      return error('本局最多选择 '+limit.max_selected+' 本，合计不超过 '+limit.max_bytes/1048576+' MiB。');
    }
    alert.hidden=true;form.worldbooks=selected;update();
  });
  const selector=(b,option='input')=>`.bookRow[data-id="${b.id}"] ${option}`;
  async function saved(result,preferred,note){
    if(!alive())return;
    // The write has already committed. A failed re-list must not resurrect
    // an expired upload ticket or restore a deleted or disabled selection.
    if(draft||(current&&result.book&&current.title!==result.book.title))filter='';
    draft='';current=null;
    const {book,removed}=result;
    if(removed)books=books.filter(b=>b.id!==removed);
    else if(books.some(b=>b.id===book.id))books=books.map(b=>b.id===book.id?book:b);
    else books.unshift(book);
    form.worldbooks=form.worldbooks.filter(b=>b.id!==removed)
      .map(b=>b.id===book?.id?book:b).filter(b=>b.active);
    body.replaceChildren();status.textContent=note;update();
    try{return await refresh(preferred,note)}
    catch{
      if(!alive())return;
      loaded=true;list(preferred);
      error('书架列表未能完整刷新，请点「刷新」核对。');
      return note;
    }
  }
  function change(book,params){
    return run('正在更新书架…',async()=>{
      const result=await request('edit',{...ref(book),...params});
      return saved(result,result.book?selector(book,'[data-wb="preview"]'):'',
        result.removed?'已移出书架。已有战役的副本不受影响。':'书架已更新。');
    });
  }
  body.addEventListener('submit',event=>{
    event.preventDefault();event.stopPropagation();
    if(busy)return;
    const target=event.target;
    if(target.id==='bookSearch')return run('正在查找条目…',()=>search());
    if(target.id==='renameBook')return change(current,{title:target.elements.label.value.trim()});
    if(target.id==='publishBook'&&draft&&!target.querySelector('button[type=submit]').disabled)return run('正在保存到本机书架…',async()=>{
      const result=await request('import',{token:draft,title:target.elements.label.value.trim(),
        shared:target.elements.shareBook.checked});
      return saved(result,selector(result.book,result.book.active?'input':'[data-wb="preview"]'),
        result.duplicate?'书架已有相同内容和可见范围，已保留原书。':'已导入，勾选即可在本局启用。');
    });
  });
  body.addEventListener('click',event=>{
    const button=event.target.closest('button[data-wb]');
    if(!button||busy)return;
    const action=button.dataset.wb;
    const book=books.find(b=>b.id===button.closest('.bookRow')?.dataset.id);
    if(action==='upload')return file.click();
    if(action==='refresh')return run('正在读取书架…',()=>refresh());
    if(action==='return'){
      release(draft);draft='';
      const focus=current?selector(current,'[data-wb="preview"]'):'';
      list(focus);
      return run('正在读取书架…',()=>refresh(focus));
    }
    if(action==='preview')return run('正在读取公开条目…',async()=>{
      const data=await request('preview',ref(book));
      if(!alive())return;
      current=book;
      preview(data,book.title);
    });
    if(action==='prev'||action==='next')return run('正在翻页…',()=>search(page+(action==='prev'?-1:1)));
    if(action==='full'){
      const text=button.previousElementSibling;
      if(button.getAttribute('aria-expanded')==='true'){
        text.textContent=button.preview;delete button.preview;text.removeAttribute('tabindex');
        button.setAttribute('aria-expanded','false');button.textContent='展开全文';
        button.focus();
        return;
      }
      return run('正在读取正文…',async()=>{
        const result=await request('preview',{...previewRef(),page,query,detail:Number(button.dataset.index)});
        if(!alive()||!result.rows.length)return;
        button.preview=text.textContent;text.textContent=result.rows[0].text;text.tabIndex=0;text.focus();
        button.setAttribute('aria-expanded','true');button.textContent='收起全文';
      });
    }
    if(action==='active')return change(book,{active:!book.active});
    if(action==='rename'||action==='remove'){
      current=book;
      const remove=action==='remove';
      body.innerHTML=remove?`<p>从书架移除《${esc(book.title)}》？${bookVersion(book)}</p>
        <p>已有战役保留开局时的副本。再次使用需重新导入。</p>
        <div class="bookActions"><button type="button" class="secondary" data-wb="cancel">取消</button>
        <button type="button" class="removeBook" data-wb="confirm">确认移除</button></div>`:
        `<form id="renameBook"><label>书架名称<input name="label" maxlength="64" value="${esc(book.title)}" required></label>
        <div class="bookActions"><button type="submit" class="primary">保存名称</button>
        <button type="button" data-wb="cancel">取消</button></div></form>`;
      alert.hidden=true;status.textContent='';modal.scrollTop=0;
      body.querySelector('input,button').focus();
      return;
    }
    if(action==='cancel'){alert.hidden=true;return list(selector(current,current.damaged?'[data-wb="remove"]':'[data-wb="preview"]'))}
    if(action==='confirm')return change(current,{remove:true});
  });
  list();
  if(pickFile)file.click();
  else run('正在读取书架…',()=>refresh());
}

function bookChoices(f) {
  const books=ui.home.worldbooks||[];
  if(!books.length)return '';
  const own=books.find(b=>b.id===f.story);
  // A story's premise counts in the catalog but is never a supplementary trigger.
  const triggers=b=>b.rounds?b.count-1:b.count;
  const extras=[0,1].map(i=>{
    const options=books.filter(b=>b.id!==f.story&&b.id!==f.books[1-i]);
    return `<label>补充世界书 ${i+1}
      <select name="book.${i}" form="create"><option value="">不添加</option>
      ${options.map(b=>`<option value="${esc(b.id)}" ${b.id===f.books[i]?'selected':''}>${esc(b.title)} · ${triggers(b)} 条</option>`).join('')}</select></label>`;
  }).join('');
  return `<section class="library panel"><h2>${icon('library',20)}世界书</h2>
    <p class="hint">${own?`本剧自带 ${triggers(own)} 条设定，还可选两本。`:'可选两本公开设定。'}${ui.home.classic?.worldbook_version?'按情景动态匹配，每次最多 10 条。开局后锁定所选版本。':'按最近情景匹配，最多显示 3 条。'}</p>
    <div class="row">${extras}</div>
    ${ui.home.classic?.local_lore?`<label class="check"><input type="checkbox" name="local_lore" form="create" ${f.local_lore?'checked':''}>
      使用本机世界书</label><p class="hint">只向各席和主持提供其可见条目。${f.mode==='ai'?'这些条目会随请求发给对应模型。':'离线体验不会调用模型。'}</p>`:''}
    ${f.mode==='ai'?`<label class="check"><input type="checkbox" name="reference" form="create" ${f.reference?'checked':''}>
      允许 AI 主持查阅古籍</label><p class="hint">每次最多向主持模型发送一条相关摘记，不发给玩家模型。</p>`:''}
  </section>`;
}
function storyPicker() {
  const f=ui.form, stories=ui.home.stories;
  const index=stories.findIndex(s=>s.id===f.story), item=stories[index];
  return `<div class="stories" role="group" aria-label="选择剧本">
     <button type="button" data-do="library" aria-haspopup="dialog">${icon('book')}剧本库 · ${stories.length}</button>
     ${f.mode==='ai'?`<button type="button" data-do="story" data-id="custom" aria-pressed="${!item}">自定义</button>`:''}
     <div class="paging">
       <button type="button" data-do="prev" aria-label="上一个剧本">${icon('back')}</button>
       <span>${item?index+1:'–'} / ${stories.length}</span>
       <button type="button" data-do="next" aria-label="下一个剧本">${icon('next')}</button>
     </div>
    </div>
    ${item?`<div class="cover" aria-live="polite">${art(item.id)}<div><span>${esc(item.theme)}</span>
       <h2>${esc(item.title)}</h2><p>${esc(item.premise)}</p></div></div>`:
       `<label class="custom">自定义剧本 · 全体可见<textarea form="create" name="premise" maxlength="900" rows="7" required placeholder="写下舞台、冲突与团队目标。请勿填入真相或秘密任务。">${esc(f.premise)}</textarea></label>`}
    ${bookChoices(f)}`;
}
function loreBody(g) {
  if(g.pf)return pfLore(g);
  if(g.lore)return classicLore(g);
  return `<p class="sources">${g.books.map(esc).join(' · ')}</p>
    ${(g.worldbook||[]).map(e=>`<div class="entry"><strong>${esc(e.keyword)}</strong><small>${esc(e.book)}</small><p>${esc(e.text)}</p></div>`).join('')||
       '<p>最近的情景暂无匹配条目。</p>'}`;
}
function lorePanel(g) {
  if(!g.books?.length)return '';
  return `<details class="brief panel lore" data-card="lore" open>
    <summary><span>世界书 <small>· ${g.worldbook?.length||0} 条</small></span>${icon('next',16)}</summary>
    ${loreBody(g)}</details>`;
}
function heroForm(f) {
  return `<label class="check"><input type="checkbox" name="manual" ${f.manual?'checked':''}>自己填写角色卡</label>
    ${f.manual?`<div class="hero">${Object.entries({name:['姓名',12],job:['职业',18],trait:['性格和弱点',60],bond:['公开羁绊',60]}).map(
        ([key,[label,len]])=>`<label>${label}<input name="hero.${key}" maxlength="${len}" value="${esc(f.hero[key])}" required></label>`).join('')}
      <label>专长<select name="hero.skill">${choices(ui.home.skills,f.hero.skill)}</select></label></div>`:''}`;
}
function setup() {
  const f=ui.form, ai=f.mode==='ai', {agents,game}=ui.home;
  const pf=f.system==='pf2e';
  const cost=estimate(f), error=assignmentError(f);
  const assign=pf||!ai?'':f.seats.slice(0,f.size).map((_,i)=>memberPicker(f,i,f.human&&i===0)).join('');
  return `<form id="create" class="panel">
    <h2>${icon('compass',22)}新建战役</h2>
    <div class="segment" role="group" aria-label="主持模式"><button type="button" data-do="ai" aria-pressed="${ai}" ${!agents.length?'disabled':''}>AI 跑团</button>
      <button type="button" data-do="demo" aria-pressed="${!ai}">离线体验</button></div>
    <label>战役名称<input name="title" maxlength="40" required value="${esc(f.title)}" placeholder="给战役起个名字"></label>
    <div class="row">
     <label>玩家人数<select name="size">${choices(game.sizes,f.size)}</select></label>
     ${pf?'':
       `<label>轮数<select name="rounds">${choices(Array.from({length:10},(_,i)=>i+1),f.rounds)}</select></label>`}
    </div>
    <div class="segment" role="group" aria-label="我的参与方式">
     <button type="button" data-do="watch" aria-pressed="${!f.human}">${icon('eye')}${ai?'全 AI 旁观':'旁观'}</button>
     <button type="button" data-do="join" aria-pressed="${f.human}">${icon('people')}我参与</button>
    </div>
    ${ai?`<div class="seats">${memberPicker(f,'gm')}${pf?memberPicker(f,'npc'):assign}</div>`:''}
    ${pf?pfSeats(f):`
    ${f.human?heroForm(f):''}
    <p class="hint">${ai?`开场预计调用 ${cost.prep} 次模型，全程约 ${cost.total} 次。AI 玩家沿用成员角色卡，职业和专长仅在本场生效。`:
        '离线体验由内置角色和规则演示，不调用模型。自由行动按关键词裁定。'}</p>`}
    ${shelfControls(f)}
    ${!ai&&!agents.length?`<p class="hint" role="status">当前可用 0 位成员。切换到 AI 需要 ${slots(f).length} 位，含主持${pf?'和守卫':''}。可以继续离线体验。</p>`:''}
    ${ai?`<p class="hint">费用按各模型实际用量计，重试另计。成员只会参考已授权的记忆和共同经历。</p>
    <p class="${error?'warn':'hint'}" role="status">${error||`可用 ${agents.length} 位，本场需要 ${slots(f).length} 位。选择已入座的成员可互换位置。`}</p>`:''}
    <button class="primary start" type="submit" ${error?'disabled':''}>${icon('dice',20)}创建并开场</button>
  </form>`;
}
function home() {
  const pf=ui.form.system==='pf2e';
  return `<div class="home">
    <div class="title"><div><h1>${pf?'格拉里昂跑团':'轻量跑团'}</h1><p>${pf?'选择构筑，踏上阿布萨洛姆的演武浮台。':'选一个故事，和同伴一起决定它的走向。'}</p></div>
    ${ui.home.pf?.builds?.length?`<div class="segment systems" role="group" aria-label="规则系统">
      <button type="button" data-do="classic" aria-pressed="${!pf}">经典跑团</button>
      <button type="button" data-do="pf2e" aria-pressed="${pf}">PF2e 重制版</button></div>`:''}
    <a class="jump" href="#shelf">存档 ${ui.home.archives.length}</a></div>
    <section class="picker" aria-label="剧本">${ui.home.pf?.unavailable?'<p class="warn">PF2e 资料校验失败，请恢复匹配版本。</p>':''}${pf?pfPicker(ui.form):storyPicker()}</section>
    ${setup()}${shelf()}</div>`;
}
function personalLore(g){
  if(!g.owner||!g.lore||!g.personal_lore?.length)return '';
  return `<div class="private personalLore"><strong>本席资料 · 仅自己可见</strong>
    ${g.personal_lore.map(row=>`<p><small>${esc(row.keyword)} · ${esc(row.book)}</small>${esc(row.text)}</p>`).join('')}</div>`;
}
function players(g) {
  const items = g.seats.map((who,i)=>{
    const card=g.cards[i], n=i+1, mine=g.owner===n;
    const secret=g.missions.find(a=>a.seat===n);
    const person=mine?'我':g.mode==='demo'?'离线角色':agentName(who);
    return `<details class="player ${g.actor===n?'active':''}" data-card="${n}" ${mine||secret?'open':''}>
      <summary><span class="avatar c${i}">${card?esc([...card.name][0]):n}</span>
      <span class="who"><strong>${card?esc(card.name):esc(person)}</strong><small>${n} 号${card&&card.name!==person?' · '+esc(person):''}${card?' · '+esc(card.job):''}</small></span>
      ${card?`<span class="skill">${esc(card.skill)} +4</span>`:''}${icon('next',15)}</summary>
      ${card?`<p>${esc(card.trait)}</p><p>${esc(card.bond)}</p>`:'<p>开场前会确定本场职业和专长。</p>'}
      ${secret?`<div class="private"><strong>秘密任务 · ${secret.achieved?'已达成':g.task==='ended'?'未达成':'进行中'}</strong><p>${esc(secret.goal)}</p></div>`:''}
      ${mine?personalLore(g):''}
    </details>`;
  });
  return `<section class="party panel"><h2>${icon('people',20)}冒险小队 <span class="count">${items.length}</span></h2>
    <div>${items.join('')}</div>
    ${g.truth?`<div class="private"><strong>幕后真相</strong><p>${esc(g.truth)}</p></div>`:''}
    ${!g.owner&&g.task!=='ended'?`<button data-do="reveal" aria-pressed="${g.revealed}">${icon('eye')}${g.revealed?'关闭主持视角':'查看主持视角'}</button>`:''}
  </section>`;
}
function eventMarkup(e, cards) {
  const acting=e.kind==='act', rolled=e.kind==='outcome', r=e.roll;
  const label=acting?cards[e.seat-1].name:({opening:'主持人 · 开场', ending:'主持人 · 终章',outcome:'主持人'})[e.kind];
  return `<article class="event ${e.kind}"><span class="avatar ${acting?'c'+(e.seat-1):'gm'}">${acting?esc([...label][0]):icon('compass',19)}</span>
    <div><strong>${esc(label)}</strong>${acting?`<small>${e.seat} 号 · ${esc(cards[e.seat-1].job)}</small>`:''}
      ${rolled?`<div class="adjudication"><span class="roll ${r?r.passed?'pass':'fail':''}">${icon('dice')}${r?esc(rollText(r)):'免检'}</span><small>${esc(e.reason)}</small></div>`:''}
      <p>${esc(e.text)}</p></div></article>`;
}
function feed(g) {
  if(!g.history.length) return `<section class="waiting">${icon('dice',35)}<h2>${g.cards.length===g.count?'小队已集结':'组建冒险小队'}</h2>
      <p>已完成 ${g.cards.length} / ${g.count} 个席位的准备</p>
      <div class="minis">${g.seats.map((_,i)=>`<span class="avatar ${g.cards[i]?'c'+i:''}">${g.cards[i]?esc([...g.cards[i].name][0]):i+1}</span>`).join('')}</div>
      <p>${esc(g.premise)}</p></section>`;
  let round=0;
  return g.history.map(e=>{
    let divider='';
    if(e.kind==='act'&&e.round!==round){
      round=e.round;
      divider=`<h3>第 ${round} 轮</h3>`;
    }
    return divider+eventMarkup(e,g.cards);
  }).join('');
}
function controller(s) {
  const g=s.game, ended=g.task==='ended', run=!!s.job;
  if(s.blocked_reason&&!run)return `<div class="controller"><p class="warn" role="status">${esc(s.blocked_reason)} 当前仅可查看。</p>
    <a class="secondary" href="#home">返回战役首页</a></div>`;
  let actions='';
  if(s.external){
    actions='<span class="hint">另一入口正在推进，请在原页面暂停。</span>';
  } else if(run){
    actions=`<button class="secondary" data-do="pause" ${s.stopping?'disabled':''}>${icon('pause')}${s.stopping?'正在暂停':'暂停'}</button>`;
  } else if(g.task==='human'){
    actions=g.pf?pfMove(g):`<form id="move"><textarea name="text" maxlength="500" rows="2" required aria-label="你的自由行动" placeholder="说出你的行动或对白，主持人会判断是否需要掷骰。"></textarea><button class="primary" type="submit">提交行动</button></form>`;
  } else if(!ended){
    const prep=['character','opening'].includes(g.task);
    const humanNext=g.owner&&(g.round<g.rounds||g.owner>g.actor);
    actions=`<div class="buttons">${g.task==='ending'?'':`<button data-do="step" class="secondary">${s.error?'重试这一步':'单步推进'}</button>`}
        <button class="primary" data-do="${prep?'prepare':'run'}">${icon('play',16)}${prep?'继续开场':g.task==='ending'?'生成结局':humanNext?'推进到我':'自动推进'}</button></div>`;
  } else {
    actions=`<a class="secondary" href="#home">返回战役首页</a>`;
  }
  return `<div class="controller">${s.error?`<p class="warn" role="alert">${esc(s.error)}</p>`:''}
     <div class="actionRow ${!run&&g.task==='human'?'moving':''}"><div class="status">
       <strong>${run?'<i class="pulse"></i>':''}${esc(stageText(g))}</strong>
       <small>${ended?(g.pf?'结局与裁定记录已保存':'结局已保存，秘密任务已揭晓'):run?'离开页面后仍会推进，点击暂停可停止':'进度已自动保存'}</small>
     </div>${actions}</div></div>`;
}
function usage(u) {
  if(!u)return '';
  const tokens=u.measured?`${u.measured} 次有回执，共 ${u.tokens.toLocaleString()} Token。`:'模型尚未返回 Token 总数。';
  return `<details class="brief panel" data-card="usage"><summary>模型调用 ${u.calls} 次 ${icon('next',16)}</summary>
    <p>${tokens} 提交的游戏数据共 ${u.chars.toLocaleString()} 字符。统计仅限当前分支，包括失败或取消的请求，不代表实际费用。</p></details>`;
}
function room(s) {
  const g=s.game;
  if(g.pf)return pfRoom(s);
  return `<div class="room">
    <div class="title"><div><a class="return" href="#home">${icon('back',15)}所有战役</a><h1>${esc(g.title)}</h1></div>
    <button class="secondary" data-do="saves">${icon('bookmark')}存档点 ${s.checkpoints.length}</button></div>
    <div class="session">
      <div class="journal panel"><div class="bar"><strong>${icon('book',19)}冒险记录</strong>
         ${g.books?.length?`<button type="button" class="quick${g.lore?' classicLookup':''}" data-do="lookup" aria-haspopup="dialog">${icon('library',16)}世界书</button>`:''}
         <button type="button" class="quick" data-do="team">${icon('people',16)}${g.owner?'我的任务':'小队'}</button>
         <span>${g.mode==='demo'?'离线体验':'主持 · '+esc(agentName(g.gm))}　${g.round} / ${g.rounds} 轮</span></div>
       <div class="feed" role="region" tabindex="0" aria-label="冒险记录">${feed(g)}</div>${controller(s)}
      </div>
      <aside><section class="overview">${art(g.story)}<div>
        <div><span>团队进度</span><strong>${g.progress} / ${g.target}</strong></div>
        <progress value="${Math.min(g.progress,g.target)}" max="${g.target}" aria-label="团队目标"></progress>
        <small>失败 ${g.peril} 次　剩余 ${g.count*g.rounds-g.turn} 次行动</small>
      </div></section>${players(g)}${lorePanel(g)}
      <details class="brief panel" data-card="story"><summary>剧本简介 ${icon('next',16)}</summary><p>${esc(g.premise)}</p></details>
      ${g.mode==='ai'?usage(s.usage):''}</aside>
    </div></div>`;
}
function dialog(title,body,kind='') {
  const d=el('#modal'), refresh=d.open&&d.dataset.kind===kind;
  const pos=d.scrollTop, active=document.activeElement;
  const previous=refresh&&d.contains(active)?active:null;
  if(!d.open)ui.dialogButton=focusKey();
  d.dataset.kind=kind;
  d.innerHTML=`<div class="dialogTop"><h2 id="dialogTitle">${esc(title)}</h2>
    <button data-do="close" aria-label="关闭">${icon('close',19)}</button></div>${body}`;
  if(!d.open)d.showModal();
  else if(refresh){
    const next=previous?.name==='label'?el('#mark input'):previous?.dataset.do==='fork'?
      el(`#modal [data-do="fork"][data-id="${previous.dataset.id}"]`):previous?.type==='submit'?el('#mark button'):null;
    (next&&!next.disabled?next:el('#modal [data-do="close"]'))?.focus({preventScroll:true});
    if(next?.name==='label')next.setSelectionRange(previous.selectionStart,previous.selectionEnd);
    d.scrollTop=pos;
  }
}
function rules() {
  if(ui.state?.game.pf||(!ui.state&&ui.form?.system==='pf2e')){
    return dialog('港湾试炼玩法',`<div class="rules"><h3>护船人选拔</h3>
      <p>参加者都是一级人类学者法师。小队先手，每人每回合有 3 个动作。30 轮内击退守卫即可获胜，生命归零时退出。固定站位、目标和出场顺序是本场约定。</p>
      <h3>程序裁定，主持叙述</h3>
      <p>选择当前可用的行动。二十面骰加调整值与难度比较，相差 10 或以上可产生大成功或大失败，天然 20 或 1 再上调或下调一级。后续攻击可能受多重攻击减值影响。</p>
      <p>力能弹幕可用 1 至 3 个动作，每次施法消耗一个准备槽。用完动作或选择结束回合后轮到下一位。查看「核对裁定」可追溯骰点与规则。</p>
      <h3>角色、资料与存档</h3>
      <p>选择「我参与」控制 1 号角色。旁观时可主动查看主持视角。AI 模式每次只给对应身份发送可见资料，离线演武全程由本机运行。</p>
      <p>世界书按当前情景触发。查阅规则不会改变局势，旧版资料仅用于对照。这里只开放已实现的构筑和行动。</p>
      <p>每一步都保存在本机。主持叙述中断可重试，已经保存的骰点会复用。暂停后可标记存档点，另开分支。</p></div>`);
  }
  dialog('玩法说明',`<div class="rules"><h3>角色和秘密任务</h3>
    <p>AI 玩家沿用各自的成员角色卡，主持人会分配秘密任务。你可以旁观，或坐在 1 号位自由行动。旁观时主动开启主持视角可查看幕后真相和各席任务，参与时只能看到自己的任务。</p>
    <h3>按情景读取世界书</h3>
    <p>可选两本补充设定。开场前按角色卡和简介匹配，开场后按公开剧情匹配。常驻设定持续可用，部分条目会随行动延续或冷却。点「世界书」查阅公开资料，查询不会写进剧情。</p>
    <p>秘密任务不参与检索。本席资料只发给本席，古籍参考默认关闭，只供 AI 主持使用。旧存档沿用原有匹配方式，可从带书的存档点另开动态世界书分支。</p>
    <h3>一次行动，两种后果</h3>
    <p>每轮依次行动。主持人先决定有没有风险，选定技能、难度和成败后果。由本机掷一颗二十面骰，专长加 4，其他技能加 1。</p>
    <p>目标值为简单 9、标准 12、困难 15。总点数达到目标即成功，天然 20 必胜，天然 1 必败。免检行动可以完成个人任务，不增加团队进度。</p>
    <h3>结局和存档</h3>
    <p>成功检定达到全部行动次数的一半（向上取整），团队目标就能达成。所有轮次结束后，主持人会给出结局并揭晓任务。</p>
    <p>单步推进一次席位准备、开场、完整行动或结局。自动推进到下一次真人行动或结局，离开页面后仍会继续。已发起的模型请求可能产生费用。</p>
    <p>每一步在本机自动保存。暂停后可标记存档点，再从那里另开分支。存档包含剧本真相和私人任务，请妥善保管。</p></div>`);
}
function team() {
  const g=ui.state.game, mission=g.missions.find(m=>m.seat===g.owner);
  if(g.pf)return dialog('角色与资源',pfParty(g,true),'team');
  const cards=g.owner?g.cards.filter(c=>c.seat===g.owner):g.cards;
  dialog(g.owner?'我的任务':'冒险小队',`<p class="hint">团队进度 ${g.progress} / ${g.target}，剩余 ${g.count*g.rounds-g.turn} 次行动</p>
    ${cards.map(card=>`<div class="mark"><div><strong>${card.seat} 号 · ${esc(card.name)} · ${esc(card.job)}</strong>
      <small>${esc(card.trait)} ${esc(card.bond)}</small></div><span class="skill">${esc(card.skill)} +4</span></div>`).join('')||'<p>开场前会确定本场职业和专长。</p>'}
    ${g.owner?`<div class="private">${mission?`<strong>秘密任务 · ${mission.achieved?'已达成':g.task==='ended'?'未达成':'进行中'}</strong><p>${esc(mission.goal)}</p>`:'主持人会在开场时分配秘密任务。'}</div>`:''}${personalLore(g)}`,'team');
}
async function previewPoint(button){
  const key=ui.id, point=Number(button.dataset.id);
  const title=ui.state.checkpoints.find(m=>m.id===point)?.label;
  button.disabled=true;
  try{
    const result=await api(`?id=${key}&checkpoint=${point}`);
    if(key!==ui.id||!button.isConnected||!el('#modal[open][data-kind="saves"]'))return;
    const g=result.game;
    const log=g.pf?g.history.map(event=>pfEvent(event,g)).join(''):feed(g);
    dialog(title||'战役存档点',`<div class="mark"><small>只读记录 · 第 ${g.round} 轮</small>
      <button class="secondary" data-do="saves">返回存档点</button></div>
      <div class="checkpointFeed">${log||'<p class="hint">尚未开场。</p>'}</div>`,'checkpoint');
  }catch(err){
    if(button.isConnected&&key===ui.id)toast(err.message);
  }finally{
    if(button.isConnected)button.disabled=false;
  }
}
function saves() {
  const s=ui.state, c=s.game;
  const list=s.checkpoints.map(m=>`<div class="mark"><div><strong>${esc(m.label)}</strong><small>${when(m.created)}</small></div>
     <button class="secondary" data-do="peek" data-id="${m.id}">查看</button>
     ${s.blocked_reason?'':`<button class="secondary" data-do="fork" data-id="${m.id}" ${s.job||s.external?'disabled':''}>另开分支</button>`}</div>`).join('');
  dialog('战役存档点',`<p class="hint">上次自动保存于 ${when(s.updated)}。从存档点另开分支时，原战役的进度会保留。</p>
    <p class="warn" id="saveError" ${ui.markError?'':'hidden'} role="alert">${esc(ui.markError)}</p>
    ${s.blocked_reason?'<p>存档点只读，原战役和记录均已保留。</p>':s.job||s.external?'<p>请先暂停，再标记存档点或另开分支。</p>':c.task==='ended'?'':`<form id="mark">
    <label>存档点名称<input name="label" maxlength="36" required value="${esc(ui.markDraft??`第 ${c.round} 轮 · ${c.turn} 次行动后`)}"></label>
    <button class="primary">保存</button></form>`}
    ${!s.blocked_reason&&c.can_upgrade_lore&&list?`<label class="check upgradeLore"><input id="upgradeLore" type="checkbox" ${el('#modal[open] #upgradeLore')?.checked?'checked':''}>
      仅在新分支启用动态世界书</label><p class="hint">不勾选时沿用原版。新分支从存档点开始记录条目的延续和冷却。</p>`:''}
    ${list||'<p class="muted">还没有手动标记的存档点。</p>'}`,'saves');
}
function toast(message) {
  const notice=el('#notice');
  notice.textContent=message;
  notice.hidden=false;
  clearTimeout(ui.toast);
  ui.toast=setTimeout(()=>{notice.hidden=true},4200);
}
function theme(dark) {
  document.body.classList.toggle('dark',dark);
  el('#theme').innerHTML=icon(dark?'sun':'moon',19);
  el('#theme').setAttribute('aria-label', dark?'切换浅色模式':'切换深色模式');
  try{localStorage.setItem('theme',dark?'dark':'light')}catch{}
}
async function api(path='',body=null) {
  const controller=new AbortController();
  const upload=path==='/worldbook';
  const slow=upload||body?.worldbooks||body?.action?.startsWith('book_');
  const timer=setTimeout(()=>controller.abort(),slow?60000:12000);
  let response,data;
  try{
    response=await fetch('/api/campaign'+path,{
      signal:controller.signal,cache:'no-store',
      ...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:upload?body:JSON.stringify(body)}:{})
    });
    data=await response.json();
  }catch{
    const error=new Error(body?'未收到操作回执，请先核对保存进度，避免重复提交。':
      controller.signal.aborted?'读取战役超时，请检查本机服务。':'暂时无法连接本机服务。');
    error.uncertain=!!body;
    throw error;
  }finally{
    clearTimeout(timer);
  }
  if(!response.ok)throw new Error(data.error||'未能读取战役');
  return data;
}
function focusKey() {
  const active=document.activeElement;
  if(!active || !el('#app').contains(active))return '';
  if(active.matches('.save'))return `.save[href="${active.hash}"]`;
  if(active.matches('#move button'))return '#move button';
  if(active.matches('#pfMove button'))return '#pfMove button';
  if(active.matches('a.return'))return 'a.return';
  if(active.dataset.do==='recover')return `[data-do="recover"][data-id="${active.dataset.id}"][data-point="${active.dataset.point}"]`;
  if(active.dataset.do)return `[data-do="${active.dataset.do}"]${active.dataset.id?'[data-id="'+active.dataset.id+'"]':''}`;
  if(active.name)return `[name="${active.name}"]`;
  if(active.matches('summary'))return `[data-card="${active.parentNode.dataset.card}"] summary`;
  return active.matches('.feed')?'.feed':'';
}
function drawHome(focus='') {
  el('#app').innerHTML=home();
  if(focus)el(focus)?.focus({preventScroll:true});
}
function draftKey(s){return 'trpg-draft-'+s.id+'-'+s.rev}
function draw(s,first) {
  const focus=focusKey(), log=el('.feed'), previous=log?.scrollTop||0;
  const follow=!log||log.scrollHeight-log.clientHeight-previous<78;
  const asideTop=el('aside')?.scrollTop||0;
  const before=ui.state;
  const details=new Map([...document.querySelectorAll('#app [data-card]')].map(d=>[d.dataset.card,d.open]));
  const revealChanged=ui.state?.game.revealed!==s.game.revealed;
  const original=before?.rev===s.rev?el('#move textarea'):null;
  const draft=original?.value;
  ui.state=s;
  el('#app').innerHTML=room(s);
  const panel=el('.feed');
  panel.scrollTop=first||follow?panel.scrollHeight:previous;
  ui.follow=first||follow;
  panel.addEventListener('scroll',()=>{ui.follow=panel.scrollHeight-panel.clientHeight-panel.scrollTop<78});
  document.querySelectorAll('#app [data-card]').forEach(d=>{
    if(!revealChanged&&details.has(d.dataset.card))d.open=details.get(d.dataset.card);
  });
  if(!revealChanged)el('aside').scrollTop=asideTop;
  if(el('#modal[open][data-kind="saves"]'))saves();
  if(el('#modal[open][data-kind="team"]')&&(s.game.pf||revealChanged||before?.rev!==s.rev))team();
  const lookup=el('#modal[open][data-kind="lore"] .currentLore');
  if(lookup&&(revealChanged||before?.rev!==s.rev)){
    const budget=lookup.querySelector('[data-card="classicBudget"]');
    const focused=budget?.contains(document.activeElement);
    lookup.innerHTML=loreBody(s.game);
    const next=lookup.querySelector('[data-card="classicBudget"]');
    if(next&&budget)next.open=budget.open;
    if(focused)next?.querySelector('summary')?.focus({preventScroll:true});
    if(s.game.lore&&before?.game.turn!==s.game.turn){
      ui.loreTicket=(ui.loreTicket||0)+1;
      const results=el('#loreResults');
      if(results?.textContent)results.textContent='场景已推进，请重新查阅。';
    }
  }
  const input=el('#move textarea');
  if(input){
    try{input.value=draft??sessionStorage.getItem(draftKey(s))??''}catch{input.value=draft||''}
    if(original)input.setSelectionRange(original.selectionStart,original.selectionEnd);
  }
  if(focus){
    const next=[el(focus),el('[data-do="pause"]'),input,el('#pfMove select'),el('[data-do="step"]'),el('.controller a'),panel]
      .find(item=>item&&!item.disabled);
    next?.focus({preventScroll:true});
    if(next&&next!==panel&&next.matches(':focus-visible'))next.scrollIntoView({block:'nearest'});
  }
  if(first)document.title=s.game.title+' · 轻量跑团';
  el('#feedback').textContent=stageText(s.game);
}
function later() {
  clearTimeout(ui.timer);
  if(document.hidden||ui.state?.game.task==='ended')return;
  if(ui.id)ui.timer=setTimeout(()=>read(),ui.state?.job||ui.state?.external?550:4800);
}
function failure(err) {
  el('#app').innerHTML=`<section class="error panel"><h1>无法读取战役</h1><p>${esc(err.message)}</p>
    <button data-do="retry" class="primary">重试</button> <a href="#home">返回首页</a></section>`;
}
function redact(game) {
  game.missions=[];game.truth='';game.revealed=false;
  if(game.personal_lore)game.personal_lore=[];
  if(game.pf){game.pf.details={};game.pf.personal=[]}
}
async function read() {
  const epoch=++ui.epoch, reveal=ui.reveal, revealing=reveal&&!ui.state?.game.revealed;
  clearTimeout(ui.timer);
  try{
    const s=await api(`?id=${ui.id}&reveal=${ui.reveal?1:0}`);
    if(epoch!==ui.epoch)return;
    // The spectator can hide secrets even while a write is being confirmed.
    if(reveal&&!ui.reveal&&(s.game.pf||s.game.task!=='ended'))redact(s.game);
    const stamp=JSON.stringify([s.id,s.rev,s.job,s.external,s.stopping,s.error,s.blocked_reason,s.agent_names,s.game.revealed,s.usage]);
    if(stamp!==ui.stamp){
      draw(s,!ui.state);
      ui.stamp=stamp;
    }else if(JSON.stringify(ui.state.checkpoints)!==JSON.stringify(s.checkpoints)){
      ui.state=s;
      const count=el('[data-do="saves"]');
      if(count)count.innerHTML=icon('bookmark')+'存档点 '+s.checkpoints.length;
      if(el('#modal[open][data-kind="saves"]'))saves();
    }
  }catch(err){
    if(epoch!==ui.epoch)return;
    if(revealing)ui.reveal=false;
    if(!ui.state)failure(err);
    else toast(revealing?'未能打开主持视角，仍保持隐藏。请手动重试。':'暂时无法同步战役，稍后会自动重试');
  }finally{
    if(epoch===ui.epoch&&ui.state)later();
  }
}
async function route() {
  const key=location.hash.slice(1);
  if(key==='shelf'&&el('#shelf')){focusShelf();refreshShelf();return}
  ui.busy=0;
  ui.markDraft=undefined;ui.markError='';ui.dialogButton='';
  el('#app').removeAttribute('aria-busy');
  const epoch=++ui.epoch;
  clearTimeout(ui.timer);
  el('#modal').close();
  ui.id=/^[0-9a-f]{32}$/.test(key)?key:'';
  ui.state=null;ui.stamp='';ui.reveal=false;
  el('#app').innerHTML='<p class="loading" role="status">正在读取本机战役…</p>';
  el('#app').focus({preventScroll:true});
  window.scrollTo(0,0);
  try{
    if(!ui.id||!ui.home){
      const info=await api();
      if(epoch!==ui.epoch)return;
      if(!ui.form||
         JSON.stringify(ui.home.pf)!==JSON.stringify(info.pf))ui.form=defaultForm(info);
      ui.home=info;
      el('#back').href=info.standalone?'http://127.0.0.1:8765/#games':'/#games';
    }
    if(ui.id)await read();
    else {
      document.title='轻量跑团 · AgentBoard';
      drawHome();
      watchShelf();
      if(key==='shelf')focusShelf();
      if(key==='rules')rules();
    }
  }catch(err){if(epoch===ui.epoch)failure(err)}
}
async function send(action,extra={}) {
  if(ui.busy)return;
  clearTimeout(ui.timer);
  const epoch=++ui.epoch, s=ui.state;
  let uncertain=false;
  ui.busy=epoch;
  const root=el('#app');
  root.setAttribute('aria-busy','true');
  try{
    const command=action==='create'?configuration(ui.form):action==='recover'?{action,...extra}:
        {action,id:s.id,rev:s.rev,job:s.job,...extra};
    const result=await api('',command);
    if(epoch!==ui.epoch)return;
    if(action==='create'){
      ui.form.worldbooks=[];
      try{await api('',{action:'prepare',id:result.id,rev:1})}
      catch(err){toast('战役已保存。'+err.message)}
      if(epoch===ui.epoch)location.hash=result.id;
      return;
    }
    if(action==='fork'||action==='recover'){
      if(action==='recover')toast('已恢复到新战役，原档未改动。');
      location.hash=result.id;
      return;
    }
    if(action==='act'){
      try{sessionStorage.removeItem(draftKey(s))}catch{}
    }
    if(action==='mark'){el('#modal').close();toast('存档点已保存')}
  }catch(err){
    if(epoch===ui.epoch){
      uncertain=!!err.uncertain;
      if(el('#modal[open][data-kind="saves"]')){
        ui.markError=err.message;
        const warn=el('#saveError');
        warn.textContent=err.message;
        warn.hidden=false;
      }else toast(err.message);
    }
  }finally{
    // Never replay a lost POST. Keep the controls locked until the confirming
    // read finishes, including when the new campaign's id is still unknown.
    try{
      if(epoch===ui.epoch){
        if(ui.id&&location.hash==='#'+ui.id)await read();
        else if(!ui.id&&!/^#[0-9a-f]{32}$/.test(location.hash))await refreshShelf(true);
        if(uncertain&&ui.busy===epoch&&!el('#modal[open][data-kind="saves"]')){
          toast('未收到操作回执。请核对存档和当前进度，再决定是否重试。');
        }
      }
    }finally{
      if(ui.busy===epoch){
        ui.busy=0;
        root.removeAttribute('aria-busy');
      }
    }
  }
}
function chooseStory(id){
  const f=ui.form, stories=ui.home.stories;
  if(id!=='custom'&&!stories.some(s=>s.id===id))return;
  const book=ui.home.worldbooks?.find(b=>b.id===id);
  f.savedBooks[f.story]=f.books.slice();
  f.books=[...(f.savedBooks[id]||book?.suggested||[])];
  if(!f.roundsEdited)f.rounds=book?.rounds||3;
  const previous=stories.find(a=>a.id===f.story);
  if(!f.title||f.title===previous?.title||f.title==='自定义战役')f.title=stories.find(a=>a.id===id)?.title||'自定义战役';
  f.story=id;
}
function click(event) {
  const button=event.target.closest('[data-do]');
  if(!button)return;
  const {do:action,id}=button.dataset;
  if(action==='theme')return theme(!document.body.classList.contains('dark'));
  if(action==='close')return el('#modal').close();
  if(action==='rules')return rules();
  if(action==='reveal'&&ui.state?.game.revealed){
    ui.reveal=false;
    redact(ui.state.game);
    ui.stamp='';draw(ui.state,false);
    if(!ui.busy)return read();
    return;
  }
  if(ui.busy)return;
  if(action==='saves')return saves();
  if(action==='peek')return previewPoint(button);
  if(action==='team')return team();
  if(action==='rulebook')return rulebook();
  if(action==='rule'||action==='reference')return rulebook(id,action==='reference');
  if(action==='lookup')return loreDialog(ui.state.game);
  if(action==='retry')return route();
  if(action==='reveal'){
    ui.reveal=true;
    return read();
  }
  if(action==='recover')return send('recover',{id,rev:Number(button.dataset.rev),checkpoint:Number(button.dataset.point)});
  if(action==='fork'){
    const upgrade=ui.state.game.can_upgrade_lore&&el('#modal[open] #upgradeLore')?.checked;
    return send(action,{checkpoint:Number(id),...(upgrade?{dynamic_lore:true}:{})});
  }
  if(['step','run','pause','prepare'].includes(action))return send(action);
  const f=ui.form;
  if(action==='tailor')return tailor(Number(id));
  if(action==='uploadBook'||action==='manageBooks')return manageBooks(action==='uploadBook');
  if(action==='classic'||action==='pf2e'){
    if(action!==f.system){
      f.worldbooks=[];
      [f.title,f.alternateTitle]=[f.alternateTitle,f.title];
      f.system=action;
      fillSlots(f,ui.home.agents);
      if(action==='classic'&&f.mode==='demo'&&f.story==='custom')chooseStory(ui.home.stories[0].id);
    }
    return drawHome(focusKey());
  }
  if(action==='preview'){
    f.preview=Number(id);
    drawHome(focusKey());
    return el('.buildPreview')?.scrollIntoView({block:'nearest'});
  }
  if(action==='library')return dialog('选择剧本',gallery(),'library');
  if(action==='story'){
    chooseStory(id);
    if(el('#modal[open]')){
      el('#modal').close();
      return drawHome('[data-do="library"]');
    }
  }
  if(action==='prev'||action==='next'){
    const stories=ui.home.stories, n=stories.length, i=stories.findIndex(s=>s.id===f.story);
    const next=action==='prev'?(Math.max(i,0)+n-1)%n:(i+1)%n;
    chooseStory(stories[next].id);
  }
  if(action==='watch'||action==='join')f.human=action==='join';
  if(action==='demo'||action==='ai'){
    if(f.mode==='demo'&&action==='ai'){f.local_lore=false;f.worldbooks=[]}
    f.mode=action;
    if(action==='demo'&&f.system==='classic'&&f.story==='custom')chooseStory(ui.home.stories[0].id);
  }
  fillSlots(f,ui.home.agents);
  drawHome(focusKey());
}
function edit(event) {
  const node=event.target, value=node.value, name=node.name;
  const f=ui.form;
  if(node.form?.id==='pfBuild'&&event.type==='change')return updateBuild(node.form);
  if(node.form?.id==='mark'&&event.type==='input'){
    ui.markDraft=value;ui.markError='';
    el('#saveError').hidden=true;
    return;
  }
  if(node.form?.id==='move'){
    try{sessionStorage.setItem(draftKey(ui.state),value)}catch{}
    return;
  }
  if(node.form?.id!=='create')return;
  if(name.startsWith('build.')&&event.type==='change'){
    f.preview=Number(name.slice(6));
    f.builds[f.preview]=value;
    return drawHome(focusKey());
  }
  if(name==='extended_rules'||name==='extended_world'){f[name]=node.checked;return}
  if(name.startsWith('book.')&&event.type==='change'){
    f.books[Number(name.slice(5))]=value;
    return drawHome(focusKey());
  }
  if(name==='reference'||name==='local_lore'){f[name]=node.checked;return}
  if(name.startsWith('hero.'))f.hero[name.slice(5)]=value;
  else if(name.startsWith('seat.')||name==='gm'||name==='npc'){
    if(event.type!=='change')return;
    const key=name.startsWith('seat.')?Number(name.slice(5)):name;
    const other=slots(f).find(k=>k!==key&&slotValue(f,k)===value);
    if(other!==undefined)setSlot(f,other,slotValue(f,key));
    setSlot(f,key,value);
    drawHome(focusKey());
  }
  else if(['title','premise'].includes(name))f[name]=value;
  else if(['size','rounds','manual'].includes(name)&&event.type==='change'){
    if(name==='size'&&f.preview>=Number(value))f.preview=0;
    if(name==='rounds')f.roundsEdited=true;
    f[name]=name==='manual'?node.checked:Number(value);
    if(name==='size')fillSlots(f,ui.home.agents);
    drawHome(focusKey());
  }
}
function start(){
  let dark=false;
  try{dark=localStorage.getItem('theme')==='dark'}catch{}
  theme(dark);
  el('#back').insertAdjacentHTML('afterbegin',icon('back',15));
  el('[data-do="rules"]').insertAdjacentHTML('afterbegin',icon('help'));
  el('#modal').addEventListener('close',()=>{
    if(!el('#modal').open){
      el('#modal').replaceChildren();ui.markDraft=undefined;ui.markError='';
      if(ui.dialogButton&&document.activeElement===document.body)el(ui.dialogButton)?.focus({preventScroll:true});
      ui.dialogButton='';
    }
    if(location.hash==='#rules')history.replaceState(null,'','#home');
  });
  document.addEventListener('error',event=>{
    if(event.target.matches?.('.memberBadge img'))event.target.remove();
  },true);
  document.addEventListener('click',click);
  document.addEventListener('input',edit);
  document.addEventListener('change',edit);
  document.addEventListener('submit',event=>{
    event.preventDefault();
    const form=event.target, data=new FormData(form);
    if(form.id==='create')send('create');
    if(form.id==='pfBuild')applyBuild(form);
    if(form.id==='pfBrowse')lookupLore(data.get('query'));
    if(form.id==='move')send('act',{text:data.get('text')});
    if(form.id==='pfMove')send('act',{choice:data.get('choice'),request_id:crypto.randomUUID()});
    if(form.id==='pfLookup'){
      const filters={};
      for(const key of ['rank','tradition','rarity','trait']){
        if(data.get(key))filters[key]=key==='rank'?Number(data.get(key)):data.get(key).trim();
      }
      if(filters.rank)filters.spell_class='spell';
      lookupRule(data.get('query'),data.get('kind'),false,filters);
    }
    if(form.id==='mark')send('mark',{label:data.get('label')});
  });
  window.addEventListener('hashchange',route);
  window.addEventListener('resize',()=>{
    const panel=el('.feed');
    if(panel&&ui.follow)panel.scrollTop=panel.scrollHeight;
  });
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){clearTimeout(ui.timer);return}
    if(!ui.busy){if(ui.id)read();else refreshShelf()}
  });
  route();
}
if(typeof document!=='undefined')start();
