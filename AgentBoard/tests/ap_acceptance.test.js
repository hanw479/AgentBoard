'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Exercise the shipped handlers with no browser or npm dependencies. The
// Python fixture below adds real downloads, HTTP responses and keyboard input.
function workbench() {
  const nodes = new Map(), notices = [], requests = [];
  const noop = () => {};
  const node = key => {
    if (!nodes.has(key)) nodes.set(key, {
      dataset:{}, style:{setProperty:noop}, classList:{toggle:noop}, value:'',
      addEventListener:noop, setAttribute:noop, querySelector:node, replaceChildren:noop
    });
    return nodes.get(key);
  };
  const document = {
    body:node('body'), querySelector:node, querySelectorAll:() => [], addEventListener:noop
  };
  const ctx = vm.createContext({
    document, window:{addEventListener:noop}, location:{hash:''}, localStorage:{getItem:noop, setItem:noop},
    setTimeout:noop, clearTimeout:noop, setInterval:noop, URLSearchParams, queueMicrotask, tableInsights:{sync:noop},
    issue:message => notices.push(message),
    fetchPage:path => new Promise(resolve => requests.push({path, resolve}))
  });
  const run = code => vm.runInContext(code, ctx);
  const load = file => vm.runInContext(readFileSync(join(__dirname, '../web', file), 'utf8'), ctx, {filename:file});
  load('app.js');
  load('games.js');
  const clicks = [];
  document.addEventListener = (event, fn) => { if (event === 'click') clicks.push(fn); };
  load('bonds.js');
  run('agent="A"; topic=6; view="room"; api=fetchPage; notify=issue; ' +
      'state={agents:{A:{name:"同伴"},B:{name:"同伴"}},room:{id:6},' +
      'items:[{id:82,author:"A",body:"最新"}],bonds:{items:[],more:false},' +
      'table:{room:17,game:{minds:{}}}};' +
      'rendered={state,view,agent,chat,topic,blank}');
  return {run, node, requests, notices,
    click(button) {
      for (const fn of clicks) fn({target:{closest:selector => selector === 'button' ? button : null}});
    }};
}

test('curation requires distinct AI seats and a public result for the selected game', () => {
  const ui = workbench();
  const show = ui.run('bondsUI.gameButton');
  const renders = (game_type, status, seats, ledger) => {
    let buttons = 0;
    ui.node('#gameView').querySelector = s => s === '.gameFoot' ? {insertAdjacentHTML(){ buttons++; }} : null;
    const players = seats.map(agent => ({agent, name:'同伴'}));
    show({game_type,status,players,ledger}, 17);
    return buttons;
  };
  for (const game of ['wolf','millions','beacon']) {
    for (const seats of [[null,null],['A',null],['A','A',null],[true,true]]) {
      assert.equal(renders(game, 'ended', seats, [{}]), 0, game);
    }
    for (const status of ['playing','scoring']) assert.equal(renders(game, status, ['A','B'], [{}]), 0);
    assert.equal(renders(game, 'ended', ['A','B'], []), game === 'wolf' ? 1 : 0);
    assert.equal(renders(game, 'ended', ['A','B'], [{}]), 1);
  }
  assert.equal(ui.requests.length, 0);
});

test('returning to the very same table from a memory drops omniscience before the first request', async () => {
  const ui = workbench();
  ui.run('let cardSection="bonds"; view="card"; rendered.view=view; bondsUI.tab(); ' +
         'Object.assign(gameUI,{page:"room",room:17,lastRoom:17,god:true,channel:"all",roster:true});' +
         'select=(a,c,v)=>{view=v; gameState(state.agents)}');
  ui.click({dataset:{bondSource:'17',bondRound:'2',bondType:'beacon'}});
  assert.equal(ui.requests.length, 2);
  const [request, catalog] = ui.requests;
  assert.equal(catalog.path, 'game-catalog');
  const [path, query] = request.path.split('?');
  assert.equal(path, 'game');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(query)), {room:'17',god:'0'});
  assert.equal(ui.run('gameUI.channel'), 'public');
  assert.equal(ui.run('gameUI.roster'), false);
  assert.deepEqual(ui.notices, []);
  catalog.resolve({games:[]});
  request.resolve({room:17,game:{}});
});

test('a late curation preview cannot open a dialog for the next topic', async () => {
  const ui = workbench();
  const trigger = {dataset:{bondTopic:'6',bondLine:'82'}};
  ui.run('state.items[0].witnesses=["A","B"]; $("#bondDialog").showModal=()=>{throw Error("stale preview")}');
  ui.click(trigger);
  assert.equal(trigger.disabled, true);
  assert.equal(ui.requests.length, 1);
  ui.run('state.room={id:7}; topic=rendered.topic=7; state.items=[]');
  ui.requests[0].resolve({author:'A',origin:{topic:6,line:82},body:'旧话题',witnesses:['A','B'],records:[]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(trigger.disabled, false);
  assert.equal(ui.run('$("#bondDialog").innerHTML'), undefined);
  assert.deepEqual(ui.notices, []);
});

async function checkBrowser(browser, url, mobile) {
  const viewport = mobile ? {width:390,height:844} : {width:1440,height:900};
  const page = await browser.newPage({viewport, locale:'zh-CN', hasTouch:mobile, isMobile:mobile,
    reducedMotion:mobile ? 'reduce' : 'no-preference'});
  page.setDefaultTimeout(8000);
  const errors = [], writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', r => { if (!r.ok()) errors.push([r.url(),r.status()]); });
  await page.route('**/*', route => {
    const req = route.request();
    if (req.method() !== 'GET') writes.push(req.method());
    return req.method() === 'GET' && new URL(req.url()).origin === url ? route.continue() : route.abort();
  });
  const get = selector => page.locator(selector);
  const press = async selector => {
    const target = get(selector);
    await target.waitFor({state:'visible'});
    if (mobile) await target.tap();
    else await target.press('Enter');
  };
  const fits = async selector => {
    const clipped = await get(selector).evaluateAll(nodes => nodes
      .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 2)
      .map(n => n.id || n.className || n.tagName));
    assert.deepEqual(clipped, [], 'horizontal overflow at ' + viewport.width);
  };
  await page.goto(url, {waitUntil:'domcontentloaded'});
  const transcript = get('#stream .message .bubble');
  await transcript.last().waitFor();
  const lines = await transcript.allTextContents();
  assert.equal(lines.length, 3);
  assert.match(lines[0], /^航程记录开头.*记录末尾$/);
  await fits('html,body,#stream,.message,.bubble');
  const download = page.waitForEvent('download');
  await press('#export');
  const file = await download;
  const exported = JSON.parse(readFileSync(await file.path(), 'utf8'));
  assert.equal(exported.view, 'room');
  assert.deepEqual(exported.items.map(row => row.body), lines);
  assert.doesNotMatch(JSON.stringify(exported), /私记紫帆|靛青看法|4\.673821|4\.522761|motivation|impression|不得转存/);

  async function delayedPreview(open, leave) {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const match = req => req.url().includes('/api/bonds?') && req.url().includes('line=');
    await page.route('**/api/bonds?*', async route => {
      const response = await route.fetch();
      await gate;
      await route.fulfill({response});
    }, {times:1});
    const [request] = await Promise.all([page.waitForRequest(match), open()]);
    try {
      await leave();
    } finally {
      release();
    }
    return (await request.response()).json();
  }

  // The owner sees only the selected direction. An old response for A must
  // not replace B's unsaved text, even if both observations use the same line.
  await press('#stream .message:last-of-type [data-bond-line]');
  await get('#bondKind').selectOption('impression');
  const owner = get('#bondOwner'), body = get('#bondBody');
  const b = await owner.inputValue(), a = await get('#bondAbout').inputValue();
  assert.notEqual(a, b);
  assert.equal(await body.inputValue(), '');
  const draft = '仅给乙保留的草稿';
  await body.fill(draft);
  const late = await delayedPreview(() => owner.selectOption(a), async () => {
    assert.ok(await body.isDisabled());
    assert.equal(await body.inputValue(), '');
    await owner.selectOption(b);
  });
  assert.match(JSON.stringify(late.records), /仅甲看到的靛青看法/);
  assert.equal(await owner.inputValue(), b);
  assert.equal(await body.inputValue(), draft);
  await press('#bondDialog .cardActions [data-bond-close]');

  // A pending preview also loses its authority when the user leaves the room.
  await delayedPreview(() => press('#stream .message:first-of-type [data-bond-line]'), async () => {
    await press('nav [data-view=card]');
    await get('button[data-section=bonds]').waitFor();
  });
  await press('button[data-section=bonds]');
  await get('#bondList [data-bond-edit]').waitFor();
  assert.equal(await get('dialog[open]').count(), 0);
  await fits('html,body,.bondBook,.bondRow,.bondTools');
  const edit = '#bondList [data-bond-edit]';
  await press(edit);
  await get('#bondDialog[open]').waitFor();
  assert.match(await get('#bondBody').inputValue(), /^仅甲看到的靛青看法/);
  await fits('#bondDialog, #bondDialog form, #bondDialog textarea, #bondDialog .cardActions');
  if (mobile) {
    assert.ok(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches));
    await press('#bondDialog .cardActions [data-bond-close]');
  } else {
    await get('#bondDialog .bar button:focus').waitFor();
    await page.keyboard.press('Tab');
    await get('#bondBody:focus').waitFor();
    await page.keyboard.press('Escape');
    await get(edit + ':focus').waitFor();
  }
  await get('#bondDialog').waitFor({state:'hidden'});

  // Prove the privileged view actually loaded before returning via the same
  // table's saved memory. A default-off check alone misses a cached god view.
  await press('nav [data-view=games]');
  await press('button[data-game=open][data-id="1"]');
  await get('.beaconRoom').waitFor();
  if (mobile) await press('.beaconRoom [data-game=seats]');
  const privileged = page.waitForResponse(r => r.url().includes('/api/game?') && r.url().includes('god=1'));
  if (mobile) await press('#godMobile');
  else await get('#godView').press('Space');
  const full = await (await privileged).json();
  assert.equal(full.room, 1);
  assert.match(JSON.stringify(full.game.minds), /不得转存/);
  if (mobile) await press('.beaconRoom [data-game=seats]');
  await press('[data-channel=all]');
  await get('#wolfChat').getByText(/你已选择供能/).first().waitFor();
  await press('nav [data-view=card]');
  await get('#bondList [data-bond-source="1"]').waitFor();
  const gameRequest = page.waitForResponse(r => r.url().includes('/api/game?'));
  await press('#bondList [data-bond-source="1"]');
  const response = await gameRequest;
  assert.equal(new URL(response.url()).searchParams.get('god'), '0');
  const visible = await response.json();
  assert.equal(visible.room, 1);
  assert.ok(!Object.hasOwn(visible.game, 'minds'));
  await get('.beaconRoom #wolfChat').waitFor();
  assert.equal(await get('#godView:checked,#godMobile:checked,[data-channel=all]').count(), 0);
  assert.doesNotMatch(await get('#wolfChat').innerText(), /你已选择供能|靛青看法|私记紫帆/);
  await fits('html,body,.beaconRoom,.gameCenter,#wolfChat');
  assert.deepEqual(errors, []);
  assert.deepEqual(writes, []);
  await page.close();
}

async function raceTabs(browser, url) {
  // Both pages reach the real confirmation screen before either POST is released.
  const context = await browser.newContext({locale:'zh-CN', viewport:{width:1440,height:900}});
  context.setDefaultTimeout(10000);
  const errors = [], pending = [];
  const isDeal = req => req.url() === url + '/api/game' && req.method() === 'POST' &&
    req.postDataJSON().action === 'new';
  try {
    await context.route('**/*', async route => {
      const req = route.request();
      if (new URL(req.url()).origin !== url) {
        errors.push('unexpected origin');
        return route.abort();
      }
      if (!isDeal(req)) return route.continue();
      pending.push(route);
      if (pending.length === 2) return Promise.all(pending.map(r => r.continue()));
      if (pending.length > 2) return route.abort();
    });
    const tabs = [await context.newPage(), await context.newPage()];
    const create = page => page.locator('[data-game="create"]');
    for (const [index, page] of tabs.entries()) {
      page.on('pageerror', error => errors.push(error.message));
      page.on('response', r => { if (!r.ok() && !isDeal(r.request())) errors.push(r.status()); });
      await page.goto(url);
      await page.getByRole('button', {name:'散场之后', exact:true}).press('Enter');
      await page.locator('[data-ap-key="tab-invites"]').press('Enter');
      const op = index ? 'prefill' : 'accept';
      await page.locator('.ap-invite [data-ap-key^="' + op + '-"]').press('Enter');
      await page.locator('#inviteGame').waitFor();
      assert.equal(await page.locator('#inviteGame').inputValue(), 'beacon');
      const seats = page.locator('select[data-seat]');
      assert.deepEqual(await seats.evaluateAll(nodes => nodes.map(s => s.value)), ['', 'member:Alpha', 'member:Beta']);
      await seats.last().selectOption('empty');
      assert.ok(await create(page).isDisabled());
      assert.match(await page.locator('#seatStatus').innerText(), /还缺 1 位玩家/);
      await seats.last().selectOption('member:Gamma');
      assert.ok(await create(page).isEnabled());
      assert.doesNotMatch(await page.locator('.gameSetup').innerText(), /供能 \d+\/|不得转存|靛青看法|私记紫帆/);
    }
    const readTable = async () => (await context.request.get(url + '/api/game')).json();
    const before = await readTable();
    assert.equal(before.rooms.length, 3);
    assert.equal(pending.length, 0);
    const responses = await Promise.all(tabs.map(async page => {
      const received = page.waitForResponse(res => isDeal(res.request()));
      await create(page).press('Enter');
      return received;
    }));
    assert.equal(pending.length, 2);
    const [a, b] = responses.map(r => r.request().postDataJSON());
    assert.ok(a.request_id && b.request_id && a.request_id !== b.request_id);
    assert.ok(a.invite.id && a.invite.rev);
    assert.deepEqual(a.invite, b.invite);
    for (const command of [a, b]) {
      assert.equal(command.current, before.current);
      assert.deepEqual(command.seats, [null, {agent:'Alpha'}, {agent:'Gamma'}]);
      assert.doesNotMatch(JSON.stringify(command), /Beta|不得转存|校光|靛青看法|私记紫帆/);
    }
    assert.deepEqual(responses.map(r => r.status()).sort(), [200, 400]);
    const winner = responses.findIndex(r => r.ok());
    const created = await responses[winner].json();
    const denied = await responses[1 - winner].json();
    assert.ok(denied.error);
    assert.doesNotMatch(JSON.stringify(denied), /Traceback|sqlite|不得转存|靛青看法|私记紫帆/);
    await tabs[1 - winner].locator('#toast').filter({hasText:denied.error}).waitFor();
    await tabs[winner].locator('.beaconRoom .gameTop').waitFor();
    await Promise.all(tabs.map(page => page.reload()));
    await Promise.all(tabs.map(page => page.locator('#status.ok').waitFor({state:'attached'})));
    const fresh = await readTable();
    assert.equal(fresh.rooms.length, before.rooms.length + 1);
    assert.equal(fresh.current, created.room);
    assert.deepEqual(fresh.game.ledger, []);
    assert.equal(fresh.game.round, 1);
    assert.deepEqual(fresh.game.players.map(p => p.agent), [null, 'Alpha', 'Gamma']);
    assert.equal(pending.length, 2);
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

if (process.argv[2] === '--offline-browser') {
  test('S6: export, focus, slow previews, same-table replay and competing tabs', {timeout:120000}, async () => {
    const {chromium} = require('playwright');
    const url = process.argv[3];
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
    const browser = await chromium.launch({headless:true, executablePath:process.env.AGENTBOARD_TEST_BROWSER || undefined});
    try {
      for (const mobile of [false, true]) await checkBrowser(browser, url, mobile);
      await raceTabs(browser, url);
    } finally {
      await browser.close();
    }
  });
}
