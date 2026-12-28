'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

function interviewPage() {
  const nodes = new Map(), opened = [];
  const noop = () => {};
  function node(key) {
    if (!nodes.has(key)) nodes.set(key, {
      dataset:{}, classList:{toggle:noop}, setAttribute:noop, querySelector:node, querySelectorAll:()=>[],
      showModal(){this.open=true}, focus(){this.focused=true},
      addEventListener(name, listener) {this[name] = listener}
    });
    return nodes.get(key);
  }
  const interview = {
    ref:{memory_id:41, rev:2}, game_type:'beacon', room:17, round:2,
    host:'A', guest:'B', body:'校光 <2，未点亮', prompt:'问题 <img src=x>'
  };
  const room = {id:7, members:['A','B'], mode:'handoff', status:'paused', interview};
  const data = {agents:{A:{name:'<同伴>'}, B:{name:'<同伴>'}}, room, latest:room, multi:true};
  const env = vm.createContext({
    document:{body:node('body'), querySelector:node, querySelectorAll:()=>[], addEventListener:noop},
    window:{addEventListener:noop}, location:{hash:''}, localStorage:{getItem:noop, setItem:noop},
    setInterval:noop, setTimeout:noop, clearTimeout:noop, URLSearchParams, queueMicrotask, data,
    openAfterparty:params => opened.push(JSON.parse(JSON.stringify(params)))
  });
  const run = code => vm.runInContext(code, env);
  for (const name of ['app', 'room']) run(readFileSync(join(__dirname, '../web', name+'.js'), 'utf8'));
  run('state=data;topic=7;rendered={state,view,agent,chat,topic,blank}');
  const click = id => node('#stream').click({target:{closest:()=>({dataset:{interviewTopic:String(id)}})}});
  return {run, room, node, opened, click};
}

test('the program summary and host hint are separate from speech and disambiguate names', () => {
  const {run} = interviewPage();
  const html = run('roomSetup.interview(roomNow())');
  assert.match(html, /程序核验的公开结算/);
  assert.match(html, /校光 &lt;2/);
  assert.match(html, /主持提示/);
  assert.match(html, /&lt;同伴&gt; · A/);
  assert.match(html, /&lt;同伴&gt; · B/);
  assert.doesNotMatch(html, /<img|data-bond-line|class="message"/);
  assert.equal(run("roomSetup.interview({id:4,mode:'handoff'})"), '');
  assert.equal(run('roomSetup.interview(null)'), '');
});

test('only the current interview can navigate back, with its public origin and exact revision', () => {
  const {run, room, opened, click} = interviewPage();
  click(8);
  assert.deepEqual(opened, []);
  click(7);
  assert.deepEqual(opened, [{tab:'album', ref:{memory_id:41,rev:2}, room:17, round:2, game_type:'beacon'}]);
  room.interview = {unavailable:true};
  click(7);
  run("view='chat'");
  click(7);
  assert.equal(opened.length, 1);
});

test('revocation drops the source, disables writing and leaves the owner a way to end the topic', async () => {
  const {run, room, node} = interviewPage();
  room.interview = {unavailable:true};
  const html = run('roomSetup.interview(roomNow())');
  assert.match(html, /失效/);
  assert.doesNotMatch(html, /校光|问题|data-interview-topic/);
  run('roomUI()');
  await Promise.resolve();
  assert.equal(node('#bottom').hidden, true);
  assert.equal(node('#pause').hidden, true);
  assert.equal(node('#stop').hidden, false);
  assert.match(node('#roomStatus').textContent, /结束话题/);
});

test('an open roster drops mention buttons when its interview is revoked', async () => {
  const {run, room, node} = interviewPage();
  run('roomUI()');
  node('#roomRoster').onclick();
  const dialog = node('#memberDialog');
  assert.match(dialog.innerHTML, /data-call-member="B"/);
  room.interview = {unavailable:true};
  run('roomUI()');
  await Promise.resolve();
  assert.doesNotMatch(dialog.innerHTML, /data-call-member|主持人|受访者/);
  assert.equal(node('[data-dismiss-room]').focused, true);
});
