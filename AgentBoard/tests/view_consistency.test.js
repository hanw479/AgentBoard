"use strict";

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../web/app.js'), 'utf8');
const first = 'Alpha', second = 'Beta';
const message = {role: 'user', body: '测试消息', ts: '2026-01-01 00:00:00'};

function snapshot(view, id = 1, count = 1) {
  const person = {model: 'test', steps: 1, timeout: 1, task_tools: [], enabled: true};
  const data = {agents: {[first]: person, [second]: person}, chats: [], running: {}, items: []};
  if (view === 'card') {
    data.items = [{body: '私人笔记'}];
    data.card = {name: '测试角色'};
    data.checkpoint = {progress: '私人断点'};
  } else if (view === 'room') {
    data.room = data.latest = {id, title: '话题' + id, status: 'ended', count};
    data.topics = [data.room];
    data.items = Array.from({length: count}, (_, i) => ({...message, id: i + 1, topic: id}));
  } else if (view === 'chat') {
    data.chats = [{id, title: '私聊' + id}];
    data.items = [{...message, chat: id}];
  }
  return data;
}

// Run the real app script. Drive the polling clock and complete fetches in any order.
function browser() {
  const nodes = new Map(), requests = [], downloads = [];
  const noop = () => {};
  let tick;
  function element(selector) {
    if (selector.startsWith('#partial') || selector === '#pick') return null;
    if (!nodes.has(selector)) nodes.set(selector, {
      value: '', dataset: {}, firstChild: {}, style: {setProperty: noop},
      classList: {add: noop, remove: noop, toggle: noop},
      scrollTop: 0, scrollHeight: 20, clientHeight: 20, replaceChildren: noop
    });
    return nodes.get(selector);
  }
  function fetch(path) {
    return new Promise(resolve => requests.push({
      url: new URL(path, 'http://mock.invalid'),
      reply(data, ok = true) {
        resolve({ok, json: async () => data});
        return new Promise(done => setImmediate(done));
      }
    }));
  }
  const gameEl = element('#gameView');
  const app = {
    document: {
      body: element('body'), addEventListener: noop, querySelector: element, querySelectorAll: () => [],
      createElement: tag => {
        assert.equal(tag, 'a');
        return {click() { downloads.push({file: this.download, blob: this.href}); }};
      }
    },
    window: {addEventListener: noop}, location: {hash: '', pathname: '/'}, history: {replaceState: noop},
    localStorage: {getItem: noop, setItem: noop}, setTimeout: noop, clearTimeout: noop,
    setInterval(fn, ms) { assert.equal(ms, 900); tick = fn; },
    fetch, URLSearchParams, Blob, URL: {createObjectURL: blob => blob, revokeObjectURL: noop},
    syncActivity: noop, renderCard: noop, gameEl, gameUI: {}, wolfCast: {sync: noop},
    gameState: () => fetch('/api/game').then(r => r.json()),
    renderGames() { gameEl.firstElementChild = {}; }, updateNetworkTimes: noop
  };
  vm.runInNewContext(source, app, {filename: 'web/app.js'});
  return {app, element, requests, downloads, tick, run:code=>vm.runInNewContext(code,app), exportFile: () => element('#export').onclick()};
}

for (const view of ['room', 'chat', 'card', 'board', 'tasks', 'games']) {
  test(view + ' slow refresh survives multiple polling intervals', async () => {
    const {app, requests, tick, element} = browser();
    app.select(first, 1, view);
    tick(); tick();
    assert.equal(requests.length, 1);
    await requests[0].reply(snapshot(view));
    if (view === 'games') {
      assert.equal(requests[1].url.pathname, '/api/game');
      tick(); tick();
      assert.equal(requests.length, 2);
      await requests[1].reply({online: {}});
      assert.ok(app.gameEl.firstElementChild);
    } else {
      assert.ok(element('#heading').textContent);
    }
    assert.equal(element('#status span').textContent, '本地已连接');
    tick();
    assert.equal(requests.length, view === 'games' ? 3 : 2);
  });
}

test('switches and forced refreshes preempt slow requests without releasing a newer request', async () => {
  const {app, requests, tick, element} = browser();
  app.select(first, 1, 'card');
  app.select(first, 1, 'room');
  assert.equal(requests.length, 2);
  await requests[0].reply(snapshot('card'));
  tick();
  assert.equal(requests.length, 2);
  app.refresh(true);
  assert.equal(requests.length, 3);
  await requests[2].reply(snapshot('room', 2));
  await requests[1].reply(snapshot('room', 1));
  assert.equal(element('#heading').textContent, '话题2');
});

test('failed refresh releases the next poll', async () => {
  const {app, requests, tick, element} = browser();
  app.select(first, 1, 'chat');
  await requests[0].reply({error: '测试失败'}, false);
  tick();
  await requests[1].reply(snapshot('chat'));
  assert.equal(element('#heading').textContent, '私聊1');
});

for (const [change, from, navigate] of [
  ['view', 'card', app => app.select(first, 1, 'room')],
  ['agent', 'card', app => app.select(second, 1, 'card')],
  ['chat', 'chat', app => app.select(first, 2, 'chat')],
  ['topic', 'room', app => app.switchTopic(2)]
]) {
  test('blocks stale export when changing ' + change + ', including a failed load', async () => {
    const {app, requests, exportFile, downloads, element} = browser();
    app.select(first, 1, from);
    const data = snapshot(from);
    await requests[0].reply(data);
    await exportFile();
    assert.equal(downloads.length, 1);
    const expected = {view: from, agent: first, items: data.items};
    if (from === 'card') Object.assign(expected, {card: data.card, checkpoint: data.checkpoint});
    assert.deepEqual(JSON.parse(await downloads[0].blob.text()), expected);
    navigate(app);
    assert.equal(element('#export').hidden, true);
    // Even a delayed click or another control redisplaying the button must be safe.
    element('#export').hidden = false;
    await exportFile();
    await requests[1].reply({error: '测试失败'}, false);
    await exportFile();
    assert.equal(downloads.length, 1);
  });
}

test('the first page must finish rendering before export', async () => {
  const {app, requests, exportFile, downloads} = browser();
  await exportFile();
  app.select(first, 0, 'room');
  await exportFile();
  assert.equal(downloads.length, 0);
  await requests[0].reply(snapshot('room', 42));
  await exportFile();
  assert.equal(downloads.length, 1);
});

test('refuses to export the latest topic in place of a missing selected topic', async () => {
  const {app, requests, exportFile, downloads} = browser();
  app.switchTopic(42);
  await requests[0].reply(snapshot('room', 43));
  await exportFile();
  assert.equal(downloads.length, 0);
});

test('switching topics prevents sends and controls from reaching the previous roster', async () => {
  const {app, requests, element} = browser();
  app.select(first, 0, 'room');
  await requests[0].reply(snapshot('room', 1));
  app.switchTopic(2);
  assert.equal(element('#send').disabled, true);
  app.roomAction('send', '只发给群二');
  app.roomAction('stop');
  assert.equal(requests.length, 2);
  await requests[1].reply({error: '加载失败'}, false);
  app.roomAction('send', '也不能误投');
  assert.equal(requests.length, 2);
});

test('a poll never moves the current draft into another tab’s new room', async () => {
  const {app, requests, element, tick} = browser();
  app.select(first, 0, 'room');
  await requests[0].reply(snapshot('room', 7));
  element('#prompt').value = '给旧群的草稿';
  tick();
  assert.equal(requests[1].url.searchParams.get('chat'), '7');
  const another = snapshot('room', 8);
  another.latest.status = 'active';
  await requests[1].reply({...snapshot('room', 7), latest: another.latest});
  assert.equal(element('#bottom').hidden, true);
  app.roomAction('send', element('#prompt').value);
  assert.equal(requests.length, 2);
  app.switchTopic(0, true);
  element('#prompt').value = '给新群的草稿';
  await requests[2].reply(another);
  assert.equal(element('#prompt').value, '给新群的草稿');
  assert.equal(element('#send').disabled, true);
  assert.equal(element('#fresh').hidden, false);
  app.roomAction('send', element('#prompt').value);
  assert.equal(requests.length, 3);
  element('#fresh').onclick();
  await requests[3].reply(snapshot('room', 8));
  assert.equal(element('#prompt').value, '');
  app.switchTopic(0, true);
  assert.equal(element('#prompt').value, '给新群的草稿');
});

test('a failed render cannot expose the unrendered state', async () => {
  const {app, requests, exportFile, downloads} = browser();
  app.renderCard = () => { throw Error('测试渲染失败'); };
  app.select(first, 1, 'card');
  await requests[0].reply(snapshot('card'));
  await exportFile();
  assert.equal(downloads.length, 0);
});

test('full history export retains the original room and owner when switching to another card', async () => {
  const {app, requests, downloads, exportFile} = browser();
  app.select(first, 0, 'room');
  await requests[0].reply({...snapshot('room', 42, 80), more: true});
  const exporting = exportFile();
  const query = requests[1].url.searchParams;
  assert.equal(query.get('chat'), '42');
  assert.equal(query.get('view'), 'room');
  assert.equal(query.get('agent'), first);
  assert.ok(Number(query.get('take')) > 80);
  app.select(second, 1, 'card');
  await requests[2].reply(snapshot('card'));
  const full = snapshot('room', 42, 81);
  await requests[1].reply(full);
  await exporting;
  assert.equal(downloads.length, 1);
  assert.match(downloads[0].file, /^Alpha-room-\d+\.json$/);
  assert.deepEqual(JSON.parse(await downloads[0].blob.text()), {view: 'room', agent: first, items: full.items});
});

test('refuses a fallback to a different topic in the full history response', async () => {
  const {app, requests, downloads, exportFile} = browser();
  app.select(first, 0, 'room');
  await requests[0].reply({...snapshot('room', 42, 80), more: true});
  const exporting = exportFile();
  await requests[1].reply(snapshot('room', 43));
  await exporting;
  assert.equal(downloads.length, 0);
});

test('first load accepts the host-selected ID and pins later refreshes to it', async () => {
  const {requests, tick} = browser();
  tick();
  assert.equal(requests[0].url.searchParams.has('agent'), false);
  const initial = snapshot('room');
  const profile = initial.agents[first];
  initial.agents = {paused: {...profile, enabled: false}, other: profile, '自定义': profile};
  initial.agent = '自定义';
  initial.room.members = ['自定义', 'other'];
  await requests[0].reply(initial);
  tick();
  assert.equal(requests[1].url.searchParams.get('agent'), '自定义');
});

test('a member called group cannot share drafts or retry identifiers with a topic', async () => {
  const {app, element, requests, run} = browser();
  const prompt = element('#prompt');
  const visit = async view => {
    const data = snapshot(view, 1);
    data.agents.group = data.agents[first];
    app.select('group', 1, view);
    await requests.at(-1).reply(data);
  };
  await visit('chat');
  prompt.value = '私人草稿';
  run('failedSends.set(fieldKey(), {text:"私人草稿", request_id:"private"})');
  await visit('room');
  assert.equal(prompt.value, '');
  assert.equal(run('failedSends.has(fieldKey())'), false);
  prompt.value = '发到话题';
  await visit('chat');
  assert.equal(prompt.value, '私人草稿');
  assert.equal(run('failedSends.get(fieldKey()).request_id'), 'private');
  await visit('room');
  assert.equal(prompt.value, '发到话题');
  assert.ok(requests.every(request => request.url.pathname === '/api/state'));
});

test('only own properties of the running map indicate active replies', async () => {
  for (const id of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
    const {app, element, requests, tick} = browser();
    const data = snapshot('chat');
    data.agents = {[id]: data.agents[first]};
    app.select(id, 1, 'chat');
    await requests[0].reply(data);
    assert.equal(element('#send').disabled, false, id);
    assert.doesNotMatch(element('#agents').innerHTML, /回复中/);
    tick();
    await requests[1].reply({...data, running: {[id]: {chat: 2, step: 1}}});
    assert.equal(element('#send').disabled, true, id);
    assert.match(element('#agents').innerHTML, /回复中/);
  }
});
