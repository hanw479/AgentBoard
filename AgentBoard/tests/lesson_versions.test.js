// Private per-turn judgments remain local to the current table after independent notebooks retire.
'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const cast=new vm.Script(readFileSync(join(__dirname,'../web/cast.js'),'utf8'),{filename:'cast.js'});
const noop=()=>{};

function table(game_type='wolf'){
  const nodes=new Map(),saves=[];
  function $(selector){
    if(!nodes.has(selector)){
      const events={};
      nodes.set(selector,{
        dataset:{},value:'',classList:{add:noop},querySelector:$,scrollIntoView:noop,
        childElementCount:1,open:false,showModal(){this.open=true},
        close(){this.open=false;this.emit('close')},replaceChildren(){this.innerHTML=''},
        addEventListener(type,fn){(events[type]??=[]).push(fn)},
        emit(type,dataset){for(const fn of events[type]??[])fn({target:{closest:q=>q==='[data-close]'?null:{dataset}},preventDefault:noop})}
      });
    }
    return nodes.get(selector);
  }
  const game={
    game_type,me:1,action:{turn_key:'r1'},players:[
      {id:1,name:'真人',alive:true},{id:2,name:'同伴',agent:'m0',alive:true}],
    minds:{1:{note:'',reads:[]},2:{note:'<自留>',reads:[{target:1,suspicion:90,judgment:'<观察>'}]}}
  };
  const state={table:{room:12,current:12,game}};
  const ui={god:false,page:'room',lastTurn:'12:r1'};
  const gameEl=$('#gameView'),inspector=$('#insightDialog'),note=$('#noteDialog');
  const input={value:'',setCustomValidity(value){this.invalid=value},reportValidity:noop},remark={value:''};
  const row={dataset:{subject:'2'},querySelectorAll:()=>[input,remark]};
  const ctx=vm.createContext({$,$$:()=>[row],gameEl,state,gameUI:ui,
    esc:s=>String(s??'').replaceAll('<','&lt;'),icon:()=>'',gameSeat:p=>String(p.id),
    beaconUI:{job:()=>''},saveHostDraft:()=>saves.push(ui.thought)});
  cast.runInContext(ctx);
  return {ui,state,game,inspector,note,gameEl,input,remark,saves,$,
    tools:vm.runInContext('tableInsights',ctx),
    click:(insight,observer='2')=>gameEl.emit('click',{insight,observer})};
}

test('private seat judgments and the heat map require an omniscient snapshot for all games',()=>{
  for(const [type,title] of [['wolf','怀疑度'],['millions','竞争威胁评分'],['beacon','需要协助的程度']]){
    const h=table(type);
    assert.equal(h.tools.controls(h.game),'');
    h.click('matrix');
    assert.equal(h.inspector.open,false);
    h.ui.god=true;
    assert.match(h.tools.controls(h.game),/1 \/ 2 位已记录/);
    h.click('matrix');
    assert.ok(h.inspector.open);
    assert.ok(h.inspector.innerHTML.includes(title));
    assert.match(h.inspector.innerHTML,/score extreme/);
    assert.doesNotMatch(h.inspector.innerHTML,/<观察>|<自留>/);
    h.inspector.emit('click',{observer:'2',target:'1'});
    assert.match(h.inspector.innerHTML,/&lt;观察>/);
    assert.match(h.inspector.innerHTML,/&lt;自留>/);
    h.game.minds[2].note='更新';
    h.tools.sync();
    assert.match(h.inspector.innerHTML,/更新/);
    assert.doesNotMatch(h.inspector.innerHTML,/自留/);
  }
});

test('leaving or hiding a private view also clears its DOM',()=>{
  for(const leave of [h=>h.ui.god=false,h=>h.state.table.room=13,h=>delete h.game.minds,
                       h=>h.ui.page='lobby',h=>h.gameEl.childElementCount=0]){
    const h=table();
    h.ui.god=true;
    h.click('inspect');
    assert.match(h.inspector.innerHTML,/自留/);
    leave(h);
    h.tools.sync();
    assert.equal(h.inspector.open,false);
    assert.equal(h.inspector.innerHTML,'');
  }
});

test('a personal judgment is an optional turn draft and feedback alone needs a score',()=>{
  const h=table();
  h.click('note');
  h.$('#humanNote textarea').value=' 入局 ';
  h.remark.value=' 观察 ';
  h.note.emit('submit');
  assert.ok(h.note.open);
  assert.match(h.input.invalid,/分数/);
  assert.equal(h.saves.length,0);
  h.input.value='0';
  h.input.oninput();
  h.note.emit('submit');
  assert.equal(h.note.open,false);
  assert.deepEqual(JSON.parse(JSON.stringify(h.saves)),[{note:'入局',reads:[{target:2,suspicion:0,judgment:'观察'}]}]);
});

test('an old turn can never write a note into the new one',()=>{
  const h=table();
  h.click('note');
  assert.ok(h.note.open);
  h.ui.lastTurn='12:r2';
  h.note.emit('submit');
  assert.equal(h.note.open,false);
  assert.equal(h.saves.length,0);
  h.click('note');
  h.game.action=null;
  h.tools.sync();
  assert.equal(h.note.open,false);
});
