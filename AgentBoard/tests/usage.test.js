'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm');
const {readFileSync}=require('node:fs'),{join}=require('node:path');
function setup(){
 const buttons=new Map();
 function $(k){
   if(!buttons.has(k))buttons.set(k,{open:false,dataset:{},showModal(){this.open=true},close(){this.open=false}});
   return buttons.get(k);
 }
 const stats={calls:3,succeeded:1,failed:1,cancelled:1,retries:1,elapsed_ms:3300,
    input_chars:1400,estimated_input_tokens:846,measured_calls:1,input_tokens:81,output_tokens:null,total_tokens:null};
 const usage={total:stats,rows:[{...stats,model:'<fake>',provider:'test',action:'kill'}]};
 const state={table:{usage,room:5,game:{game_type:'wolf',status:'playing'}}};
 const ctx=vm.createContext({$,state,gameUI:{page:'room',god:false},esc:x=>String(x).replaceAll('<','&lt;')});
 vm.runInContext(readFileSync(join(__dirname,'../web/usage.js'),'utf8'),ctx);
 return {$,state,usage,stats,ui:ctx.gameUI,panel:vm.runInContext('usagePanel',ctx)};
}
test('in-progress role details stay hidden unless god mode is explicitly enabled',()=>{
 const {panel,$,ui,usage}=setup();
 panel.open();
 const body=$('#usageBody');
 assert.doesNotMatch(body.innerHTML,/击杀|选刀|fake|846|81|请求次数/);
 assert.match(body.innerHTML,/上帝模式/);
 ui.god=true;panel.sync();
 assert.match(body.innerHTML,/846/);
 assert.match(body.innerHTML,/81/);
 assert.match(body.innerHTML,/1\s*\/\s*3/);
 assert.match(body.innerHTML,/&lt;fake>/);
 assert.doesNotMatch(body.innerHTML,/<fake>/);
 usage.hidden=true;delete usage.total;panel.sync();
 assert.doesNotMatch(body.innerHTML,/fake|846|81|请求次数/);
 assert.ok($('#usageDialog').open);
 assert.match(body.innerHTML,/上帝模式/);
});
test('unreported usage remains unknown and the panel follows exactly one room',()=>{
 const {panel,$,state,stats}=setup();
 state.table.game.status='ended';
 stats.measured_calls=0;stats.input_tokens=null;
 panel.open();
 assert.ok($('#usageDialog').open);
 assert.match($('#usageBody').innerHTML,/未收到|暂无.*回执/);
 state.table.room=6;panel.sync();
 assert.equal($('#usageDialog').open,false);
 assert.equal($('#usageBody').innerHTML,'');
});

test('live sealed decisions hide payload length even with a stale detailed response',()=>{
 const {panel,$,ui,usage,state}=setup();
 state.table.game.game_type='millions';
 panel.open();
 const body=$('#usageBody');
 assert.match(body.innerHTML,/请求次数/);
 assert.doesNotMatch(body.innerHTML,/fake|846|81|Token/);
 ui.god=true;
 panel.sync();
 assert.match(body.innerHTML,/846/);
 usage.limited=true;
 panel.sync();
 assert.doesNotMatch(body.innerHTML,/fake|846|81|Token/);
 ui.god=false;
 delete usage.limited;
 state.table.game.status='ended';
 panel.sync();
 assert.match(body.innerHTML,/846/);
});
test('partial stats have a visible warning without rendering database content as markup',()=>{
 const {panel,$,usage,state}=setup();
 state.table.game.game_type='beacon';
 state.table.game.status='ended';
 usage.warning='仅保存在内存 <warning>';
 panel.open();
 const html=$('#usageBody').innerHTML;
 assert.match(html,/内存 &lt;warning>/);
 assert.doesNotMatch(html,/<warning>/);
 assert.match(html,/846/);
});
