'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');

function host(nodes={}){
  const requests=[], listeners={}, stream={addEventListener(){}};
  const ctx=vm.createContext({
    document:{addEventListener:(type,fn)=>{listeners[type]=fn}},
    $:id=>nodes[id]??stream, state:{agents:{Alpha:{},Beta:{}},bonds:{items:[]},items:[]},
    esc:v=>String(v??'').replaceAll('<','&lt;'), icon:()=>'', roleName:()=>'同名',
    view:'card', agent:'Alpha', pending:false, isRendered:()=>true, when:t=>t,
    openAfterparty:o=>requests.push(o), openAfterpartyReplay:o=>requests.push(o),
    noteSource:n=>n.source, sourceControl:()=>'', URLSearchParams, queueMicrotask
  });
  const run=src=>vm.runInContext(src,ctx);
  for(const p of ['cards','bonds'])run(readFileSync(join(__dirname,'../web',p+'.js'),'utf8'));
  run("cardSection='bonds'");
  function click(dataset){listeners.click({target:{closest:()=>({dataset})}})}
  return {run,click,state:ctx.state,requests,ctx,change:target=>listeners.change({target})};
}

const fact={id:7,rev:1,kind:'event',source:'game',game_type:'beacon',early:true,
  origin:{room:17,round:2},witnesses:['Alpha','Beta'],body:'公开结算',writer:'user',updated:'昨天'};

test('relationship cards distinguish a confirmed event, an explicit direction, and plain text',()=>{
  const {run,state}=host();
  state.bonds.items=[fact,{...fact,id:9,kind:'impression',owner:'Alpha',peer:'Beta',
    body:'<本人看法>',tags:{cooperation:1,trust:-1}},{...fact,id:10,kind:'impression',
    owner:'Alpha',peer:'Beta',body:'很信任，赢了也还是竞争对手'}];
  const html=run('bondsUI.tab()');
  assert.match(html,/同名 · Alpha 对 同名 · Beta/);
  assert.match(html,/提前结束/);
  assert.match(html,/第 2 轮/);
  assert.match(html,/&lt;本人看法/);
  assert.match(html,/data-bond-opine="7"/);
  assert.doesNotMatch(html,/data-bond-edit="7"/);
  assert.match(html,/data-bond-edit="9"/);
  assert.equal((html.match(/class="bondTags"/g)||[]).length,1);
  assert.match(html,/信任感.*减弱/);
  assert.match(html,/合作默契.*增强/);
  assert.doesNotMatch(html,/竞争倾向.*增强/);
});

test('only source coordinates and current references are forwarded to navigation',()=>{
  const {run,state,click,requests}=host();
  state.bonds.items=[fact];
  const html=run('bondsUI.tab()');
  assert.match(html,/data-bond-tab="relations"/);
  assert.match(html,/data-bond-tab="album"/);
  click({bondTab:'relations'});
  click({bondAlbum:'7'});
  click({bondSource:'17',bondRound:'2',bondType:'beacon'});
  assert.deepEqual(JSON.parse(JSON.stringify(requests)),[
    {tab:'relations',agent:'Alpha'},
    {tab:'album',agent:'Alpha',ref:{memory_id:7,rev:1}},
    {room:17,round:2,game_type:'beacon'}
  ]);
});

test('a modern host opens the exact table for a cost-aware confirmation without a legacy write',()=>{
  const {ctx,requests,click}=host();
  ctx.view='games';
  ctx.gameUI={page:'room',room:17,ledgerRound:2};
  ctx.state.table={room:17,game:{status:'ended',game_type:'beacon',ledger:[{round:1},{round:2},{round:3}]}};
  ctx.api=()=>requests.push('unexpected direct call');
  click({bondGame:'17',witness:'Alpha'});
  assert.deepEqual(JSON.parse(JSON.stringify(requests)),[
    {tab:'album',room:17,round:2,game_type:'beacon',preferUnsaved:true}
  ]);
  click({bondGame:'19',witness:'Beta'});
  assert.equal(requests.length,1);
});

test('the legacy host retains room opinions without offering unsupported table opinions',()=>{
  const {ctx,state,run}=host();
  delete ctx.openAfterparty;
  state.bonds.items=[fact,{...fact,source:'room',id:11,origin:{topic:3,line:5},author:'Alpha'}];
  const page=run('bondsUI.tab()');
  assert.doesNotMatch(page,/data-bond-opine="7"/);
  assert.match(page,/data-bond-opine="11"/);
  assert.match(page,/data-bond-edit="11"/);
  assert.match(page,/data-bond-forget="7"/);
});

test('a failed panel script cannot silently downgrade the protocol or bypass confirmation',()=>{
  const {ctx,state,run,click,requests}=host();
  delete ctx.openAfterparty;
  ctx.document.querySelector=s=>s==='script[src="/ap_host.js"]'?{}:null;
  state.bonds.items=[fact];
  const html=run('bondsUI.tab()');
  assert.doesNotMatch(html,/data-bond-tab/);
  assert.match(html,/data-bond-opine="7"/);
  ctx.view='games';
  ctx.gameUI={page:'room',room:17};
  state.table={room:17};
  ctx.notify=message=>requests.push(message);
  click({bondGame:'17'});
  assert.equal(requests.length,1);
  assert.match(requests[0],/刷新/);
});

test('legacy edits omit unsupported fields and a failed write stays open without retrying',async()=>{
  const sent=[],button={textContent:'保存'},alert={},input={value:'保留的修改'};
  const form={elements:{},querySelector:s=>s==='.cta'?button:s==='textarea'?input:alert};
  const dialog={querySelector:()=>form,showModal(){this.open=true},close(){this.open=false}};
  const {ctx,click,state,run}=host({'#bondDialog':dialog});
  delete ctx.openAfterparty;
  ctx.api=async(path,body)=>{sent.push({path,body});throw Error('未能写入')};
  state.bonds.items=[{...fact,kind:'impression',source:'room',owner:'Alpha',peer:'Beta',
    origin:{topic:3,line:5},author:'Alpha'}];
  run('bondsUI.tab()');
  for(const command of [{bondEdit:'7'},{bondForget:'7'}]){
    click(command);
    assert.doesNotMatch(dialog.innerHTML,/name="trust"/);
    await form.onsubmit({preventDefault(){}});
    assert.equal(dialog.open,true);
    assert.equal(alert.textContent,'未能写入');
    assert.equal(button.disabled,false);
    dialog.close();
  }
  assert.deepEqual(JSON.parse(JSON.stringify(sent)),[
    {path:'bonds',body:{agent:'Alpha',action:'revise',id:7,rev:1,body:'保留的修改'}},
    {path:'bonds',body:{agent:'Alpha',action:'forget',id:7,rev:1}}
  ]);
});

test('a confirmed strategy stays personal and a typed note source alone cannot claim a verified replay',()=>{
  const {run,state}=host();
  const note={key:'复盘 #17 · 2',rev:1,writer:'agent',scope:'self',source:'对局 #17 · 第 2 轮',
    updated:'昨天',body:'先对齐目标'};
  state.items=[note];
  assert.doesNotMatch(run('memoryList()'),/data-bond-source|已采纳/);
  state.items=[{...note,review_origin:{room:17,round:2,game_type:'beacon'}}];
  const html=run('memoryList()');
  assert.match(html,/复盘建议/);
  assert.match(html,/data-bond-source="17"/);
  assert.match(html,/data-bond-round="2"/);
});

function locator(){
  const calls=[],pending=[],focus=[];
  const row={focus:()=>focus.push('focus'),scrollIntoView:()=>focus.push('scroll')};
  const list={innerHTML:'',querySelector:()=>row,removeAttribute(){},setAttribute(){}};
  const nodes={'#bondDialog':{open:false},'#bondList':list,'#bondPeer':{value:''}};
  const {run,ctx,state,change}=host(nodes);
  state.bonds.items=[{...fact,id:77,body:'最近的记录'}];
  ctx.api=(path,data)=>{
    calls.push({path,data});
    return new Promise((resolve,reject)=>pending.push({resolve,reject}));
  };
  const locate=(args={})=>{
    ctx.target={member:'Alpha',operation:'show',ref:{memory_id:7,rev:1},...args};
    return run('bondsUI.locate(target)');
  };
  run('bondsUI.tab()');
  return {locate,calls,pending,focus,list,nodes,run,change};
}

test('locate rechecks an older exact revision and exposes only a boolean and the selected row',async()=>{
  const {locate,calls,pending,focus,list,run}=locator();
  const result=locate();
  assert.deepEqual(calls,[{path:'bonds?agent=Alpha&before=8',data:undefined}]);
  pending.shift().resolve({items:[fact,{...fact,id:6,body:'邻近记录'}],more:true});
  assert.equal(await result,true);
  assert.deepEqual(focus,['focus','scroll']);
  assert.match(list.innerHTML,/公开结算/);
  assert.match(list.innerHTML,/返回记录列表/);
  assert.doesNotMatch(list.innerHTML,/最近的记录|邻近记录/);
  assert.match(run('bondsUI.tab()'),/最近的记录/);
});

test('a change to the companion filter takes priority over a pending selection',async()=>{
  const {locate,pending,focus,change,list}=locator();
  const target=locate();
  change({id:'bondPeer',value:'Beta'});
  pending.shift().resolve({items:[fact]});
  assert.equal(await target,false);
  pending.shift().resolve({items:[{...fact,id:8,body:'筛选记录'}],more:false});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(list.innerHTML,/筛选记录/);
  assert.deepEqual(focus,[]);
});

test('restoring an earlier filter on tab entry cannot supersede an explicit lookup',async()=>{
  const {locate,pending,change,run,list}=locator();
  change({id:'bondPeer',value:'Beta'});
  pending.shift().resolve({items:[],more:false});
  await new Promise(resolve=>setImmediate(resolve));
  run('state.bonds.items=[];bondsUI.tab()');
  const result=locate();
  await new Promise(resolve=>setImmediate(resolve));
  pending.shift().resolve({items:[fact]});
  assert.equal(await result,true);
  pending.shift().resolve({items:[],more:false});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(list.innerHTML,/公开结算/);
});

test('locate rejects mismatched witnesses, private owners, versions, and invalid operations without opening',async()=>{
  const {locate,calls,pending,focus,list}=locator();
  for(const input of [{member:'Beta'},{operation:'save'},{ref:{memory_id:7,rev:'1'}},
                     {ref:{memory_id:Number.MAX_SAFE_INTEGER,rev:1}},{ref:null}]){
    assert.equal(await locate(input),false);
  }
  assert.equal(calls.length,0);
  for(const [item,operation] of [[{...fact,id:6},'forget'],[{...fact,rev:2},'show'],
    [{...fact,witnesses:['Beta','Gamma']},'show'],[fact,'revise'],
    [{...fact,kind:'impression',owner:'Beta',peer:'Alpha',body:'他人记忆'},'show'],
    [{...fact,kind:'impression',owner:'Alpha',peer:'Beta'},'opine']]){
    const result=locate({operation});
    pending.shift().resolve({items:[item]});
    assert.equal(await result,false);
  }
  assert.deepEqual(focus,[]);
  assert.equal(list.innerHTML,'');
  assert.ok(calls.every(r=>r.data===undefined));
});

test('late lookups cannot open an editor after another navigation, member switch, or changed preview',async()=>{
  const {locate,pending,focus,nodes,run}=locator();
  const older=locate({operation:'forget'}),newer=locate();
  const late=pending.shift();
  pending.shift().reject(new Error('离线'));
  assert.equal(await newer,false);
  late.resolve({items:[fact]});
  assert.equal(await older,false);
  const other=locate();
  run("agent='Beta'");
  pending.shift().resolve({items:[fact]});
  assert.equal(await other,false);
  run("agent='Alpha'");
  const opine=locate({operation:'opine'});
  pending.shift().resolve({items:[fact]});
  await new Promise(resolve=>setImmediate(resolve));
  pending.shift().resolve({...fact,records:[],ref:{memory_id:8,rev:1}});
  assert.equal(await opine,false);
  const returned=locate();
  nodes['#bondList']={};
  pending.shift().resolve({items:[fact]});
  assert.equal(await returned,false);
  assert.deepEqual(focus,[]);
});

// The optional offline host seeds three committed synthetic endings.
if(process.argv[2]==='--offline-browser'){
  test('two private directions, failed acknowledgment, and deletion survive card navigation',async()=>{
    const url=process.argv[3];
    assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
    const {chromium}=require('playwright');
    const browser=await chromium.launch({headless:true,executablePath:process.env.AGENTBOARD_TEST_BROWSER});
    try{
      const page=await browser.newPage({hasTouch:true,locale:'zh-CN',reducedMotion:'reduce'});
      const get=s=>page.locator(s);
      const errors=[],writes=[];
      page.setDefaultTimeout(7000);
      page.on('pageerror',e=>errors.push(e.message));
      let dropped=false;
      await page.route('**/*',async r=>{
        const req=r.request();
        if(!req.url().startsWith(url+'/'))return r.abort();
        if(req.url().endsWith('/api/bonds')&&req.method()==='POST'){
          const data=req.postDataJSON();
          writes.push(data);
          if(data.kind==='impression'&&!dropped){
            dropped=true;
            await r.fetch();
            return r.abort('failed');
          }
        }
        return r.continue();
      });
      await page.goto(url+'/#games',{waitUntil:'domcontentloaded'});
      await get('button[data-game=open][data-id="1"]').click();
      await get('[data-bond-game]').first().waitFor();
      assert.equal(await get('[data-bond-game]').count(),1);
      await get('[data-bond-game]').tap();
      const save=get('#bondDialog .cta');
      await get('[data-ap-key="candidate-round"]').selectOption('2');
      assert.equal(writes.length,0);
      assert.equal(await get('#bondDialog').isVisible(),false);
      await Promise.all([
        page.waitForResponse(r=>r.url().endsWith('/api/bonds')&&r.request().method()==='POST'&&r.ok()),
        get('[data-ap-key="remember"]').click()
      ]);
      assert.equal(writes.length,1);
      assert.deepEqual(writes[0].origin,{room:1,round:2});
      await get('nav [data-view=card]').click();
      await get('[data-section=bonds]').first().press('Enter');
      const opine=get('[data-bond-opine]');
      await opine.press('Enter');
      const holder=get('#bondOwner'),peer=get('#bondAbout'),text=get('#bondBody');
      assert.equal(await holder.inputValue(),'Alpha');
      assert.equal(await peer.inputValue(),'Beta');
      assert.ok(await holder.isDisabled());
      await text.fill('甲认为分工很默契');
      await get('[name=cooperation]').selectOption('1');
      const sizes=await page.addStyleTag({content:'@media (width: 560px) { .bondBook, #bondDialog {font-size:200%} .bondHead strong, .bondTools button, #bondDialog :is(label,legend) {font-size:inherit} }'});
      for(const [width,height] of [[1440,920],[1101,820],[791,740],[560,800],[390,844],[320,568],[734,375]]){
        await page.setViewportSize({width,height});
        const overflow=await page.evaluate(()=>Array.from(document.querySelectorAll(
          '.bondBook,.bondRow,.bondTools,#bondDialog,#bondDialog form,.bondPair,.bondTagFields'))
          .filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+3).map(el=>el.className||el.id));
        assert.deepEqual(overflow,[],String(width));
      }
      await sizes.evaluate(el=>el.remove());
      assert.equal(await save.evaluate(el=>getComputedStyle(el).transitionDuration),'0s');
      await page.setViewportSize({width:390,height:844});
      await save.click();
      await get('#bondDialog [role=alert]:not(:empty)').waitFor();
      assert.equal(await text.inputValue(),'甲认为分工很默契');
      await save.click();
      // A poll may already show the first committed write behind the dialog.
      // Wait for the retry to close it and restore the refreshed card's focus.
      await get('#bondPeer:focus').waitFor();
      await get('.bondTags:has-text("合作默契增强")').waitFor();
      assert.equal(writes.length,3);
      assert.ok(writes.every(w=>w.request_id));
      assert.notEqual(writes[0].request_id,writes[1].request_id);
      assert.deepEqual(writes[1],writes[2]);
      const event=Number(await opine.getAttribute('data-bond-opine'));
      const personal=Number(await get('[data-bond-edit]').getAttribute('data-bond-edit'));
      const locate=(memory_id,operation,rev=1)=>page.evaluate(target=>bondsUI.locate(target),
        {member:'Alpha',operation,ref:{memory_id,rev}});
      assert.equal(await locate(personal,'show'),true);
      const selected=get('.bondRow[aria-current=true]');
      assert.ok(await selected.evaluate(el=>el===document.activeElement&&el.scrollWidth<=el.clientWidth+2));
      assert.match(await selected.innerText(),/甲认为分工很默契/);
      for(const [id,operation,title] of [[personal,'revise','修改关系记忆'],[personal,'forget','遗忘这条记忆？'],
                                           [event,'opine','记录个人看法']]){
        assert.equal(await locate(id,operation),true);
        assert.equal(await get('#bondTitle').innerText(),title);
        if(operation!=='forget')assert.equal(await text.inputValue(),'甲认为分工很默契');
        await page.keyboard.press('Escape');
        await get('#bondDialog').waitFor({state:'hidden'});
      }
      assert.equal(writes.length,3);
      await get('[data-bond-return]').click();
      await get('[data-bond-edit]').waitFor();
      assert.equal(await get('.bondRow').count(),2);
      await get('#theme').tap();
      await get('[data-bond-edit]').tap();
      await get('[name=cooperation]').selectOption('-1');
      await save.click();
      await get('#bondPeer:focus').waitFor();
      await get('.bondTags:has-text("合作默契减弱")').waitFor();
      assert.equal(await locate(personal,'forget'),false);
      assert.equal(await get('#bondDialog').isVisible(),false);
      const member=id=>get('#cardMember').selectOption(id);
      await member('Beta');
      await page.waitForSelector('.character[data-owner=Beta] [data-bond-opine]');
      assert.doesNotMatch(await get('#bondList').innerText(),/甲认为|合作默契减弱/);
      await opine.click();
      assert.equal(await text.inputValue(),'');
      await text.fill('乙想继续比赛');
      await get('[name=competition]').selectOption('1');
      await save.click();
      await get('.bondTags:has-text("竞争倾向增强")').waitFor();
      await member('Gamma');
      await get('.character[data-owner=Gamma] .bondEmpty').waitFor();
      await page.reload();
      await get('button[data-section=bonds]').click();
      await get('.bondTags:has-text("合作默契减弱")').waitFor();
      assert.doesNotMatch(await get('#bondList').innerText(),/乙想继续比赛/);
      await get('.bondRow:has([data-bond-opine]) [data-bond-forget]').click();
      assert.match(await get('#bondDialog').innerText(),/看法也会一起移除/);
      await save.click();
      await get('.bondEmpty').waitFor();
      await member('Beta');
      await get('.character[data-owner=Beta] .bondEmpty').waitFor();
      assert.deepEqual(errors,[]);
    }finally{await browser.close()}
  });
}
