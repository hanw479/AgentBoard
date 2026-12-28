'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const uiScript = new vm.Script(readFileSync(join(__dirname, '../web/millions.js'), 'utf8'));
const esc = v => String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');

function room() {
  const contract = name => ({name, pool: 9, bonus: '领航'});
  const row = (id, cash, delta, role = '', bid = null) =>
    ({id, cash, delta, role, bid, outcome: !role ? '退席' : id === 1 ? '获聘' : '落选'});
  const log = (day, text, author = 0, to = 0) =>
    ({day, ch: to ? 'dm' : 'public', text, author, to, period: to ? '密封申报' : '公开谈判'});
  const g = {
    game_type: 'millions', round: 3, rounds: 6, rev: 21, me: 1, leader: 3, status: 'playing',
    players: ['甲', '乙<客人>', '丙'].map((name, i) => ({name, id: i + 1, cash: 90 + i})),
    contract: contract('当前委托'), counts: {}, roles: {领航: '热门'},
    ledger: [
      {round: 1, contract: contract('第一张委托'), share: 9,
        rows: [row(1, 13, 7, '领航', 1), {...row(2, 8, 2),
          details: {share: 0, hot: 0, skill: 0, cost: 0, trade: 2}}, row(3, 5, -1, '鉴宝', 1)]},
      {round: 2, contract: contract('第二张委托'), share: 9,
        rows: [row(1, 24, 11, '领航', 1), row(2, 7, -1, '鉴宝', 1), row(3, 5, 0)]}
    ],
    logs: [log(1, '一轮发言 <b>出价</b>', 1), log(1, '1 号出价 2 百万，请 2 号退席。'),
      log(1, '同意成交', 2), log(1, '2 号接受买退。1 号已支付 2 百万，2 号退席并收回报价。'),
      log(1, '声称 2 号退席', 3), log(1, '3 号决定留场。'), log(1, '房主私信', 0, 1),
      log(1, '乙的私信', 0, 2), {...log(1, '重复结算'), period: '亮牌结算'},
      log(2, '第二轮发言', 2), log(3, '仍在进行的谈判', 1), log(3, '本轮尚未揭晓', 0, 2)],
    preference: {round: 3, version: 1, enabled: false, ceiling: 2}
  };
  const events = {}, requests = [], focus = [];
  const table = {room: 19, current: 19, game: g, online: {members: []}};
  const u = {channel: 'ledger', god: false, lastTurn: '19:21'};
  const host = {
    gameEl: {addEventListener(type, listener) { (events[type] ??= []).push(listener); }},
    gameUI: u, state: {table}, esc, icon: () => '', gameSeat: () => '', guestPresence: () => '',
    modelRunHint: () => '', completion: g => esc(g.result), tableInsights: {controls: () => ''}, when: () => '12:34', restoreHostDraft: () => {},
    $: selector => ({focus: () => focus.push(selector)}),
    renderGames() { host.html = view.room(g); },
    async changeBidPreference(value) { requests.push(value); }
  };
  vm.createContext(host);
  uiScript.runInContext(host);
  const view = vm.runInContext('millionsUI', host);
  function show() { host.renderGames(); return host.html; }
  function click(key, value) {
    const attr = key.replace(/[A-Z]/g, c => '-' + c.toLowerCase());
    const button = {dataset: {[key]: String(value)}};
    for (const listener of events.click)
      listener({target: {closest: selector => selector.includes('[data-' + attr + ']') ? button : null}});
  }
  function follow(id) {
    for (const listener of events.change || [])
      listener({target: {id: 'replaySeat', value: String(id)}});
  }
  const book = () => host.html.split('id="wolfChat"')[1].split('class="waiting"')[0];
  show();
  return {table, g, u, requests, show, click, follow, focus, book};
}

test('round selection limits both the event stream and cash graph to the settled book', () => {
  const h = room();
  assert.match(h.book(), /第二轮发言/);
  assert.match(h.book(), /data-ledger-step="1"[^>]*disabled/);
  assert.doesNotMatch(h.book(), /一轮发言|仍在进行|本轮尚未揭晓|>90<|>91<|>92</);
  h.click('ledgerStep', -1);
  assert.match(h.book(), /第一张委托/);
  assert.match(h.book(), /一轮发言 &lt;b&gt;出价&lt;\/b&gt;/);
  assert.match(h.book(), /data-ledger-step="-1"[^>]*disabled/);
  assert.match(h.book(), /各轮资产 6、13 百万/);
  assert.doesNotMatch(h.book(), /<b>出价|第二轮发言|第二张委托|6、13、24|重复结算|房主私信|乙的私信/);
  assert.ok(h.focus.length);
  h.click('ledgerStep', -1);
  assert.match(h.book(), /第一张委托/);
  h.click('ledgerStep', 1);
  assert.match(h.book(), /第二张委托/);
  h.click('ledger', 1);
  assert.match(h.book(), /第一张委托/);
});

test('following one seat retains both sides of a buyout and ignores another speaker naming it', () => {
  const h = room();
  h.click('ledger', 1);
  h.follow(2);
  assert.match(h.book(), /id="replaySeat"/);
  assert.match(h.book(), /1 号出价 2 百万，请 2 号退席/);
  assert.match(h.book(), /同意成交/);
  assert.match(h.book(), /已支付 2 百万/);
  assert.match(h.book(), /买退 \+2/);
  assert.match(h.book(), /乙&lt;客人&gt;/);
  assert.doesNotMatch(h.book(), /一轮发言|声称|3 号决定留场|房主私信|乙的私信|鉴宝 \/ 1/);
  h.click('ledgerStep', 1);
  assert.match(h.book(), /第二轮发言/);
  assert.doesNotMatch(h.book(), /领航 \/ 1/);
  h.show();
  assert.doesNotMatch(h.book(), /领航 \/ 1/);
  h.table.room = 20;
  h.show();
  assert.match(h.book(), /领航 \/ 1/);
});

test('replay only shows settled private messages on explicit host inspection with a matching view', () => {
  const h = room();
  h.click('ledger', 1);
  h.u.god = true;
  h.show();
  assert.doesNotMatch(h.book(), /房主私信|乙的私信/);
  h.g.minds = {};
  h.show();
  assert.match(h.book(), /房主私信/);
  assert.match(h.book(), /乙的私信/);
  assert.doesNotMatch(h.book(), /本轮尚未揭晓/);
  h.follow(2);
  assert.match(h.book(), /乙的私信/);
  assert.doesNotMatch(h.book(), /房主私信/);
  h.u.god = false;
  h.show();
  assert.doesNotMatch(h.book(), /房主私信|乙的私信/);
});

test('an early finish never creates a replay for an unclosed first round', () => {
  const h = room();
  Object.assign(h.g, {status: 'ended', result: '提前结束', ledger: [], round: 1});
  h.show();
  assert.doesNotMatch(h.book(), /data-ledger|一轮发言|房主私信|assetRow/);
  assert.match(h.book(), /没有已结算|尚无已结算/);
});

test('earlier settlements show the actual split and never inherit the final winners', () => {
  const h = room();
  const finale = h.g.ledger.at(-1);
  for (let round = 3; round <= 6; round++) h.g.ledger.push({...finale, round});
  Object.assign(h.g, {status: 'ended', round: 6,
    summary: {ranking: [{id: 1, cash: 24}, {id: 2, cash: 7}, {id: 3, cash: 5}], winners: [1]}});
  h.show();
  assert.match(h.book(), /终局排名/);
  assert.match(h.book(), /assetRow winner/);
  h.g.ledger[0].contract.pool = 11;
  h.g.ledger[0].share = 5;
  h.g.ledger[0].rows[2].outcome = '获聘';
  h.click('ledger', 1);
  h.follow(2);
  assert.doesNotMatch(h.book(), /终局排名|assetRow winner/);
  assert.match(h.book(), /2 人获聘/);
  assert.match(h.book(), /1 百万回港/);
  assert.match(h.book(), /6 → 8 百万/);
});

test('the host switch sends the desired value only for the current human, including while waiting', () => {
  const h = room();
  assert.match(h.show(), /data-bid-preference[^>]*aria-pressed="false"/);
  h.click('bidPreference');
  h.g.preference.enabled = true;
  assert.match(h.show(), /data-bid-preference[^>]*aria-pressed="true"/);
  assert.match(h.show(), /2 百万及以下|≤ 2 百万/);
  h.click('bidPreference');
  h.u.busy = true;
  h.click('bidPreference');
  h.u.busy = false;
  h.g.me = 0;
  assert.doesNotMatch(h.show(), /data-bid-preference/);
  h.click('bidPreference');
  h.g.me = 1;
  h.g.status = 'ended';
  assert.doesNotMatch(h.show(), /data-bid-preference/);
  h.click('bidPreference');
  assert.deepEqual(h.requests, [true, false]);
});
