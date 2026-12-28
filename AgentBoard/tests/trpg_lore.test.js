'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const source = name => readFileSync(join(__dirname, '..', name), 'utf8');
const script = new vm.Script(source('web/trpg.js'));
function load(){
  const stories = [{id:'train',title:'雾灯列车',theme:'雪山',premise:'信号灯在哪？'},
    ...JSON.parse(source('trpg_library/catalog.json'))];
  const info = {stories, game:{default:3,sizes:[1,2,3,4,5,6]},agents:['one'],archives:[],skills:['交涉'],
    worldbooks:[...stories.slice(1).map(s=>({...s,count:8,suggested:s.id==='dream'?['xuan']:[]})),
      {id:'shan',title:'山海经十六遇',count:16},{id:'xuan',title:'玄精道修行常识',count:22}]};
  const c=vm.createContext({info});
  script.runInContext(c);
  c.ui=vm.runInContext('ui',c);
  c.ui.home=info;
  c.ui.form=c.defaultForm(info);
  return c;
}
test('story choices preserve custom title, manual rounds and per-story supplements',()=>{
  const c=load(), f=c.ui.form;
  c.chooseStory('dream');
  assert.equal(f.title,'借梦堂的两份证词');
  assert.equal(f.rounds,4);
  assert.deepEqual([...c.configuration(f).books],['xuan']);
  assert.match(c.storyPicker(),/玄精道修行常识/);
  assert.doesNotMatch(c.storyPicker(),/value="dream"/);
  assert.match(c.storyPicker(),/蠃鱼过旱桥 · 7 条/);
  assert.match(c.storyPicker(),/山海经十六遇 · 16 条/);
  f.books=['shan','xuan'];
  f.rounds=9; f.roundsEdited=true;
  f.reference=true;
  f.title='手写团名';
  c.chooseStory('custom');
  assert.deepEqual([...c.configuration(f).books],[]);
  assert.equal(f.title,'手写团名');
  c.chooseStory('dream');
  assert.deepEqual([...c.configuration(f).books],['shan','xuan']);
  assert.equal(f.rounds,9);
  assert.equal(c.configuration(f).reference,true);
  f.mode='demo';
  assert.equal(c.configuration(f).reference,false);
  assert.doesNotMatch(c.storyPicker(),/name="reference"/);
});
test('only public matches render and all matched text and gallery content is escaped',()=>{
  const c=load(), attack='<img src=x onerror=bad()>';
  const publicView={books:[attack],worldbook:[{keyword:attack,book:attack,text:attack}],
    narrator:{reference:'unpublished'}};
  const html=c.lorePanel(publicView);
  assert.match(html,/&lt;img/);
  assert.doesNotMatch(html,/unpublished|<img/);
  assert.equal(c.lorePanel({}),'');
  assert.match(c.lorePanel({books:['书'],worldbook:[]}),/暂无/);
  c.ui.home.stories[0].title=attack;
  assert.doesNotMatch(c.gallery(),/onerror=bad\(\)>/);
  assert.match(c.gallery(),/data-id="bargain"/);
  assert.doesNotMatch(c.art('" onerror="bad()'),/onerror/);
});
test('all story scenes have unique local cover art',()=>{
  const c=load(), svg=source('web/trpg.svg');
  const arts=c.ui.home.stories.map(s=>c.art(s.id));
  assert.equal(new Set(arts).size,arts.length);
  for(const s of c.ui.home.stories)assert.ok(svg.includes('id="'+s.id+'"'));
});
