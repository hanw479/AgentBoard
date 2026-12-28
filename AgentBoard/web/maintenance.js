'use strict';
(()=>{
 const dialog=$('#backupDialog'),create=$('#backupCreate'),trial=$('#backupTrial');
 const list=$('#backupList'),report=$('#backupReport');
 let busy=false,ids=[];
 const valid=s=>typeof s==='string'&&/^\d{8}-\d{6}-\d{6}-[a-f0-9]{8}$/.test(s);
 function label(id){
    const [d,t]=id.split('-');
    const date=new Date(`${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6)}T${t.slice(0,2)}:${t.slice(2,4)}:${t.slice(4)}Z`);
    return date.toLocaleString('zh-CN',{hour12:false})+' · '+id.slice(-6);
 }
 function controls(){
    const canTry=ids.includes(list.value);
    list.disabled=busy||!ids.length;
    trial.disabled=busy||!canTry;
    create.disabled=busy;
    $('#backupCommand').textContent=canTry?`python -X utf8 -B backup.py restore backups/${list.value} restored-workspace`:'请先选择一份可用的备份。';
 }
 function update(next,selected){
    ids=[...new Set(next.filter(valid))].sort().reverse();
    list.innerHTML=ids.map(id=>`<option value="${id}">${esc(label(id))}</option>`).join('')||'<option value="">暂无备份</option>';
    list.value=ids.includes(selected)?selected:(ids[0]||'');
    $('#backupCount').textContent=ids.length?`（${ids.length}）`:'';
 }
 function announce(text,status=''){
    report.textContent=text;
    report.dataset.state=status;
 }
 async function run(action){
    if(busy)return;
    const id=list.value;
    if(action==='trial'&&!ids.includes(id))return;
    busy=true;controls();
    if(action!=='list')announce(action==='create'?'正在创建副本并校验…':'正在临时目录中试恢复…');
    try{
       if(action==='list'){
          const data=await api('backup');
          update(data.backups,id);
          return;
       }
       const result=await api('backup',action==='create'?{agent,action}:{agent,action,id});
       if(!valid(result.id)||(action==='trial'&&result.id!==id))throw Error('备份编号不匹配，请刷新后重试。');
       if(action==='create')update([result.id,...ids],result.id);
       const stamp=label(result.id);
       if(result.verified===true){
          announce(`${action==='create'?'备份校验':'试恢复'}通过 · ${stamp}\n${result.rooms} 个房间 · ${result.profiles} 个成员 · ${result.tables} 张数据表`,'ok');
       }else{
          const rooms=(result.damaged_rooms||[]).map(r=>'#'+r).join('、');
          announce(`${stamp}\n${result.warning||'校验未通过，请试用其他备份。'} ${rooms}`,'bad');
       }
    }catch(error){
       announce(error.message||'暂时无法访问备份，请重试。','bad');
    }finally{
       busy=false;controls();
    }
 }
 $('#backups').hidden=false;
 $('#backups').onclick=()=>{
    if(!dialog.open)dialog.showModal();
    return run('list');
 };
 $('#backupClose').onclick=()=>dialog.close();
 list.onchange=()=>{controls();announce('')};
 create.onclick=()=>run('create');
 trial.onclick=()=>run('trial');
})();
