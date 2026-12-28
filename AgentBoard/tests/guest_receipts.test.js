'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const script = new vm.Script(readFileSync(join(__dirname, '../web/player.js'), 'utf8'),
  {filename: 'web/player.js'});
const noop = () => {};
const flush = () => new Promise(resolve => setImmediate(resolve));

function seat({room = 7, draftId = 'first', rev = 4, active = true, port = false} = {}) {
  const action = port
    ? {op: 'negotiate', title: '公开谈判', options: {stay: '留场', withdraw: '退席并取回报价'}}
    : {op: 'talk', title: '发言', options: {say: '发送', skip: '跳过'}};
  return {
    room, draftId, name: '甲', version: [room, 1, rev, 3, 3].join(':'),
    game: {
      game_type: port ? 'millions' : 'wolf', rev, me: 1, day: 1, round: 1,
      players: ['甲', '乙', '丙'].map((name, i) => ({id: i + 1, name, alive: true, cash: 6})),
      logs: [{ch: 'public', text: '本局开始'}],
      action: active ? {...action, id: 1, speech: true, turn_key: 'turn-1'} : null
    }
  };
}

// Only the DOM used by the two action forms. Replacing #app detaches old controls.
function documentStub() {
  const nodes = new Map();
  function add(selector, props = {}) {
    const node = {value: '', disabled: false, ...props};
    nodes.set(selector, node);
    return node;
  }
  const find = selector => nodes.get(selector) || null;
  for (const id of ['network', 'brand', 'notice', 'mind', 'mind-done', 'mind-cancel', 'mind-reset'])
    add('#' + id);
  add('meta[name="theme-color"]');
  add('#mind-fields', {replaceChildren: noop});
  const app = add('#app', {querySelector: find});
  const dynamic = ['#join', '#list', '#act', '#act select', '#act textarea', '#picker',
    '#edit-mind', '#mind-label', 'form button.primary'];
  let markup;
  Object.defineProperty(app, 'innerHTML', {
    get() { return markup; },
    set(html) {
      markup = html;
      for (const key of dynamic) nodes.delete(key);
      if (html.includes('id="join"')) add('#join');
      if (html.includes('id="list"')) add('#list', {scrollHeight: 1, clientHeight: 1, scrollTop: 0});
      if (!html.includes('id="act"')) return;
      const submit = add('form button.primary');
      const elements = [submit, add('#edit-mind')];
      add('#mind-label');
      if (html.includes('<select')) elements.push(add('#act select'));
      if (html.includes('<textarea')) elements.push(add('#act textarea'));
      if (html.includes('id="picker"')) add('#picker', {querySelectorAll: () => []});
      add('#act', {elements, setAttribute: noop,
        querySelector: s => s === '.primary' ? submit : find('#act ' + s)});
    }
  });
  return {body: {}, querySelector: find, addEventListener: noop};
}

// All timeouts are virtual. Fetches settle only when the test supplies a response,
// even after abort(), so an old poll can finish after its replacement.
function browser(tab = {storage: new Map([['seat', 'test-seat']]), nonce: 0}) {
  const document = documentStub(), el = document.querySelector;
  const timers = new Map(), queue = [];
  let now = 0, timerId = 0;
  function fetch(path, options) {
    return new Promise((resolve, reject) => queue.push({
      path, body: JSON.parse(options.body), headers: options.headers, signal: options.signal,
      reply(value, status = 200) {
        resolve({ok: status === 200, status, headers: {get: () => 'application/json'}, json: async () => value});
        return flush();
      },
      lose() { reject(new TypeError('lost response')); return flush(); }
    }));
  }
  script.runInNewContext({
    document, window: {addEventListener: noop}, location: {protocol: 'http:', hash: tab.hash || ''},
    history: {get state() {return tab.state;}, replaceState(value) {tab.state = value;}},
    sessionStorage: {
      getItem: key => tab.storage.get(key) ?? null, setItem: (key, value) => tab.storage.set(key, value),
      removeItem: key => tab.storage.delete(key)
    },
    crypto: {getRandomValues: array => array.fill(++tab.nonce)}, performance: {now: () => now},
    setTimeout(fn, delay) { timers.set(++timerId, {fn, at: now + delay}); return timerId; },
    clearTimeout: id => timers.delete(id), fetch, AbortController
  });
  function take(path) {
    const request = queue.shift();
    assert.equal(request?.path, path, 'expected immediate ' + path);
    return request;
  }
  async function next(path) {
    for (let i = 0; !queue.length && timers.size && i < 10; i++) {
      const [id, timer] = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      timers.delete(id);
      now = timer.at;
      timer.fn();
      await flush();
    }
    return take(path);
  }
  function submit(text) {
    if (text !== undefined) {
      const msg = el('#act textarea');
      msg.value = text;
      msg.oninput();
    }
    el('#act').onsubmit({preventDefault: noop});
  }
  return {el, tab, queue, take, next, submit};
}

async function playing(snapshot = seat(), tab) {
  const page = browser(tab);
  await page.take('/poll').reply(snapshot);
  assert.ok(page.el('#act')?.onsubmit, 'seat has a working action form');
  return page;
}

function checkNow(page) {
  const poll = page.take('/poll');
  assert.equal(poll.body.wait, false);
  assert.equal(poll.body.after, 0);
  assert.equal(poll.body.version, undefined);
  assert.equal(poll.headers['X-Seat'], 'test-seat');
  assert.ok(page.el('#act').elements.every(field => field.disabled));
  return poll;
}

async function loseThree(page) {
  page.submit('第一稿');
  const first = page.take('/move');
  assert.match(first.body.moveId, /^[0-9a-f]{32}$/);
  await first.lose();
  for (let i = 0; i < 2; i++) {
    const retry = await page.next('/move');
    assert.deepEqual(retry.body, first.body);
    await retry.lose();
  }
  // No clock advance here. The full poll must start before a regular poll/backoff.
  return {body: first.body, poll: checkNow(page)};
}

test('a late move 401 keeps a valid session in the next game’s waiting area', async () => {
  const page = await playing();
  page.submit('旧局');
  await page.take('/move').reply({error: '请重新加入'}, 401);
  const check = checkNow(page);
  await check.reply({game: null, name: '甲', room: 0, draftId: '', waitingPhase: 'playing',
    liveCount: 3, version: '0:0:playing:3:3'});
  assert.match(page.el('#app').innerHTML, /已进入等候区/);
  assert.equal(page.tab.storage.has('wolf-seat-draft'), false);
  const poll = await page.next('/poll');
  assert.equal(poll.body.wait, true);
  assert.equal(poll.headers['X-Seat'], 'test-seat');
  await poll.reply(seat({room: 8, draftId: 'second'}));
  assert.equal(page.el('#act textarea').value, '');
});

test('a move 401 followed by the same seat preserves the draft and retry ID', async () => {
  const page = await playing();
  page.submit('保留本轮');
  const original = page.take('/move');
  await original.reply({error: '请重新加入'}, 401);
  await checkNow(page).reply(seat());
  assert.equal(page.el('#act textarea').value, original.body.text);
  assert.ok(page.el('#act').elements.every(field => !field.disabled));
  page.submit();
  assert.equal(page.take('/move').body.moveId, original.body.moveId);
});

test('a revoked session exits and clears the draft only after the poll also returns 401', async () => {
  const page = await playing();
  page.submit('不应保留');
  await page.take('/move').reply({error: '未授权'}, 401);
  await checkNow(page).reply({error: '席位已撤销'}, 401);
  assert.equal(page.el('#act'), null);
  assert.match(page.el('#app').innerHTML, /需要邀请/);
  assert.equal(page.tab.storage.has('wolf-seat-draft'), false);
  assert.equal(page.queue.length, 0);
});

test('lost receipts reuse the move ID across retries and reloads until the command changes', async () => {
  const page = await playing();
  const {body, poll} = await loseThree(page);
  page.submit();
  assert.equal(page.queue.length, 0, 'cannot resubmit during reconciliation');
  await poll.reply(seat());
  assert.equal(page.el('#act textarea').value, '第一稿');
  assert.ok(page.el('#act').elements.every(field => !field.disabled));
  const reloaded = await playing(seat(), page.tab);
  reloaded.submit();
  const retry = reloaded.take('/move');
  assert.equal(retry.body.text, body.text);
  assert.equal(retry.body.moveId, body.moveId);
  await retry.reply({error: '未受理'}, 400);
  await checkNow(reloaded).reply(seat());
  reloaded.submit('第二稿');
  const changed = reloaded.take('/move');
  assert.equal(changed.body.text, '第二稿');
  assert.match(changed.body.moveId, /^[0-9a-f]{32}$/);
  assert.notEqual(changed.body.moveId, body.moveId);
});

test('a confirmed poll after lost receipts clears the action and resumes polling', async () => {
  const page = await playing();
  const {body, poll} = await loseThree(page);
  await poll.reply({...seat({rev: 5, active: false}), confirmed: body.moveId});
  assert.equal(page.el('#act'), null);
  assert.equal(page.tab.storage.has('wolf-seat-draft'), false);
  assert.equal((await page.next('/poll')).body.wait, true);
});

test('two failed checks unlock the draft for a safe manual retry', async () => {
  const page = await playing();
  const {body, poll} = await loseThree(page);
  await poll.lose();
  assert.ok(page.el('#act').elements.every(field => field.disabled));
  const retryCheck = await page.next('/poll');
  assert.equal(retryCheck.body.wait, false);
  await retryCheck.lose();
  assert.ok(page.el('#act').elements.every(field => !field.disabled));
  assert.equal(page.el('#act textarea').value, body.text);
  page.submit();
  assert.equal(page.take('/move').body.moveId, body.moveId);
});

test('an aborted check that returns 401 late cannot discard the next game’s draft', async () => {
  const page = await playing();
  const {poll} = await loseThree(page);
  page.el('#network').onclick();
  assert.equal(poll.signal.aborted, true);
  await checkNow(page).reply(seat({room: 8, draftId: 'second'}));
  const msg = page.el('#act textarea');
  assert.equal(msg.value, '');
  msg.value = '下一局';
  msg.oninput();
  await poll.reply({error: '旧回复'}, 401);
  assert.equal(page.el('#act textarea').value, '下一局');
  page.submit();
  assert.equal(page.take('/move').body.room, 8);
});

test('a different deal cannot inherit the pending action even for the same seat, room and turn', async () => {
  const page = await playing();
  const {body, poll} = await loseThree(page);
  await poll.reply(seat({draftId: 'second'}));
  assert.equal(page.el('#act textarea').value, '');
  assert.ok(page.el('#act').elements.every(field => !field.disabled));
  page.submit(body.text);
  const fresh = page.take('/move');
  assert.notEqual(fresh.body.moveId, body.moveId);
});

for (const port of [false, true]) {
  test((port ? 'millions' : 'wolf') + ' accepts a move once and ignores a superseded poll', async () => {
    const page = await playing(seat({port}));
    const old = await page.next('/poll');
    if (port) {
      const button = {dataset: {field: 'mode'}, value: 'stay'};
      page.el('#picker').onclick({target: {closest: () => button}});
    }
    page.submit('行动');
    const move = page.take('/move');
    assert.equal(move.body.choice, port ? 'stay' : 'say');
    assert.equal(old.signal.aborted, true);
    page.submit();
    assert.equal(page.queue.length, 0);
    await move.reply({...seat({port, rev: 5, active: false}), confirmed: move.body.moveId});
    await old.reply(seat({port}));
    assert.equal(page.el('#act'), null);
    assert.equal(page.tab.storage.has('wolf-seat-draft'), false);
    assert.equal(page.queue.length, 0);
    const poll = await page.next('/poll');
    assert.equal(poll.body.wait, true);
    assert.equal(poll.body.version, '7:1:5:3:3');
  });
}

test('refresh during a lost reclaim reply reuses the join receipt and clears it on success', async () => {
  const tab={storage:new Map(),nonce:0,hash:'#back-'+'a'.repeat(43)};
  function requestReclaim(){
    const page=browser(tab);
    page.el('#join').onsubmit({preventDefault:noop,target:{elements:{}}});
    return page.take('/join');
  }
  const issued=requestReclaim();
  assert.match(issued.body.joinId,/^[0-9a-f]{48}$/);
  const retry=requestReclaim();
  assert.equal(issued.body.joinId,retry.body.joinId);
  assert.ok(!JSON.stringify(tab.state).includes('a'.repeat(43)));
  await retry.reply({...seat(),session:'rejoined'});
  assert.equal(tab.state,null);
  assert.equal(tab.storage.get('seat'),'rejoined');
  assert.notEqual(requestReclaim().body.joinId,issued.body.joinId);
});
