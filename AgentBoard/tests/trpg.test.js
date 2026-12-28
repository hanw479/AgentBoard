'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const js = name=>readFileSync(join(__dirname, '../web/'+name+'.js'), 'utf8');
const uiCode = new vm.Script(js('trpg'), {filename:'web/trpg.js'});
const info = {stories:[{id:'train',title:'雾灯列车',premise:'走进隧道',theme:'高山悬疑'}],
  game:{default:3,sizes:[1,2,3,4,5,6]}, agents:['first','second'], skills:['交涉','洞察'], archives:[]};
const hero={seat:1, name:'林灯',job:'水手',trait:'好奇',bond:'朋友',skill:'洞察'};
function context(){
  const c=vm.createContext({info});
  uiCode.runInContext(c);
  c.ui=vm.runInContext('ui',c);
  c.ui.home=info;
  c.ui.form=c.defaultForm(info);
  return c;
}
test('mixed seats, local character and offline choices have distinct request bodies',()=>{
  const c=context(),f=c.ui.form;
  assert.deepEqual(Array.from(c.configuration(f).seats),['first','second','first']);
  assert.equal(c.configuration(f).hero,null);
  assert.equal(c.estimate(f).total,23);
  Object.assign(f,{human:true,manual:true,hero});
  assert.equal(c.estimate(f).prep,3);
  assert.equal(c.estimate(f).total,19);
  assert.equal(c.configuration(f).hero,hero);
  assert.deepEqual(Array.from(c.configuration(f).seats),[null,'second','first']);
  f.mode='demo';
  assert.equal(c.configuration(f).gm,'demo');
  assert.deepEqual(Array.from(c.configuration(f).seats),[null,'demo','demo']);
  assert.doesNotMatch(c.setup(),/first|second/);
  assert.doesNotMatch(c.storyPicker(),/自定义/);
  assert.equal(c.defaultForm({...info,agents:[]}).mode,'demo');
});
test('custom title survives a story change, all model and archive strings are escaped',()=>{
  const c=context(),raw='<img src=x onerror="bad()">',f=c.ui.form;
  f.title=raw;
  c.chooseStory('custom');
  f.premise='</textarea>'+raw;
  assert.equal(f.title,raw);
  assert.doesNotMatch(c.home(),/<img src=x/);
  assert.match(c.home(),/&lt;img/);
  const g={actor:1,owner:1,cards:[{...hero,bond:raw}],missions:[{seat:1,goal:raw}],seats:[null],title:raw,truth:raw,task:'human'};
  assert.doesNotMatch(c.players(g),/<img src=x|data-do="reveal"/);
  assert.match(c.players(g),/&lt;img/);
  assert.doesNotMatch(c.eventMarkup({kind:'act',text:raw,seat:1}, g.cards),/<img src=x/);
  assert.doesNotMatch(c.controller({game:g,error:raw}),/<img src=x/);
});
test('controller matches phase, avoids writes on external activity or while pausing',()=>{
  const c=context(),game={task:'act',actor:1,cards:[hero],owner:0};
  assert.match(c.controller({game}),/自动推进/);
  assert.doesNotMatch(c.controller({game,external:true}),/data-do="run"|data-do="step"/);
  assert.match(c.controller({game,job:'x',stopping:true}),/disabled/);
  game.task='human';
  assert.match(c.controller({game}),/id="move"/);
  assert.doesNotMatch(c.controller({game,job:'x'}),/id="move"/);
  game.task='ended';
  assert.doesNotMatch(c.controller({game}),/data-do="run"|data-do="step"|id="move"/);
  assert.notEqual(c.draftKey({id:'a',rev:3}),c.draftKey({id:'b',rev:3}));
  assert.notEqual(c.draftKey({id:'a',rev:3}),c.draftKey({id:'a',rev:4}));
});
test('roll and transcript use the precise result and only the selected narrative',()=>{
  const c=context(),r={skill:'交涉',difficulty:'困难',die:20,bonus:4,total:24,target:15,passed:true};
  assert.match(c.rollText(r),/20 \+ 4 = 24.*15.*大成功/);
  assert.match(c.rollText({...r,die:1,passed:false}),/大失败/);
  const g={cards:[hero],history:[{kind:'opening',text:'灯亮了'},{kind:'act',seat:1,text:'提灯',round:1},
     {kind:'outcome',seat:1,reason:'转身',text:'灯油没了',roll:null,round:1}]};
  assert.match(c.feed(g),/第 1 轮/);
  assert.match(c.feed(g),/免检/);
  assert.equal((c.feed(g).match(/灯油没了/g)||[]).length,1);
});

test('campaigns stay independent of current tables, and old catalogs have no dead links',()=>{
  const c=vm.createContext({$:()=>({addEventListener(){}}),state:{table:{}},icon:()=>'',esc:v=>v,
      millionsUI:{harbor:()=>''}});
  new vm.Script(js('games')).runInContext(c);
  const table={key:'wolf',name:'狼人杀',sizes:[9],default:9};
  c.registerGameTypes([table]);
  assert.equal(c.campaignTiles(),'');
  const campaign={key:'trpg',name:'轻量跑团',page:'/trpg',mode:'campaign',sizes:[1,2,3],default:2};
  c.registerGameTypes([table],[campaign,{...campaign,page:'//other.invalid'}]);
  const tiles=c.campaignTiles();
  assert.match(tiles,/href="\/trpg"/);
  assert.match(tiles,/#shelf/);
  assert.doesNotMatch(tiles,/disabled|data-type="trpg"|other.invalid/);
  assert.doesNotMatch(vm.runInContext('Object.keys(gameNames).join()',c),/trpg/);
  assert.match(c.gameTile('wolf',{id:1,game_type:'wolf'},false),/返回房间/);
});

test('a running older host keeps readable tables without requesting retired galleries or creating new seats',async()=>{
  for (const host of ['classic','missing','legacy']) {
    const paths=[],node={addEventListener(){}};
    const c=vm.createContext({$:()=>node,icon:()=>'',esc:String,URLSearchParams,state:{agents:{}},
      onlinePanel:()=>'',millionsUI:{harbor:()=>''},
      document:{head:{querySelector:sel=>host==='classic'&&sel.includes('content="classic"')?node:null}},
      api:async path=>{
        paths.push(path);
        if(path==='game?room=0&god=0')return {room:0,current:0,rooms:[],game:null,online:{members:[]}};
        assert.equal(path,'game-catalog');
        if(host==='missing')throw Object.assign(new Error('older program'),{status:404});
        return {games:[{key:'wolf',players:[{agent:'Alpha',id:'old'}]}]};
      }});
    new vm.Script(js('games')).runInContext(c);
    c.state.table=await c.gameState({});
    assert.equal(c.state.table.catalog.legacy,true);
    const lobby=c.lobby();
    assert.match(lobby,/请重启本机服务/);
    assert.match(lobby,/data-game="setup"[^>]*disabled/);
    assert.doesNotMatch(lobby,/\.jpg|玩家图鉴/);
    assert.deepEqual(paths,host==='classic'?['game?room=0&god=0']:['game?room=0&god=0','game-catalog']);
  }
});
