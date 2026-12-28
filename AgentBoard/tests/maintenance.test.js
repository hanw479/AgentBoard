'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm');
const {readFileSync}=require('node:fs'),{join}=require('node:path');
const source=readFileSync(join(__dirname,'../web/maintenance.js'),'utf8');
const id='20261225-114012-121212-abcd5678';
function page(){
 const elements=new Map(),queue=[];
 function $(key){
    if(!elements.has(key))elements.set(key,{value:'',open:false,selectedIndex:0,
      showModal(){this.open=true},close(){this.open=false},dataset:{},focus(){}});
    return elements.get(key);
 }
 const ctx=vm.createContext({$,agent:'Beta',icon:()=>'',esc:s=>String(s).replaceAll('<','&lt;'),
    api:(path,data)=>new Promise((resolve,reject)=>queue.push({path,data,resolve,reject}))});
 vm.runInContext(source,ctx);
 return {$,queue};
}
test('backup dialog supports a fresh verified copy and never issues an overwrite',async()=>{
 const {$,queue}=page();
 let req=$('#backups').onclick();
 assert.equal($('#backupDialog').open,true);
 queue.shift().resolve({backups:[]});
 await req;
 assert.equal($('#backupTrial').disabled,true);
 req=$('#backupCreate').onclick();
 $('#backupClose').onclick();
 $('#backups').onclick();
 $('#backupCreate').onclick();
 assert.equal(queue.length,1);
 const job=queue.shift();
 assert.deepEqual({...job.data},{agent:'Beta',action:'create'});
 job.resolve({verified:true,id,rooms:3,profiles:2,tables:15});
 await req;
 assert.match($('#backupReport').textContent,/通过.*3 个房间/s);
 assert.equal($('#backupTrial').disabled,false);
 assert.equal($('#backupList').value,id);
 req=$('#backupTrial').onclick();
 const trial=queue.shift();
 assert.deepEqual({...trial.data},{agent:'Beta',action:'trial',id});
 trial.resolve({id,verified:false,warning:'有异常快照',damaged_rooms:[3]});
 await req;
 assert.match($('#backupReport').textContent,/异常快照.*#3/s);
 assert.doesNotMatch($('#backupReport').textContent,/通过/);
});
test('dangerous backup IDs never enter the picker and failure remains retryable',async()=>{
 const {$,queue}=page();
 let req=$('#backups').onclick();
 queue.shift().resolve({backups:['../../','<br>',id]});
 await req;
 assert.doesNotMatch($('#backupList').innerHTML,/<br>|\.\.\//);
 assert.match($('#backupList').innerHTML,/2026/);
 req=$('#backupTrial').onclick();
 queue.shift().reject(new Error('校验失败'));
 await req;
 assert.match($('#backupReport').textContent,/校验失败/);
 assert.equal($('#backupCreate').disabled,false);
 assert.equal($('#backupTrial').disabled,false);
});
