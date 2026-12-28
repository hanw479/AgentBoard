'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const scripts = ['games', 'millions', 'beacon'].map(file => new vm.Script(
  readFileSync(join(__dirname, '../web/' + file + '.js'), 'utf8'), {filename: 'web/' + file + '.js'}));
const noop = () => {};
const tick = () => new Promise(resolve => setImmediate(resolve));
function table(room = 11, type = 'millions', status = 'playing', rev = 1) {
  const players = ['甲', '乙', '丙'].map((name, i) => ({id: i + 1, name, alive: true, cash: 6}));
  return {room, current: room, online: {members: []}, game: {
    game_type: type, rev, status, me: 1, round: 1, rounds: 6, leader: 1, day: 1,
    players, counts: {}, roles: {领航: '独自受聘有额外奖励'}, ledger: [], logs: [],
    contract: {name: '雾港', pool: 9, bonus: '领航'}, result: status === 'playing' ? '' : '已结算',
    action: type === 'millions' && status === 'playing' ? {op: 'seal', turn_key: 'turn-1',
      title: '密封申报', options: {'领航:0': '零', '领航:1': '一', '领航:2': '二'}} : null
  }};
}

// A failed app.refresh() resolves without replacing state.table. Only a fresh server
// snapshot, never a redraw from cached state, should unlock a pending action.
function host(initial = table(), storage = new Map()) {
  const nodes = new Map(), events = {}, posts = [], reads = [], queue = [], notices = [];
  function $(key) {
    if (key === '#playMove' && !nodes.get('#gameView')?.innerHTML?.includes('id="playMove"')) return null;
    if (!nodes.has(key)) nodes.set(key, {
      dataset: {}, classList: {add: noop, remove: noop}, scrollTop: 0, scrollHeight: 50, clientHeight: 50,
      addEventListener(type, fn) { (events[type] ??= []).push(fn); },
      querySelector: $, focus: noop, replaceChildren() { this.innerHTML = ''; },
      showModal() { this.open = true; }, close() { this.open = false; }
    });
    return nodes.get(key);
  }
  const state = {table: initial};
  const ctx = vm.createContext({
    $, state, stamp: 'initial', agent: 'mock', URLSearchParams, esc: String, icon: () => '', when: () => '',
    syncOnlineMembers: noop, guestPresence: () => '', networkSummary: () => '网络测试', notify: m => notices.push(m),
    tableInsights: {sync: noop, controls: () => ''},
    sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)},
    async api(path, body) {
      if (path==='game-catalog') return {games:[]};
      if (!body) { reads.push(new URLSearchParams(path.split('?')[1])); return state.table; }
      posts.push(body);
      return {room: body.room};
    },
    refresh: () => new Promise(resolve => queue.push(next => { if (next) show(next); resolve(); }))
  });
  for (const script of scripts) script.runInContext(ctx);
  const ui = vm.runInContext('gameUI', ctx);
  function show(next) { state.table = next; ctx.renderGames(); }
  function click(action) {
    const button = {dataset: {game: action}};
    for (const fn of events.click) fn({target: {closest: selector => selector === 'button' ? button : null}});
  }
  function select(field, value) {
    const button = {dataset: {bidField: field, value}};
    $('.portOptions').onclick({target: {closest: () => button}});
  }
  show(initial);
  return {ctx, ui, $, posts, reads, notices, show, click, select, storage, queue};
}

test('a recovered route stops asking for new links after all active seats return',()=>{
  const v=table(91,'wolf');
  v.game.players[1].peer='friend';
  v.online={phase:'ready',reconnect:true,members:[{seat:2,live:false}],network:{pendingSeats:[2]}};
  const h=host(v);
  assert.match(h.$('#gameView').innerHTML,/发送新链接|专属重连/);
  v.online.members[0].live=true;
  v.online.network.pendingSeats=[];
  h.show(v);
  assert.doesNotMatch(h.$('#gameView').innerHTML,/发送新链接|专属重连/);
  v.online.members[0].live=false;
  v.game.players[1].alive=false;
  h.show(v);
  assert.doesNotMatch(h.$('#gameView').innerHTML,/发送新链接|专属重连/);
});

test('auto entry pins the open room and preserves explicit god mode on the same table', async () => {
  const h = host();
  assert.equal(h.ui.room, 11);
  h.ui.god = true;
  await h.ctx.gameState();
  assert.equal(h.reads[0].get('room'), '11');
  assert.equal(h.reads[0].get('god'), '1');
  h.show({...table(), game: {...table().game, minds: {}}});
  assert.equal(h.ui.god, true);
  h.show(table(12, 'wolf'));
  assert.equal(h.ui.god, false);
  assert.equal(h.ui.channel, 'public');
});

test('a cross-room omniscient snapshot never reaches the host view', async () => {
  const h = host();
  h.ui.god = true;
  h.ui.room = 12;
  await h.ctx.gameState();
  assert.equal(h.reads[0].get('god'), '0');
  const stale = table(12);
  stale.game.minds = {};
  stale.game.players[1].role = 'hidden-role';
  h.show(stale);
  assert.equal(h.ui.god, false);
  assert.doesNotMatch(h.$('#gameView').innerHTML, /hidden-role/);
  h.queue.shift()(table(12));
  assert.match(h.$('#gameView').innerHTML, /百万美金/);
});

for (const type of ['millions', 'wolf']) {
  test(type + ' finish dialog cannot end a replacement room, even from an old callback', () => {
    const h = host(table(11, type));
    h.click('finish');
    const confirm = h.$('#confirmFinish').onclick;
    assert.equal(h.$('#gameDialog').open, true);
    h.show(table(12, type));
    confirm();
    assert.equal(h.posts.length, 0);
    assert.equal(h.$('#gameDialog').open, false);
  });
  test(type + ' finish remains valid on the same playing table after a turn change', () => {
    const h = host(table(11, type));
    h.click('finish');
    h.show(table(11, type, 'playing', 2));
    assert.equal(h.$('#gameDialog').open, true);
    h.$('#confirmFinish').onclick();
    assert.equal(h.posts[0]?.action, 'finish');
    assert.equal(h.posts[0]?.room, 11);
    assert.equal(h.posts[0]?.rev, 2);
  });
}

test('the current room changing invalidates finish even when still viewing the original room', () => {
  const h = host();
  h.click('finish');
  const confirm = h.$('#confirmFinish').onclick;
  h.show({...table(11, 'millions', 'ended'), current: 12});
  assert.equal(h.$('#gameDialog').open, false);
  confirm();
  assert.equal(h.posts.length, 0);
});

test('legacy wolf snapshots without game_type remain playable and tolerate a missing table', () => {
  const legacy = table(11, 'wolf');
  delete legacy.game.game_type;
  const h = host(legacy);
  h.click('finish');
  h.ctx.state.table = {...legacy, game: null};
  h.$('#confirmFinish').onclick();
  assert.equal(h.posts.length, 0);
  h.show(legacy);
  h.click('finish');
  h.$('#confirmFinish').onclick();
  assert.equal(h.posts[0]?.action, 'finish');
});

test('confirmation rechecks the current room even before a scheduled redraw', () => {
  const h = host();
  h.click('finish');
  h.ctx.state.table = table(12);
  h.$('#confirmFinish').onclick();
  assert.equal(h.posts.length, 0);
  assert.equal(h.$('#gameDialog').open, false);
});

test('a change of phase closes the old confirmation without affecting its replacement', () => {
  const h = host();
  h.click('finish');
  const finish = h.$('#confirmFinish').onclick;
  h.show(table(11, 'millions', 'scoring'));
  assert.equal(h.$('#gameDialog').open, false);
  h.click('skip_review');
  finish();
  assert.equal(h.posts.length, 0);
  assert.equal(h.$('#gameDialog').open, true);
  const skip = h.$('#confirmFinish').onclick;
  h.show(table(11, 'millions', 'ended'));
  skip();
  assert.equal(h.posts.length, 0);
  assert.equal(h.$('#gameDialog').open, false);
});

test('only a scoring millions table may skip review, and only after confirmation', () => {
  const h = host(table(11, 'millions', 'scoring'));
  h.click('skip_review');
  assert.equal(h.$('#gameDialog').open, true);
  h.$('#cancelFinish').onclick();
  assert.equal(h.posts.length, 0);
  h.click('skip_review');
  h.$('#confirmFinish').onclick();
  assert.equal(h.posts[0]?.action, 'skip_review');
  assert.equal(h.posts[0]?.room, 11);
  for (const [type, status] of [['wolf', 'scoring'], ['millions', 'playing']]) {
    const invalid = host(table(11, type, status));
    invalid.click('skip_review');
    invalid.$('#confirmFinish').onclick?.();
    assert.equal(invalid.posts.length, 0);
  }
});

test('partial seal price survives a tab redraw, reload and replay, but never the next turn', () => {
  const h = host();
  assert.equal(h.ui.sealPrice, '');
  h.select('price', '2');
  h.show(table());
  const copy = host(table(), h.storage);
  copy.show({...table(10, 'wolf', 'ended'), current: 11});
  assert.equal(copy.ui.sealPrice, '');
  copy.show(table());
  assert.equal(copy.ui.sealPrice, '2');
  copy.select('job', '领航');
  assert.equal(copy.ui.chosen, '领航:2');
  const next = table();
  next.game.action.turn_key = 'turn-2';
  copy.show(next);
  assert.equal(copy.ui.sealPrice, '');
  assert.equal(copy.ui.chosen, '');
});

test('restoring a seal price requires a string offered this turn', () => {
  for (const price of ['0', '1', '2', '3', 1, null, 'bad']) {
    const initial = table();
    delete initial.game.action.options['领航:2'];
    const storage = new Map([['wolf-host-turn', JSON.stringify({turn: '11:turn-1', sealPrice: price})]]);
    assert.equal(host(initial, storage).ui.sealPrice, ['0', '1'].includes(price) ? price : '');
  }
});

test('a rejected move preserves the bid until a fresh same-turn snapshot permits retry', async () => {
  const h = host();
  h.select('price', '2');
  h.select('job', '领航');
  h.ctx.api = async () => { throw new Error('提交失败'); };
  const request = h.ctx.gamePost('move', {choice: h.ui.chosen});
  await tick();
  assert.equal(h.$('#gameView').inert, true);
  assert.deepEqual(h.notices, ['提交失败']);
  h.queue.shift()(table());
  await request;
  assert.equal(h.ui.busy, false);
  assert.equal(h.$('#gameView').inert, false);
  assert.equal(h.ui.chosen, '领航:2');
});

for (const action of ['move', 'pause']) {
  test(action + ' stays locked through a failed refresh and unlocks on the next authoritative poll', async () => {
    const initial = table(), h = host(initial);
    const send = () => h.ctx.gamePost(action, action === 'move' ? {choice: '领航:1'} : {});
    const request = send();
    send();
    await tick();
    assert.equal(h.posts.length, 1);
    assert.equal(h.ui.busy, true);
    assert.equal(h.$('#gameView').inert, true);
    send();
    assert.equal(h.posts.length, 1);
    h.queue.shift()();
    await request;
    h.show(initial);
    send();
    assert.equal(h.posts.length, 1);
    const next = table(11, 'millions', 'playing', 2);
    next.game.paused = action === 'pause';
    h.show(next);
    assert.equal(h.ui.busy, false);
    assert.equal(h.$('#gameView').inert, false);
    if (action === 'pause') h.click('resume');
    else send();
    assert.equal(h.posts.length, 2);
    assert.equal(h.posts[1].rev, 2);
  });
}

test('paused reviews keep standings, progress and recovery available to the host', () => {
  const t = table(11, 'millions', 'scoring', 21);
  t.game.players[1].agent = 'Beta';
  Object.assign(t.game, {rated: 1, total: 2, paused: true, error: '响应超时，请继续重试。'});
  const h = host(t);
  const html = h.$('#gameView').innerHTML;
  assert.match(html, /复盘 1 \/ 2/);
  assert.match(html, /响应超时/);
  assert.match(html, /跳过剩余复盘/);
  assert.match(html, /data-game="resume"/);
  assert.doesNotMatch(html, /仍会调用模型|关闭页面后仍继续/);
  h.show({...t, game: {...t.game, paused: false, error: ''}});
  assert.match(h.$('#gameView').innerHTML, /离开页面后仍会调用模型/);
});

test('paused human tables never claim that model calls are continuing', () => {
  for (const type of ['wolf', 'millions']) {
    const t = table(12, type);
    t.game.paused = true;
    t.game.action = null;
    const h = host(t);
    assert.doesNotMatch(h.$('#gameView').innerHTML, /仍会调用模型|关闭页面后仍继续|对局使用模型额度/);
    assert.match(h.$('#gameView').innerHTML, /data-game="resume"/);
  }
});

test('damaged current room remains listed with a recovery path and allows a fresh table',()=>{
 const h=host();
 h.ctx.state.agents={Beta:{enabled:true}};
 h.ctx.onlinePanel=()=>'';
 h.show({current:22,room:22,game:null,archive_error:'房间快照无法读取',rooms:[
   {id:22,status:'damaged',game_type:'toString',size:3},{id:21,status:'ended',game_type:'wolf',size:9}
 ]});
 const html=h.$('#gameView').innerHTML;
 assert.match(html,/房间快照无法读取/);
 assert.match(html,/数据备份/);
 assert.match(html,/未知游戏/);
 assert.match(html,/data-game="open" data-id="21"/);
 assert.doesNotMatch(html,/其他对局进行中|native code/);
});

test('lighthouse lobby uses registered limits and the host sees the correct phase and personal specialty',()=>{
 const h=host();
 h.ctx.registerGameTypes([{key:'beacon',name:'灯塔接力',default:4,sizes:[2,3,4,5,6],skippable:true}]);
 h.ctx.state.agents={Beta:{enabled:true}};
 h.ctx.onlinePanel=()=>'';
 h.ui.page='lobby';
 h.show({game:null,rooms:[],current:0,room:0,online:{members:[]}});
 assert.match(h.$('#gameView').innerHTML,/团队协作.*2 – 6 人/);
 h.ctx.chooseTable('beacon');
 assert.equal(h.ui.seats.length,4);
 const t=table(16,'beacon'),g=t.game;
 Object.assign(g,{rounds:3,lit:1,goal:2,phase:'秘密贡献',period:'秘密贡献',ledger:[],
     station:{name:'雾岬',power:3,focus:2},action:{op:'contribute',title:'秘密贡献',options:{power:'供能 2 点',focus:'校光 1 点'}}});
 g.players[0].specialty='power';
 h.ui.page='room';h.show(t);
 const html=h.$('#gameView').innerHTML;
 assert.match(html,/灯塔接力/);
 assert.match(html,/雾岬/);
 assert.match(html,/供能 2 点/);
 assert.match(html,/秘密贡献/);
 assert.doesNotMatch(html,/狼队|狼人|买退|申报/);
 g.status='scoring';g.action=null;g.total=2;g.rated=1;g.summary={won:true,lit:2,goal:2};g.result='全部归港';
 h.show(t);
 assert.match(h.$('#gameView').innerHTML,/跳过剩余复盘/);
 assert.doesNotMatch(h.$('#gameView').innerHTML,/MVP|背锅/);
});

test('a preference change is bound to a live auction and preserves a pending form',async()=>{
 const t=table();
 t.game.preference={round:1,version:4,enabled:false,ceiling:2};
 const h=host(t);
 h.ui.draft='报价仍在';h.ui.chosen='领航:1';
 const done=h.ctx.changeBidPreference(true);
 await tick();
 assert.equal(h.posts.length,1);
 assert.equal(h.posts[0].action,'preference');
 assert.equal(h.posts[0].room,11);
 assert.equal(h.posts[0].version,4);
 assert.equal(h.posts[0].round,1);
 assert.equal(h.posts[0].enabled,true);
 assert.equal(h.ui.draft,'报价仍在');
 h.queue.shift()({...t,current:12});
 await done;
 await h.ctx.changeBidPreference(false);
 assert.equal(h.posts.length,1);
});

test('a missing local extension preserves an unfinished table in the lobby',()=>{
 const h=host();
 h.ctx.state.agents={Beta:{enabled:true}};
 h.ctx.onlinePanel=()=>'';
 h.show({current:22,room:22,game:null,archive_error:'恢复本机扩展后再继续。',rooms:[
   {id:22,status:'playing',game_type:'wolf',size:9,requires_extension:true}
 ]});
 const html=h.$('#gameView').innerHTML;
 assert.match(html,/恢复本机扩展后再继续/);
 assert.doesNotMatch(html,/存档异常|返回房间|配置房间/);
 assert.match(html,/需要本机扩展/);
});
