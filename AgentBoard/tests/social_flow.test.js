'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

function host(){
  const nodes=new Map(),listeners={};
  const noop=()=>{};
  const node=key=>{
    if(!nodes.has(key))nodes.set(key,{
      style:{setProperty:noop},dataset:{},classList:{toggle:noop},value:'',
      addEventListener:noop,focus:noop,setAttribute:noop,removeAttribute:noop,querySelector:node
    });
    return nodes.get(key);
  };
  const agents=Object.fromEntries(['Alpha','Beta','C','D','E','F','G','off'].map(id=>
    [id,{name:id,enabled:id!=='off',provider:'openai',model:'offline',steps:8,timeout:120,task_tools:[]}]));
  const initial={agents,pairing:true,multi:true,blind:true,room:null,topics:[],items:[],bonds:{items:[],more:false}};
  const ctx=vm.createContext({
    document:{body:node('body'),querySelector:node,querySelectorAll:()=>[],
      addEventListener:(k,fn)=>(listeners[k]??=[]).push(fn)},
    location:{hash:''},window:{addEventListener:noop},setInterval:noop,setTimeout:noop,clearTimeout:noop,
    localStorage:{getItem:noop,setItem:noop},initial,URLSearchParams,queueMicrotask
  });
  const run=code=>vm.runInContext(code,ctx);
  for(const file of ['app','room','bonds'])run(readFileSync(join(__dirname,'../web',file+'.js'),'utf8'));
  run('state=initial');
  return {initial,run,node,listeners};
}

test('ordered groups cap at six, exclude disabled members and respect an existing roster',()=>{
  const {initial,run,node}=host();
  run('pair=["off","F","F","E","D","Alpha","Beta","C","G"]');
  assert.equal(run('roomMembers().join()'),'F,E,D,Alpha,Beta,C');
  assert.equal(run('roomOptions().includes("off")'),false);
  assert.equal(run('roomSetup.config().members.join()'),'F,E,D,Alpha,Beta,C');
  assert.equal((run('roomIntro()').match(/data-room-mode=/g)||[]).length,6);
  initial.room={members:['F','C','D'],count:4,budget:9,mode:'free',status:'active',speaker:'C',id:1};
  initial.latest=initial.room;
  run('roomUI()');
  assert.equal(run('roomMembers().join()'),'F,C,D');
  assert.equal(node('#budget').max,String(Math.floor(Number.MAX_SAFE_INTEGER/3)));
  assert.match(node('#roomStatus').textContent,/第 2\/3 轮/);
  assert.equal(node('#roomRoster').textContent,'3 人 · 自由聊天');
  assert.match(node('#roomStatus').textContent,/判断是否接话/);
  assert.match(node('#privacy').innerHTML,/最多 3 次评分请求/);
  initial.room.scheduled=true;
  run('roomUI()');
  assert.match(node('#roomStatus').textContent,/C 正在回复/);
  assert.equal(node('#roomMention').hidden,false);
  initial.room=null;
  initial.multi=false;
  assert.equal(run('roomMembers().length'),2);
  assert.doesNotMatch(run('roomIntro()'),/data-room-mode/);
});

test('free chat uses active seats for progress and offers departed members for reinvitation',async()=>{
  const {initial,run,node}=host();
  const room=initial.room=initial.latest={members:['F','C','D'],active_members:['C','D'],round_number:2,
    round_limit:3,count:3,budget:7,mode:'free',status:'active',speaker:'C',id:1};
  run('roomUI()');
  await Promise.resolve();
  assert.match(node('#roomStatus').textContent,/第 2\/3 轮/);
  assert.equal(node('#roomRoster').textContent,'2/3 人 · 自由聊天');
  assert.match(node('select').innerHTML,/邀回 · F/);
  assert.match(node('#privacy').innerHTML,/最多 2 次评分请求/);
  room.active_members=[];
  room.status='ended';
  room.reason='在场不足两人，请 @ 邀回成员';
  run('roomUI()');
  await Promise.resolve();
  assert.equal(node('#pause').hidden,true);
  assert.equal(node('#send').disabled,false);
  assert.match(node('#prompt').placeholder,/邀回/);
  assert.equal(node('#roomStatus').textContent,room.reason);
  assert.doesNotMatch(run('messageHTML({topic:1,id:2,ts:"2026-01-01 12:30:00",body:"邀回",author:"我",witnesses:["D"]})'),/data-bond-line/);
});

test('public markers contain no memory text and are scoped to committed group messages',()=>{
  const {initial,run}=host();
  initial.bond_lines={2:{event:true,impressions:1,body:'不要公开'}};
  const msg=run('messageHTML({topic:8,id:2,ts:"2026-01-01 12:30:00",body:"公开发言",author:"C"})');
  assert.match(msg,/data-bond-line="2"/);
  assert.match(msg,/data-bond-topic="8"/);
  assert.doesNotMatch(msg,/不要公开/);
  assert.doesNotMatch(run('view="chat";messageHTML({topic:8,id:2,ts:"2026-01-01 12:30:00",body:"私聊内容"})'),/data-bond-line/);
});

test('the relationship tab escapes names and bodies and links to the original speaker',()=>{
  const {initial,run}=host();
  initial.agents.C.name='<img onerror=invalid>';
  initial.bonds.items=[{id:2,rev:1,kind:'impression',owner:'Alpha',peer:'C',body:'<script>alert(1)</script>',
    witnesses:['C','Alpha'],writer:'agent',updated:'2026-01-01 12:30:00',source:'room',origin:{topic:3,line:7},author:'我'}];
  const html=run('function sourceControl(t,l,a){return "origin="+[t,l,a].join()} bondsUI.tab()');
  assert.doesNotMatch(html,/<script>|<img onerror/);
  assert.match(html,/&lt;script&gt;/);
  assert.match(html,/origin=3,7,我/);
  assert.match(html,/data-bond-forget="2"/);
});

test('the mention picker uses exact permanent IDs and preserves the following text',()=>{
  const {initial,run,node}=host();
  initial.agents.C.name='小明';
  initial.agents.D.name='小明 老师';
  run('pair=["C","D"];rendered={state,view,agent,chat,topic,blank}');
  node('#prompt').value='老师能参加吗？';
  run('mention("C")');
  assert.equal(node('#prompt').value,'@C 老师能参加吗？');
  run('mention("D")');
  assert.equal(node('#prompt').value,'@D 老师能参加吗？');
});

test('a delayed history fetch cannot reset a newer filter during a poll',async()=>{
  const {initial,run,node,listeners}=host();
  initial.agents.C.name=initial.agents.D.name='同名';
  run('view="card";rendered={state,view,agent,chat,topic,blank};let cardSection="bonds",loads=[];'+
      'api=url=>new Promise(resolve=>loads.push({url,resolve}));function sourceControl(){return ""}bondsUI.tab()');
  const change=value=>listeners.change.forEach(fn=>fn({target:{id:'bondPeer',value,dataset:{}}}));
  change('C');
  change('D');
  initial.bonds.items=[{kind:'event',body:'全体记录',witnesses:[]}];
  const pending=run('bondsUI.tab()');
  assert.match(pending,/value="D" selected/);
  assert.doesNotMatch(pending,/全体记录/);
  await new Promise(done=>setImmediate(done));
  assert.match(run('loads[2].url'),/peer=D/);
  run('loads[2].resolve({items:[{id:8,kind:"impression",owner:"Alpha",peer:"D",source:"room",author:"我",'+
      'origin:{topic:1,line:4},updated:"2026-01-01 00:00:00",body:"当前看法"}],more:false})');
  run('loads[0].resolve({items:[]});loads[1].resolve({items:[]})');
  await new Promise(done=>setImmediate(done));
  assert.equal(node('#bondPeer').value,'D');
  assert.match(node('#bondList').innerHTML,/当前看法/);
  assert.match(node('#bondList').innerHTML,/同名 · D/);
});

test('OpenAI-compatible settings never submit effort or connection metadata',()=>{
  const {initial,run,node}=host();
  initial.agents.C.provider='openai';
  initial.agents.C.connection='offline';
  run('agent="C"; loadSettings(state.agents.C)');
  assert.equal(node('#effort').hidden,true);
  assert.equal(node('#effortLabel').hidden,true);
  assert.deepEqual(Object.keys(run('values()')).sort(),['model','steps','task_tools','timeout']);
});

// Only the isolated Python fixture supplies this flag. Regular node --test
// remains dependency-free and does not start a service or use a real browser.
if(process.argv[2]==='--offline-browser'){
  test('offline browser workflow with a temporary loopback workspace', {timeout:150000}, async()=>{
    const {chromium}=require('playwright');
    const url=process.argv[3];
    assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
    const browser=await chromium.launch({headless:true,executablePath:process.env.AGENTBOARD_TEST_BROWSER||undefined});
    try{
      const page=await browser.newPage({viewport:{width:1440,height:900},hasTouch:true,locale:'zh-CN'});
      const get=selector=>page.locator(selector);
      const visible=selector=>get(selector).first().waitFor({state:'visible'});
      const errors=[];
      page.setDefaultTimeout(8000);
      page.on('pageerror',e=>errors.push(e.message));
      page.on('response',r=>{if(r.status()>=400)errors.push(r.status()+' '+r.url())});
      await page.route('**/*',r=>r.request().url().startsWith(url+'/')?r.continue():r.abort());
      await page.goto(url,{waitUntil:'domcontentloaded'});
      await visible('[data-pick-room]');
      const check=async()=>{
        const overflow=await page.evaluate(()=>Array.from(document.querySelectorAll(
          'html,body,#center,.socialHero,.bar,.seatOrder li,.seatPool,.cardTabs,.bondBook,.bondRow,dialog[open],.memoryHead,.bondTools,#roomControls,#compose,#bottom,.gameFoot,.gameCenter,.tools,.seatBody,#stream'))
          .filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+3).map(el=>el.id||el.className||el.tagName));
        assert.deepEqual(overflow,[],JSON.stringify(page.viewportSize()));
      };
      await get('[data-pick-room]').focus();
      await page.keyboard.press('Enter');
      await visible('#memberDialog');
      for(const i of [2,3,4,5])await get(`[data-member-index="${i}"]`).click();
      assert.equal(await get('[data-member-index]:disabled').count(),1);
      await get('[data-shift="-1"][data-seat="3"]').click();
      await get('[data-use-room]').click();
      for(const [width,height] of [[1440,900],[1101,760],[1100,740],[791,820],[790,800],[540,720],
                                  [390,844],[320,568],[734,375]]){
        await page.setViewportSize({width,height});
        if(width===390)await get('#theme').click();
        await get('[data-room-mode="free"]').click();
        await check();
        await get('[data-room-mode="blind"]').click();
        await check();
        await get('[data-pick-room]').click();
        await check();
        await page.keyboard.press('Escape');
      }
      await page.setViewportSize({width:1440,height:900});
      await get('#roomMention select').selectOption('Beta');
      assert.match(await get('#prompt').inputValue(),/^@Beta /);
      await get('#prompt').pressSequentially('Start');
      await get('#budget').fill('2');
      const sent=page.waitForRequest(r=>r.url().endsWith('/api/room')&&r.method()==='POST');
      await get('#send').click();
      const body=(await sent).postDataJSON();
      assert.deepEqual(body.members,['Alpha','Beta','Delta','Gamma','Extra','Local']);
      assert.equal(body.mode,'blind');
      await visible('#roomStatus:has-text("都已聊完")');
      assert.equal(await get('[data-bond-line]').count(),7);
      await get('#roomRoster').click();
      assert.equal(await get('.seatOrder li').count(),6);
      await page.keyboard.press('Escape');
      await page.setViewportSize({width:390,height:844});
      await get('[data-bond-line="1"]').click();
      await get('#bondBody').fill('一同拟定计划');
      await check();
      await get('#bondDialog .cta').click();
      await visible('[data-bond-line="1"]:has-text("已记下")');
      await get('[data-bond-line="3"]').click();
      await get('#bondKind').selectOption('impression');
      await get('#bondOwner').selectOption('Alpha');
      await get('#bondAbout').selectOption('Beta');
      await get('#bondBody').fill('有具体建议');
      await get('#bondDialog .cta').click();
      await get('nav [data-view=card]').click();
      await get('button[data-section=bonds]').click();
      await get('#bondPeer').selectOption('Beta');
      await page.waitForFunction(()=>document.querySelectorAll('#bondList .bondRow').length===2);
      await check();
      await get('[data-bond-edit]').first().click();
      await get('#bondBody').fill('一起修改了提案');
      await get('#bondDialog .cta').click();
      await visible('.bondRow:has-text("修改了提案")');
      await get('[data-bond-forget]').first().click();
      await get('#bondDialog .cta').click();
      await page.waitForFunction(()=>document.querySelectorAll('#bondList .bondRow').length===1);
      await get('#bondList [data-source-topic]').first().click();
      await visible('[data-line="1"]');
      assert.ok(await get('#bottom').isHidden());
      await page.setViewportSize({width:320,height:568});
      await get('nav [data-view=games]').click();
      for(const room of [1,2,3]){
        await get(`button[data-game=open][data-id="${room}"]`).click();
        await get('[data-bond-game]').click();
        const panel=get('#afterpartyPanel');
        const ap=key=>panel.locator('[data-ap-key="'+key+'"]');
        const remember=ap('remember');
        await remember.waitFor();
        const rounds=[3,6,1][room-1];
        if(rounds>1){
          const picker=ap('candidate-round');
          assert.equal(await picker.locator('option').count(),rounds);
          await picker.selectOption('1');
        }else{
          assert.equal(await ap('candidate-round').count(),0);
        }
        const fact=await panel.locator('.ap-result').innerText();
        assert(fact.trim());
        await check();
        await remember.click();
        await ap('source-record').waitFor();
        await panel.getByText(fact,{exact:true}).first().waitFor();
        await check();
        await ap('source-record').click();
        await visible('.gameTop [data-game=lobby]');
        assert.equal(await get('#godView:checked,#godMobile:checked').count(),0);
        await get('.gameTop [data-game=lobby]').click();
      }
      await get('nav [data-view=card]').click();
      await get('#bondList [data-bond-source="1"]').first().click();
      await visible('.beaconRoom');
      await page.setViewportSize({width:1440,height:900});
      await get('nav [data-view=chat]').click();
      for(const [id,name] of [['Local','OpenAI 兼容接口'],['Extra','其他接口'],['Alpha','OpenAI 兼容接口'],
                             ['Beta','OpenAI 兼容接口'],['Gamma','OpenAI 兼容接口']]){
        await get(`#agents [data-agent="${id}"]`).click();
        await visible(`#who:has-text("${name}")`);
        if(id==='Local')assert(await get('#effortLabel').isHidden()&&await get('#effort').isHidden());
      }
      await get('nav [data-view=room]').click();
      await get('#fresh').click();
      await get('[data-room-mode="round"]').click();
      await get('#prompt').fill('静默验收');
      await get('#send').click();
      await visible('#roomStatus:has-text("都已聊完")');
      assert.deepEqual(await get('#stream .message .bubble').allTextContents(),['静默验收','保留这句建议。']);
      const download=page.waitForEvent('download');
      await get('#export').click();
      const exported=JSON.parse(readFileSync(await (await download).path(),'utf8'));
      assert.deepEqual(exported.items.map(m=>m.body),['静默验收','保留这句建议。']);
      assert.doesNotMatch(JSON.stringify(exported),/done|ready_count|impression/);
      await get('#fresh').click();
      await get('[data-room-mode="free"]').focus();
      await page.keyboard.press('Enter');
      assert.match(await get('#privacy').textContent(),/最多 6 次评分请求/);
      assert.equal(await get('#freeThreshold').inputValue(),'3.5');
      await get('#freeThreshold').selectOption('4');
      const freeRequest=page.waitForRequest(r=>r.url().endsWith('/api/room')&&r.method()==='POST');
      await get('#prompt').fill('自由聊天验收');
      await get('#send').click();
      assert.equal((await freeRequest).postDataJSON().threshold,4);
      await visible('#roomStatus:has-text("暂时无人接话")');
      assert.deepEqual(await get('#stream .message .bubble').allTextContents(),
        ['自由聊天验收','这是值得补充的一点。','顺着这个观点再补充一句。']);
      await get('#roomRoster').click();
      assert.match(await get('#memberDialog .seatBody').textContent(),/须高于 4 分/);
      await page.keyboard.press('Escape');
      assert.doesNotMatch(await get('#stream').textContent(),/motivation|4\.8|候选草稿/);
      assert.equal(await get('#pause').textContent(),'继续讨论');
      await check();
      await get('#prompt').fill('暂别验收');
      await get('#send').click();
      await visible('#roomRoster:has-text("0/6")');
      assert.equal(await get('#pause').isVisible(),false);
      assert.match(await get('#roomStatus').textContent(),/邀回/);
      assert.equal(await get('#stream .message .bubble').count(),4);
      for(const [width,height] of [[1440,900],[791,820],[790,800],[390,844],[320,568]]){
        await page.setViewportSize({width,height});
        await check();
        await get('#roomRoster').click();
        await check();
        assert.equal(await get('#memberDialog .away').count(),6);
        await page.keyboard.press('Escape');
      }
      await page.setViewportSize({width:390,height:844});
      await get('#roomRoster').focus();
      await page.keyboard.press('Enter');
      await get('[data-call-member="Beta"]').focus();
      await page.keyboard.press('Enter');
      assert.equal(await get('#prompt').inputValue(),'@Beta ');
      await get('#prompt').pressSequentially('1');
      await get('#send').click();
      await visible('#roomRoster:has-text("1/6")');
      assert.equal(await get('#stream .message').last().locator('.bondMark').count(),0);
      await get('#roomMention select').selectOption('Gamma');
      assert.equal(await get('#prompt').inputValue(),'@Gamma ');
      await get('#prompt').pressSequentially('2');
      await get('#send').click();
      await visible('#roomRoster:has-text("2/6")');
      await visible('#roomStatus:has-text("暂时无人接话")');
      assert.equal(await get('#pause').isVisible(),true);
      assert.deepEqual(await get('#stream .message .bubble').allTextContents(),[
        '自由聊天验收','这是值得补充的一点。','顺着这个观点再补充一句。','暂别验收','@Beta 1','@Gamma 2','收到新的邀请。']);
      assert.doesNotMatch(await get('#stream').textContent(),/leave|motivation|已退出/);
      await get('.message').nth(5).locator('.bondMark').click();
      await visible('#bondBody');
      await get('#bondKind').selectOption('impression');
      assert.deepEqual(await get('#bondOwner option').evaluateAll(opts=>opts.map(o=>o.value)),['Beta','Gamma']);
      await page.keyboard.press('Escape');
      await check();
      assert.deepEqual(errors,[]);
    }finally{
      await browser.close();
    }
  });
}
