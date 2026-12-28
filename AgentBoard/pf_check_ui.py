"""Optional local browser acceptance. Requires Node Playwright and Edge or Chromium."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from pf_demo import offline_host
import trpg


CHECK = r"""
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
const [url,channel,output]=process.argv.slice(1);
const widths=[1440,1021,1020,821,820,581,580,390,380,320];
(async()=>{
  const browser=await chromium.launch({headless:true,channel:channel||undefined});
  try {
    const context=await browser.newContext({viewport:{width:1440,height:960},locale:'zh-CN',
      reducedMotion:'reduce',hasTouch:true});
    const origin=new URL(url).origin;
    const errors=[];
    await context.route('**/*',route=>{
      if(new URL(route.request().url()).origin===origin)return route.continue();
      errors.push('non-local request');return route.abort();
    });
    const page=await context.newPage();
    page.on('pageerror',err=>errors.push(err.message));
    page.on('console',msg=>{if(msg.type()==='error')errors.push(msg.text())});
    page.setDefaultTimeout(10000);
    const $=selector=>page.locator(selector);
    const button=(action,root='#app')=>$(root+' [data-do="'+action+'"]').first();
    const shot=async name=>{
      if(output)await page.screenshot({path:path.join(output,name+'.png'),animations:'disabled',
        fullPage:!name.startsWith('shelf-')});
    };
    const check=async (name,width)=>{
      await page.setViewportSize({width,height:width>820?960:870});
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      const result=await page.evaluate(()=>{
        const elements=document.querySelectorAll('main,header,.panel,.feed,aside,.bar,dialog[open],.pfSeat,.turnStrip,.controller,.bookSetup,#bookResults,.bookRow,.bookLine,#bookSearch');
        return [...elements].filter(e=>e.clientWidth&&e.scrollWidth>e.clientWidth+2)
          .map(e=>[e.tagName,e.className,e.clientWidth,e.scrollWidth]);
      });
      assert.deepEqual(result,[],name+' overflow at '+width+' '+JSON.stringify(result));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
    };
    const fillSizes=async name=>{
      for(const width of widths){
        await check(name,width);
        if([1440,390].includes(width))await shot(name+'-'+width);
      }
      await page.evaluate(()=>document.documentElement.style.fontSize='200%');
      await check(name+' 200%',1020);
      await page.evaluate(()=>document.documentElement.style.fontSize='');
      await check(name,1440);
    };
    const waitFor=state=>page.waitForFunction(state);
    const state=()=>page.evaluate(()=>JSON.parse(JSON.stringify(ui.state)));
    const create=async()=>{
      await $('#create button[type=submit]').click();
      await waitFor(()=>ui.state?.game?.history?.length&&!ui.state.job&&!ui.busy);
    };
    await page.goto(url);
    await button('pf2e').focus();
    await page.keyboard.press('Enter');
    assert.equal(await button('pf2e').getAttribute('aria-pressed'),'true');
    await button('join').click();
    await $('[name="size"]').selectOption('2');
    await $('[name="build.1"]').selectOption('sentinel');
    await button('preview').click();
    await button('tailor').click();
    await $('#pfBuild [name=training]').selectOption('speaker');
    await $('#pfBuild [name=general]').selectOption('toughness');
    await $('#pfBuild [name=prepared]').selectOption('armor');
    await waitFor(()=>!document.querySelector('#pfBuild button').disabled);
    assert.match(await $('#buildSummary').innerText(),/秘法护甲/);
    await check('custom build',320);
    await shot('custom-320');
    await $('#pfBuild button').click();
    assert.equal(await $('[name="build.0"]').inputValue(),'custom');
    for(const name of ['extended_world','extended_rules']){
      if(await $('[name="'+name+'"]').count())await $('[name="'+name+'"]').check();
    }
    await fillSizes('setup');
    await create();
    const first=await state();
    assert.equal(first.game.task,'human');
    assert.deepEqual(Object.keys(first.game.pf.details),['p1']);
    assert(first.game.pf.details.p1.skills.performance);
    assert(first.game.pf.choices.some(m=>m.id==='armor'));
    assert(!JSON.stringify(first.game).includes('蓝色封蜡'));
    assert.equal(await button('reveal').count(),0);
    await fillSizes('encounter');
    await button('rulebook').click();
    await $('#pfLookup [name=query]').fill('Detect Magic');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>document.querySelectorAll('#pfResults .ruleResult').length===2);
    for(const width of [1440,390,320])await check('search',width);
    await shot('search-320');
    await $('#pfLookup [name=query]').fill('');
    await $('#pfLookup [name=kind]').selectOption('spell');
    await $('#pfLookup .pfFilters summary').click();
    await $('#pfLookup [name=rank]').selectOption('1');
    await $('#pfLookup [name=tradition]').selectOption('arcane');
    await $('#pfLookup button').click();
    await waitFor(()=>document.querySelector('#pfResults .ruleResult'));
    assert(!(await $('#pfResults').innerText()).includes('Detect Magic'));
    await check('filtered',320);
    await page.keyboard.press('Escape');
    await button('lookup').tap();
    await $('#pfBrowse input').fill('Absalom');
    await page.keyboard.press('Enter');
    await $('#loreResults .entry').first().waitFor();
    if(first.game.pf.pin.extended_world)assert.match(await $('#loreResults').innerText(),/地图坐标/);
    assert.deepEqual((await state()).game,first.game);
    await button('reference','#modal').click();
    await $('#pfResults .ruleResult').first().waitFor();
    assert((await $('#pfResults').innerText()).includes('旧版资料'));
    await page.keyboard.press('Escape');
    await $('#pfMove select').selectOption('barrage.2');
    await $('#pfMove button').tap();
    await waitFor(()=>ui.state?.game?.turn===1&&!ui.state.job&&!ui.busy);
    const after=await state();
    assert.equal(after.game.pf.combat.actions,1);
    assert.equal(after.game.pf.details.p1.slots,2);
    assert.equal(after.game.history[1].event.rolls.length,2);
    assert(!(await $('#pfMove select').innerHTML()).includes('barrage.2'));
    await $('.feed .proof summary').first().click();
    await $('.feed .proof [data-do=rule]').first().click();
    await $('#pfResults .ruleResult').first().waitFor();
    await $('#pfResults details summary').first().click();
    assert.match(await $('#pfResults').innerText(),/1d4\+1/);
    await check('proof',320);
    await page.keyboard.press('Escape');
    await $('#theme').click();
    await fillSizes('settled-dark');
    await button('saves').click();
    await $('#mark input').fill('首轮弹幕');
    await $('#mark button').click();
    await waitFor(()=>ui.state?.checkpoints?.length===1&&!ui.busy);
    await button('saves').click();
    await button('fork','#modal').click();
    await page.waitForFunction(id=>ui.state&&ui.state.id!==id,first.id);
    const fork=await state();
    assert.deepEqual(fork.game.history,after.game.history);
    assert.equal(fork.game.pf.details.p1.slots,2);
    await page.reload();
    await waitFor(()=>ui.state?.game?.turn===1);
    assert.deepEqual((await state()).game.history,after.game.history);
    await $('a.return').click();
    await button('pf2e').click();
    await button('watch').click();
    await create();
    assert.equal((await state()).game.pf.personal.length,0);
    await button('team').click();
    await button('reveal','#modal').click();
    await waitFor(()=>ui.state?.game?.revealed);
    assert((await $('#modal').innerText()).includes('蓝色封蜡'));
    await button('reveal','#modal').click();
    await waitFor(()=>!ui.state?.game?.revealed);
    assert(!(await $('#modal').innerText()).includes('蓝色封蜡'));
    await page.keyboard.press('Escape');
    await button('reveal').click();
    await waitFor(()=>ui.state?.game?.revealed);
    assert((await $('aside').innerText()).includes('蓝色封蜡'));
    await button('reveal').click();
    await waitFor(()=>!ui.state?.game?.revealed);
    assert(!(await $('body').innerText()).includes('蓝色封蜡'));
    assert.deepEqual((await state()).game.pf.details,{});
    await button('run').click();
    await waitFor(()=>!!ui.state?.job&&!ui.busy);
    await button('pause').click();
    await waitFor(()=>!ui.state?.job&&!ui.busy);
    await button('run').click();
    await waitFor(()=>ui.state?.game?.task==='ended'&&!ui.state.job);
    assert(!(await $('body').innerText()).includes('蓝色封蜡'));
    await $('a.return').click();
    await button('classic').click();
    await create();
    assert(!(await state()).game.pf);
    assert(!(await state()).game.lore);
    await $('a.return').click();
    await button('library').click();
    await $('#modal [data-do=story][data-id=flood]').click();
    await button('join').click();
    await $('[name=size]').selectOption('2');
    assert.equal(await $('[name="book.0"]').inputValue(),'shan');
    assert(!(await $('[name=local_lore]').isChecked()));
    await $('[name=local_lore]').check();
    await $('#theme').click();
    await fillSizes('classic-setup');
    await create();
    const classic=await state();
    assert.equal(classic.game.owner,1);
    assert.equal(classic.game.task,'human');
    assert(classic.game.lore.hits.some(h=>h.reason==='constant'));
    assert(!(JSON.stringify(classic).includes('密函')));
    assert.match(await $('.personalLore').innerText(),/蓝色手帕/);
    await fillSizes('classic-scene');
    await button('lookup').focus();
    await page.keyboard.press('Enter');
    await waitFor(()=>document.activeElement===document.querySelector('#pfBrowse input'));
    await page.keyboard.type('River Gate');
    await page.keyboard.press('Enter');
    await $('#loreResults .entry').first().waitFor();
    assert.match(await $('#loreResults').innerText(),/栈桥/);
    await $('#pfBrowse input').fill('蠃鱼');
    await page.keyboard.press('Enter');
    await waitFor(()=>document.querySelectorAll('#loreResults .entry').length===2);
    assert.match(await $('#loreResults').innerText(),/山海经十六遇/);
    assert(!/蓝色手帕|密函/.test(await $('#modal').innerText()));
    await fillSizes('classic-search');
    await $('#pfBrowse input').fill('密函');
    await page.keyboard.press('Enter');
    await waitFor(()=>document.querySelector('#loreResults')?.innerText.includes('没有匹配'));
    assert.deepEqual((await state()).game,classic.game);
    await page.keyboard.press('Escape');
    await waitFor(()=>document.activeElement?.dataset.do==='lookup');
    await check('classic mobile',320);
    await button('team').tap();
    assert.match(await $('#modal').innerText(),/蓝色手帕/);
    await page.keyboard.press('Escape');
    await $('#move textarea').fill('我查看河门附近的木桩。');
    await $('#move button').tap();
    await waitFor(()=>ui.state?.game?.turn===1&&!ui.state.job&&!ui.busy);
    assert((await state()).game.history.at(-1).roll);
    assert.match(await $('aside .lore').innerText(),/栈桥/);
    await button('lookup').tap();
    await $('#pfBrowse input').fill('河门');
    await page.keyboard.press('Enter');
    await $('#loreResults .entry').first().waitFor();
    await $('#modal .currentLore [data-card=classicBudget] summary').click();
    const peer=await context.newPage();
    peer.on('pageerror',err=>errors.push(err.message));
    await peer.goto(page.url());
    await peer.locator('#app [data-do=step]').click();
    await peer.waitForFunction(()=>ui.state?.game.turn===2&&!ui.state.job&&!ui.busy);
    await peer.close();
    await page.bringToFront();
    await waitFor(()=>ui.state?.game.turn===2&&document.querySelector('#loreResults')?.innerText.includes('重新查阅'));
    assert.equal(await $('#pfBrowse input').inputValue(),'河门');
    assert.equal(await $('#modal .currentLore [data-card=classicBudget][open]').count(),1);
    await page.keyboard.press('Escape');
    const advanced=await state();
    assert.equal(advanced.game.task,'human');
    assert.equal(advanced.game.history.length,5);
    await $('#theme').click();
    await fillSizes('classic-dark');
    await button('saves').click();
    await $('#mark input').fill('临河');
    await $('#mark button').click();
    await waitFor(()=>ui.state?.checkpoints?.length===1&&!ui.busy);
    await button('saves').click();
    assert.equal(await $('#upgradeLore').count(),0);
    await button('fork','#modal').click();
    await page.waitForFunction(id=>ui.state&&ui.state.id!==id,classic.id);
    await page.reload();
    await waitFor(()=>ui.state?.game?.turn===2);
    assert.deepEqual((await state()).game.history,advanced.game.history);
    assert.deepEqual((await state()).game.lore,advanced.game.lore);
    await $('a.return').click();
    await $('a.save').filter({hasText:'合成旧战役'}).click();
    await waitFor(()=>ui.state?.game?.can_upgrade_lore);
    const old=await state();
    await button('saves').click();
    assert(!(await $('#upgradeLore').isChecked()));
    await check('legacy fork',320);
    await $('#upgradeLore').check();
    await button('fork','#modal').click();
    await page.waitForFunction(id=>ui.state&&ui.state.id!==id,old.id);
    assert((await state()).game.lore);
    await page.goBack();
    await page.waitForFunction(id=>ui.state?.id===id,old.id);
    assert.deepEqual((await state()).game,old.game);
    // Use the same editor flow as a local operator. The bad markup is inert text.
    await $('a.return').click();
    if(await page.evaluate(()=>document.body.classList.contains('dark')))await $('#theme').click();
    await button('classic').click();
    await button('demo').click();
    await button('join').click();
    await $('[name=size]').selectOption('2');
    await button('library').click();
    await $('#modal [data-id="train"]').click();
    const sheet=key=>$('#bookManager [data-wb="'+key+'"]').first();
    const idleBooks=()=>waitFor(()=>document.querySelector('#bookBody')?.getAttribute('aria-busy')!=='true');
    const rows=Array.from({length:14},(_,i)=>({uid:i,order:i?10:5000,key:['银湾','Bay '+i],
      content:i?'通道标记 '+i:'银湾有紫色沙滩。退潮后，三盏石灯在水面下依次亮起。'+'沿岸古道'.repeat(6050),
      comment:i?'试阅 · '+i:'银湾的石灯'}));
    rows[1].content='<img src=invalid onerror=alert(1)>通道标记';
    rows.push({uid:14,constant:true,actor:'p1',content:'一席的羽毛笔。'},
      {uid:15,constant:true,scope:'gm',content:'藏在钟下的秘函。'},
      {uid:16,key:['银湾'],content:'{{skip}}'});
    const fixture={name:'海岸风物.json',mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify({entries:Object.fromEntries(rows.map(r=>[r.uid,r]))}))};
    assert(fixture.buffer.length>64000);
    let pickerCount=0;
    page.on('filechooser',()=>pickerCount++);
    const openUpload=async file=>{
      await waitFor(()=>!document.querySelector('#modal').open&&!document.querySelector('#bookManager'));
      await button('uploadBook').focus();
      assert.equal(await page.evaluate(()=>document.activeElement?.dataset.do),'uploadBook');
      const choose=page.waitForEvent('filechooser');
      await page.keyboard.press('Enter');
      await (await choose).setFiles(file);
    };
    await openUpload({...fixture,name:'空书.json',buffer:Buffer.alloc(0)});
    await $('#bookAlert').waitFor();
    assert.match(await $('#bookAlert').innerText(),/非空/);
    await page.keyboard.press('Escape');
    await openUpload(fixture);
    await $('#publishBook').waitFor();
    const discarded=page.waitForResponse(r=>r.request().method()==='POST'&&
      r.url().endsWith('/api/campaign')&&r.request().postDataJSON().action==='book_discard');
    await page.keyboard.press('Escape');
    assert.equal((await discarded).status(),200);
    await button('manageBooks').click();
    await $('.emptyBooks').waitFor();
    await page.keyboard.press('Escape');
    // A late preview must neither reopen the closed dialog nor leak its ticket.
    let releaseResponse, signalReady;
    const holdResponse=new Promise(done=>{releaseResponse=done});
    const responseReady=new Promise(done=>{signalReady=done});
    await page.route(origin+'/api/campaign/worldbook',async route=>{
      const response=await route.fetch();
      signalReady();await holdResponse;
      await route.fulfill({response});
    },{times:1});
    await openUpload(fixture);
    await responseReady;
    await page.keyboard.press('Escape');
    const dropped=page.waitForResponse(r=>r.request().method()==='POST'&&
      r.url().endsWith('/api/campaign')&&r.request().postDataJSON().action==='book_discard');
    await button('manageBooks').click();
    await $('.emptyBooks').waitFor();
    releaseResponse();
    assert.equal((await dropped).status(),200);
    assert.equal(await $('#publishBook').count(),0);
    await page.keyboard.press('Escape');
    await openUpload(fixture);
    await $('#publishBook').waitFor();
    assert.match(await $('.bookReport').innerText(),/可用 16 \/ 17/);
    assert.match(await $('.bookReport').innerText(),/主持 15/);
    assert.equal(await $('#bookResults img').count(),0);
    // Drop just the reply, after the server has already applied the operation.
    const loseReply=action=>page.evaluate(action=>{
      const send=window.fetch;
      window.fetch=async (url,args)=>{
        const response=await send(url,args);
        if(url==='/api/campaign'&&args?.body&&JSON.parse(args.body).action===action){
          window.fetch=send;
          await response.text();
          throw new Error('lost response');
        }
        return response;
      };
    },action);
    await loseReply('book_preview');
    await $('[name=shareBook]').click();
    await $('#bookAlert').waitFor();
    assert(!(await $('[name=shareBook]').isChecked()));
    assert(await $('#publishBook button[type=submit]').isDisabled());
    await $('#bookSearch button').click();await idleBooks();
    assert(!(await $('[name=shareBook]').isChecked()));
    assert.match(await $('.bookReport').innerText(),/主持 15/);
    assert(await $('#publishBook button[type=submit]').isEnabled());
    await $('[name=shareBook]').check();
    await waitFor(()=>document.querySelector('.bookReport')?.innerText.includes('公开 14'));
    await fillSizes('shelf-preview');
    await $('#publishBook input[name=label]').fill('沿海记录 <img src=x> '+('河港'.repeat(16)));
    await sheet('next').click();
    await waitFor(()=>document.querySelector('#matchCount')?.innerText.includes('13–16'));
    await $('#bookSearch input').fill('紫色沙滩');
    await page.keyboard.press('Enter');
    await sheet('full').waitFor();await idleBooks();
    await sheet('full').click();
    await waitFor(()=>document.querySelector('.bookEntry p')?.textContent.length>10000);
    await idleBooks();await sheet('full').click();
    assert.equal(await sheet('full').getAttribute('aria-expanded'),'false');
    assert((await $('.bookEntry p').first().textContent()).length<500);
    await loseReply('book_list');
    await $('#publishBook button[type=submit]').click();
    await $('.bookRow').waitFor();
    await idleBooks();
    assert.equal(await $('#publishBook').count(),0);
    assert.match(await $('#bookAlert').innerText(),/未能完整刷新/);
    assert.match(await $('#bookStatus').innerText(),/已导入/);
    await sheet('refresh').click();await idleBooks();
    assert.equal(await $('.bookRow').count(),1);
    assert.equal(await $('.bookRow img').count(),0);
    assert(!(await $('[name=includeBook]').isChecked()));
    await page.keyboard.press('Escape');
    await waitFor(()=>document.activeElement?.dataset.do==='uploadBook');
    await $('#theme').click();
    await openUpload(fixture);
    await $('#publishBook').waitFor();await idleBooks();
    await $('[name=shareBook]').check();
    await waitFor(()=>document.querySelector('.bookReport')?.innerText.includes('公开 14'));
    await $('#publishBook button[type=submit]').click();
    await waitFor(()=>document.querySelector('#bookStatus')?.innerText.includes('保留原书'));
    await idleBooks();
    assert.equal(pickerCount,5);
    assert.equal(await $('.bookRow').count(),1);
    assert(!(await $('[name=includeBook]').isChecked()));
    await check('long book title',1440);
    await check('shelf touch',320);
    await idleBooks();
    await sheet('preview').tap();
    await $('#bookSearch').waitFor();
    assert.doesNotMatch(await $('#bookManager').innerText(),/钟下的秘函|一席的羽毛笔/);
    await $('#bookSearch input').fill('秘函');
    await page.keyboard.press('Enter');
    await waitFor(()=>document.querySelector('#matchCount')?.innerText.includes('没有匹配'));
    await sheet('return').tap();await idleBooks();
    await sheet('rename').tap();
    await $('#renameBook input').fill('海岸风物');
    await page.keyboard.press('Enter');
    await waitFor(()=>document.querySelector('.bookRow strong')?.textContent==='海岸风物');
    await fillSizes('shelf-list');
    await check('shelf controls',320);
    assert(await page.evaluate(()=>[...document.querySelectorAll('#bookManager button')]
      .every(b=>b.offsetWidth>=44&&b.offsetHeight>=44)));
    await sheet('active').tap();
    await waitFor(()=>document.querySelector('[data-wb=active]')?.textContent==='恢复');await idleBooks();
    await sheet('active').tap();
    await waitFor(()=>document.querySelector('[data-wb=active]')?.textContent==='停用');await idleBooks();
    await $('[name=includeBook]').check();
    await page.keyboard.press('Escape');
    await waitFor(()=>document.activeElement?.dataset.do==='uploadBook');
    assert.match(await $('#bookSelection').innerText(),/海岸风物/);
    assert.match(await $('#bookSelection').innerText(),/版本 [a-f0-9]{8} · 未标注条目公开/);
    await create();
    const fromFile=await state();
    assert.match(JSON.stringify(fromFile.game.personal_lore),/羽毛笔/);
    assert.doesNotMatch(JSON.stringify(fromFile),/钟下的秘函/);
    await button('lookup').tap();
    await $('#pfBrowse input').fill('银湾');
    await page.keyboard.press('Enter');
    await $('#loreResults .entry').first().waitFor();
    assert.match(await $('#loreResults').innerText(),/紫色沙滩/);
    assert.equal(await $('#loreResults img').count(),0);
    await page.keyboard.press('Escape');
    await $('a.return').click();
    await button('pf2e').click();
    assert.doesNotMatch(await $('#bookSelection').innerText(),/海岸风物/);
    await button('manageBooks').click();
    await $('[name=includeBook]').waitFor();await idleBooks();
    await $('[name=includeBook]').check();
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:1440,height:960});
    await create();
    assert.match(JSON.stringify((await state()).game.pf.personal),/羽毛笔/);
    await $('a.return').click();
    await button('manageBooks').click();
    await sheet('remove').click();
    await sheet('cancel').click();
    await $('[name=includeBook]').check();
    await sheet('remove').click();
    await loseReply('book_list');
    await sheet('confirm').click();
    await $('.emptyBooks').waitFor();
    assert.match(await $('#bookAlert').innerText(),/未能完整刷新/);
    await page.keyboard.press('Escape');
    assert.doesNotMatch(await $('#bookSelection').innerText(),/海岸风物/);
    await page.evaluate(id=>location.hash=id,fromFile.id);
    await waitFor(()=>ui.state?.game?.task==='human');
    await page.reload();
    await waitFor(()=>ui.state?.game?.task==='human');
    assert.deepEqual((await state()).game,fromFile.game);
    await $('a.return').click();
    await button('manageBooks').waitFor();
    // Populate several local fixtures through the real endpoint for a crowded shelf.
    await page.evaluate(async()=>{
      for(let i=0;i<6;i++){
        const data=JSON.stringify({entries:[{key:['谷仓'],content:'拾到第'+i+'片羽毛。'}]});
        const file=new File([data],'合成世界书.json',{type:'application/json'});
        const {token}=await api('/worldbook',file);
        await api('',{action:'book_import',token,shared:false,title:i<2?'飞鸟录':'北塔 '+i});
      }
    });
    await button('manageBooks').click();
    await $('#filterBooks').waitFor();await idleBooks();
    await $('#filterBooks').fill('飞鸟录');
    assert.equal(await $('.bookRow:visible').count(),2);
    const versions=await $('.bookRow:visible .bookVersion').allTextContents();
    assert.notEqual(versions[0],versions[1]);
    await $('#filterBooks').fill(versions[0].split(' ')[1]);
    assert.equal(await $('.bookRow:visible').count(),1);
    await $('.bookRow:visible input').check();
    await $('#filterBooks').fill('');
    for(let n=0;n<3;n++)await $('.bookRow input:not(:checked)').first().check();
    await $('.bookRow input:not(:checked)').first().click();
    assert.equal(await $('.bookRow input:checked').count(),4);
    assert.match(await $('#bookAlert').innerText(),/最多选择 4 本/);
    await check('many books',320);
    await shot('shelf-multiple-320');
    await page.keyboard.press('Escape');
    assert.equal(await $('#bookSelection li').count(),4);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({browser:browser.version(),widths,keyboard:true,touch:true,
      fontScale:2,schemes:['light','dark'],extendedRules:first.game.pf.pin.extended_rules,
      extendedWorld:first.game.pf.pin.extended_world,
      checks:'setup, actor, evidence, same-name, legacy, checkpoint, reload, reveal, pause, end, classic, dynamic, local, private, aliases, peer advance, opt-in upgrade, upload, discard, preview, paging, shelf, classic and PF2e snapshots',errors}));
    await context.close();
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
"""


def _synthetic_book(folder):
    path = Path(folder) / "synthetic.json"
    rows = [dict(key=["河门"], aliases=["River Gate"], content="栈桥边停着三只小船。", sticky=2),
            dict(scope="character", actor="p1", constant=True, content="蓝色手帕是约好的信号。"),
            dict(scope="character", actor="p2", constant=True, content="密函在一名船夫手中。"),
            dict(scope="gm", constant=True, content="密函上的日期有误。")]
    path.write_text(json.dumps(dict(visibility="public", entries=rows)), encoding="utf-8")
    return str(path)


def _old_checkpoint(service):
    legacy = trpg.create(dict(mode="demo", gm="demo", title="合成旧战役", seats=[None, "demo"],
                              story="flood", rounds=2), {})
    legacy.pop("lore")
    legacy.update(version=2, **trpg.classic_pin(legacy))
    key = service.archive.create(legacy)
    service.change(dict(action="mark", id=key, rev=1, label="旧版开局"))


def main():
    parser = argparse.ArgumentParser(description="在独立回环端口验收跑团页面，不连接真实服务")
    parser.add_argument("--channel", default="msedge" if os.name == "nt" else "")
    parser.add_argument("--screenshots", type=Path, help="可选的新目录，仅保存临时演示画面")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=False)
    with (TemporaryDirectory() as folder,
          patch.dict(os.environ, AGENTBOARD_CLASSIC_LORE=_synthetic_book(folder)),
          offline_host(int(os.environ.get("PWG_PORT") or 0)) as (http, url)):
        service = http.workspace.campaigns["/api/campaign"]
        service.demo_delay = .065
        _old_checkpoint(service)
        worker = Thread(target=http.serve_forever, args=(.05,), daemon=True)
        worker.start()
        try:
            subprocess.run(["node", "-e", CHECK, url, args.channel, str(args.screenshots or "")],
                           check=True, timeout=120)
        except subprocess.CalledProcessError as error:
            raise SystemExit(error.returncode) from None
        finally:
            http.shutdown()
            worker.join(3)


if __name__ == "__main__":
    main()
