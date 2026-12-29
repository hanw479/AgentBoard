'use strict';

// Only injected by the local workspace. A visitor, a stand-alone campaign and
// an older process serving the same HTML never receive this navigation port.
const afterpartyHost = (()=>{
  const root = $('#afterpartyPanel');
  const preference = 'agentboard.afterparty.expressions';
  const ok = (data={})=>({ok:true,data});
  const fail = code=>({ok:false,error:{code}});
  const id = n=>Number.isSafeInteger(n)&&n>0;
  let handle, destination, generation=0, revision, roster='', loading=false;
  // Local to this tab. No draft, recipient or request id goes into storage.
  let draftRoster='', draftStore=new Map();

  function close(){
    ++generation;
    handle?.destroy();
    handle=null;
    destination=null;
    loading=false;
    roster='';
    document.body.classList.remove('afterparty');
    root.hidden=true;
    root.replaceChildren();
  }

  function open(target={}){
    if(pending||controlPending)return notify('请等本次操作完成后再打开散场。');
    // Directional ratings are available only in the selected holder's card.
    const holder=view==='card'&&cardSection==='bonds'&&target.agent===agent&&isRendered()?agent:null;
    const next={...target,cardOwner:holder};
    if(view==='afterparty')close();
    destination=next;
    return select(agent,chat,'afterparty');
  }

  function openRoom({topic:target}){
    if(!id(target)||pending||controlPending)return fail('busy');
    topic=target;
    blank=false;
    take=80;
    $('#filter').value='';
    $('#filter').hidden=true;
    select(agent,chat,'room');
    return ok();
  }

  async function openCard({member,ref,operation='show'}){
    if(pending||!Object.hasOwn(state.agents,member))return fail('missing_card');
    cardSection='bonds';
    await select(member,selected[member]||0,'card');
    if(view!=='card'||!isRendered()||agent!==member||cardSection!=='bonds')return fail('cancelled');
    if(ref){
      const found=await bondsUI.locate({ref,member,operation});
      if(!found&&view==='card'&&agent===member)notify('记录已变化，请重新选择。');
    }else $('#bondPeer')?.focus({preventScroll:true});
    return ok();
  }

  function prefillGame(config,ticket){
    if(pending||gameUI.busy)return fail('busy');
    if(!id(ticket?.id)||!id(ticket.rev))return fail('stale');
    // A guest count represents seats to fill. An old guest token is never a new invitation.
    const seats=config.members.map(agent=>({agent}));
    if(config.host)seats.unshift(null);
    for(let n=0;n<config.guests;n++)seats.push({});
    prefillAfterpartyGame({game_type:config.game_type,seats,options:config.options,
                           invite:{id:ticket.id,rev:ticket.rev}});
    return ok();
  }

  function hint(text,retry){
    const box=document.createElement('div'), paragraph=document.createElement('p');
    box.className='partyNotice';
    box.setAttribute('role','status');
    paragraph.textContent=text;
    box.append(paragraph);
    if(retry){
      const button=document.createElement('button');
      button.textContent='重新读取';
      button.onclick=retry;
      box.append(button);
    }
    root.replaceChildren(box);
  }

  async function mount(loc,members,tableSizes){
    const ticket=++generation;
    const active=()=>view==='afterparty'&&ticket===generation;
    const navigate=fn=>(...args)=>active()?fn(...args):fail('cancelled');
    const confirmations=new Map();
    loading=true;
    root.scrollTop=0;
    root.focus({preventScroll:true});
    let candidate=null,candidates=[],ref=loc.ref??null,automatic=false;
    const intent=loc.tab==='invite'?'invite':loc.intent;
    let tab=loc.tab;
    const request=async command=>{
      if(!active())return fail('cancelled');
      if(loc.cardOwner && command.action.startsWith('relation.') && command.payload?.owner===loc.cardOwner)
        command={...command,card_owner:loc.cardOwner};
      const result=await api('afterparty',command);
      // A closed editor can still clear its own acknowledged draft. Reads
      // and navigation must stay scoped to the current panel.
      const ack=result?.ok&&command.request_id&&['feed.post','feed.reply','interview.prepare'].includes(command.action);
      return active()||ack?result:fail('cancelled');
    };
    try{
      if(id(loc.room)&&!ref){
        hint('正在核对公开结算…');
        const response=await request({action:'candidate.list',payload:{room:loc.room}});
        if(!active())return;
        if(!response.ok)throw Error('source');
        candidates=response.data.options;
        automatic=response.data.automatic;
        candidate=candidates.find(o=>o.room===loc.room&&o.round===loc.round);
        if(loc.preferUnsaved){
          const sameRoom=o=>o.room===loc.room&&o.game_type===loc.game_type;
          if(!candidate||candidate.ref)candidate=candidates.find(o=>sameRoom(o)&&!o.ref)||candidate||candidates.find(sameRoom);
        }
        if(!candidate||loc.game_type&&candidate.game_type!==loc.game_type)throw Error('source');
        ref=candidate.ref;
        tab=ref?'album':'feed';
      }
      async function confirmMemory({room,round,automation_rev}){
        const source=candidates.find(o=>o.room===room&&o.round===round);
        if(!active()||!source||source.ref)return fail('stale');
        if(!id(automation_rev))return fail('conflict');
        const key=round+':'+automation_rev;
        if(!confirmations.has(key))confirmations.set(key,newRequestId());
        const actor=source.witnesses.find(a=>members.some(m=>m.id===a&&m.enabled))||source.witnesses[0];
        const data={agent:actor,action:'save',kind:'event',source:'game',origin:{room,round},
                    body:source.body,request_id:confirmations.get(key),automation_rev};
        let record;
        try{record=await api('bonds',data);}
        catch(error){
          if(error.status===409)return fail('conflict');
          if(error.status===400)return fail('stale');
          throw error;
        }
        if(!active()||record?.source!=='game'||record.kind!=='event'||record.origin?.room!==room||
           record.origin.round!==round||!id(record.id)||!id(record.rev))return fail('stale');
        return ok({ref:{memory_id:record.id,rev:record.rev}});
      }

      async function openSource(target,isCurrent=()=>true){
        let {room,round,ref}=target;
        if(ref){
          const result=await request({action:'album.detail',ref});
          if(!result.ok)return result;
          const item=result.data;
          const entry=item.rounds.find(o=>o.ref.memory_id===ref.memory_id&&o.ref.rev===ref.rev);
          if(!entry||room&&item.room!==room||round&&entry.round!==round)return fail('stale');
          room=item.room;
          round=entry.round;
        }
        if(!active()||!isCurrent())return fail('cancelled');
        if(!id(room)||!id(round))return fail('stale');
        if(pending||gameUI.busy)return fail('busy');
        openAfterpartyReplay({room,round});
        return ok();
      }

      let expressions=true;
      try{expressions=localStorage.getItem(preference)!=='off';}
      catch{ /* Session-only controls still work with disabled storage. */ }
      const setExpressions=value=>{
        if(!active())return;
        try{localStorage.setItem(preference,value?'on':'off');}
        catch{notify('浏览器未允许保存偏好，本次切换仍然生效。');}
      };
      handle=window.AgentBoardAfterparty.mount(root,{
        access:'owner',actor:'我',members,tableSizes,cardOwner:loc.cardOwner,peer:loc.peer,
        member:loc.tab==='album'?loc.agent:null,tab,ref,intent,candidate,candidates,automatic,
        request,confirmMemory,openCard:navigate(openCard),manageMemory:navigate(openCard),
        openSource:navigate(openSource),openRoom:navigate(openRoom),prefillGame:navigate(prefillGame),
        openGathering:window.AgentBoardAwayHost?.openTicket && navigate(window.AgentBoardAwayHost.openTicket),
        expressions,setExpressions,draftStore
      });
      await handle.ready;
    }catch(error){
      if(!active())return;
      handle?.destroy();
      handle=null;
      hint(error.message==='source'?'这局没有可用的公开结算，请返回牌桌查看。':'未能读取散场记录。',()=>{
        if(active())mount(loc,members,tableSizes);
      });
    }finally{
      if(active())loading=false;
    }
  }

  function sync(data){
    document.body.classList.add('afterparty');
    root.hidden=false;
    const members=Object.entries(data.agents).map(([id,{name,enabled,avatar,portrait,tableEligible,available}])=>
      ({id,name,enabled,avatar,portrait,tableEligible,available}));
    if(typeof roleLabels==='function'){
      const labels=roleLabels(members);
      for(const member of members) member.name=labels.get(member.id);
    }
    const signature=JSON.stringify([members,data.tableSizes]);
    if(roster!==signature){
      handle?.destroy();
      handle=null;
      const identity=JSON.stringify(members.map(({id,name,enabled})=>[id,name,enabled]));
      if(draftRoster!==identity){
        draftStore.clear();
        draftStore=new Map();
        draftRoster=identity;
      }
      roster=signature;
      revision=data.revision;
      mount(destination||{},members,data.tableSizes);
    }else if(!loading&&handle&&revision!==data.revision&&handle.invalidate()){
      revision=data.revision;
    }
  }
  $('#afterpartyNav').hidden=false;
  if(location.hash==='#afterparty')view='afterparty';
  return {open,sync,close};
})();

function openAfterparty(target){
  return afterpartyHost.open(target);
}
