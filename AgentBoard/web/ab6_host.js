'use strict';

// A modal keeps the workspace selection, drafts and scroll position intact.
// Only the local Workspace injects this file, after any installed features.
window.AgentBoardAB6 = (() => {
  const sections = new Map([
    ['member_home', ['成员主页', 'AgentBoardMemberHome']],
    ['pledges', ['再战约定', 'AgentBoardPledges']],
    ['campaign_album', ['跑团纪念册', 'AgentBoardCampaignAlbum']],
    ['relationship_story', ['双向关系', 'AgentBoardRelationshipStory']],
    ['chemistry', ['默契大考验', 'AgentBoardChemistry']],
  ]);
  const installed = name => sections.has(name) && typeof window[sections.get(name)[1]]?.mount === 'function';
  const available = [...sections.keys()].filter(installed);
  const ok = () => ({ok:true, data:{}});
  const fail = (code, message='暂时无法打开，请稍后重试。') => ({ok:false, error:{code, message}});
  const cancelled = () => fail('cancelled', '已离开此页面。');
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const positive = value => Number.isSafeInteger(value) && value > 0;
  const exact = (value, keys) => object(value) && Object.keys(value).every(k => keys.includes(k));
  const reference = value => exact(value, ['memory_id','rev']) && positive(value.memory_id) && positive(value.rev);

  const targets = {
    member_home:['member'], pledges:['member','ref'], campaign_album:['member','ref'],
    relationship_story:['member','peer'], chemistry:['member'], card:['member','ref'],
    source:['ref'], lobby:['id'], afterparty:[], close:[]
  };

  function valid(intent, members) {
    if(!object(intent) || typeof intent.target !== 'string' || !Object.hasOwn(targets,intent.target)
        || !exact(intent,['target',...targets[intent.target]])) return false;
    const named = key => members.some(m => m.id === key);
    if(('member' in intent || ['member_home','relationship_story','card'].includes(intent.target))
        && !named(intent.member)) return false;
    if('peer' in intent && (!named(intent.peer) || intent.peer === intent.member)) return false;
    if(('ref' in intent || intent.target === 'source') && !reference(intent.ref)) return false;
    return intent.target !== 'lobby' || positive(intent.id);
  }

  async function request(command, proof, relation, signal) {
    try {
      const headers = {'Content-Type':'application/json'};
      if(proof) headers['X-AB6-Card'] = proof;
      if(relation) headers['X-AB6-Relation'] = relation;
      const response = await fetch('/api/ab6', {method:'POST', headers, signal, body:JSON.stringify(command)});
      const result = await response.json();
      const revision = response.headers?.get?.('X-AB6-Relation');
      if(revision && object(result)) Object.defineProperty(result,'relationVersion',{value:revision});
      const stamp = response.headers?.get?.('X-AB6-View');
      if(stamp && object(result)) Object.defineProperty(result,'viewVersion',{value:stamp});
      if(response.ok && (result?.ok === true && object(result.data) ||
          result?.ok === false && typeof result.error?.message === 'string')) return result;
    } catch {
      // No response does not imply that a write failed. Keep the original ID for retry.
    }
    return fail('unavailable','未能核对结果，请检查本机连接后重试。');
  }

  if(!available.length) return {has:installed};
  const entry = document.createElement('button');
  entry.id = 'ab6Nav';
  entry.type = 'button';
  entry.textContent = '伙伴';
  entry.setAttribute('aria-haspopup','dialog');
  document.querySelector('header nav').append(entry);
  const home = document.createElement('button');
  home.id = 'ab6MemberHome';
  home.type = 'button';
  home.textContent = '成员主页';
  home.setAttribute('aria-haspopup','dialog');
  if(installed('member_home')) document.querySelector('#left .asideTitle .count')?.after(home);

  const dialog = document.createElement('dialog');
  dialog.id = 'ab6Dialog';
  dialog.setAttribute('aria-labelledby','ab6Title');
  dialog.innerHTML = '<div class="ab6Bar"><strong id="ab6Title">伙伴</strong>' +
    '<button type="button" class="ab6Settings" aria-haspopup="dialog" hidden disabled>设置</button>' +
    '<button type="button" class="ab6Refresh">刷新</button>' +
    '<button type="button" class="ab6Close" aria-label="关闭伙伴">' + icon('x',20) + '</button></div>' +
    '<div class="ab6Sections" role="group" aria-label="伙伴功能"></div>' +
    '<div class="ab6Body"></div>';
  document.body.append(dialog);
  const bar = dialog.querySelector('.ab6Sections');
  const body = dialog.querySelector('.ab6Body');
  const settings = dialog.querySelector('.ab6Settings');
  let active, trigger, mounted, generation=0, revision=0, homeRead=0, displayed=null;

  function homeTarget(member=null) {
    displayed = member;
    settings.disabled = !member;
  }

  settings.onclick = () => {
    const scope = active, member = displayed;
    if(!member || scope?.domain !== 'member_home' || !live(scope, scope.ticket)) return;
    modelAccess.open(member, 'binding', settings, async () => {
      if(scope !== active || scope.intent.member !== member || !dialog.open) return;
      if(scope.refreshing) await scope.refreshing;
      else await show({target:'member_home',member}, null, true);
    });
  };

  function retire() {
    generation++;
    homeTarget();
    settings.hidden = true;
    const old = mounted;
    active?.watch?.disconnect();
    mounted = null;
    active = null;
    try {
      old?.destroy?.();
    } catch {
      console.warn('伙伴组件未能完整关闭。');
    } finally {
      body.replaceChildren();
    }
  }

  function close(restore=true) {
    const target = trigger?.isConnected ? trigger : entry;
    trigger = null;
    try { retire(); }
    finally {
      if(dialog.open) dialog.close();
      if(restore) target.focus({preventScroll:true});
    }
  }

  const currentCard = card => view === 'card' && agent === card.owner &&
    cardSection === 'bonds' && state?.ab6_card === card.proof && isRendered();
  const live = (scope, ticket) => active === scope && ticket === generation && dialog.open &&
    (!scope.card || currentCard(scope.card));

  function focusSection(domain) {
    const button = [...bar.children].find(b => b.dataset.sectionId === domain);
    button?.focus({preventScroll:true});
  }

  function watchCard(scope) {
    // The workspace already refreshes the active card. Invalidate the old
    // direction on a rerender without starting a second poll or retaining it.
    scope.watch = new MutationObserver(() => {
      if(scope !== active) return;
      if(currentCard(scope.card)) return;
      const next = {target:'relationship_story',member:scope.context.member,peer:scope.context.peer};
      focusSection(next.target);
      show(next);
    });
    scope.watch.observe(document.querySelector('#stream'),{childList:true});
  }

  // Keep only numeric references and creation keys in the live view. A known
  // stale navigation must not be revived by an older, delayed overview.
  function evidence(data) {
    if(Array.isArray(data.items)) return data.items;
    const points = [];
    for(const direction of [data.forward,data.reverse]) {
      for(const value of Object.values(direction?.ratings || {})) {
        if(value) points.push(value);
        if(value?.previous) points.push(value.previous);
      }
    }
    return points;
  }

  function rejected(scope, row) {
    return [row.ref,row.memory_ref].some(ref => ref && ref.rev <= (scope.rejected?.get(ref.memory_id) || 0));
  }

  // A positive denial rules out that version. A successful read of a
  // newer revision rules out earlier versions, even after a host update.
  function invalidateThrough(scope, ref, through) {
    if(!reference(ref) || !positive(through)) return;
    scope.rejected ??= new Map();
    scope.rejected.set(ref.memory_id,Math.max(through,scope.rejected.get(ref.memory_id)||0));
  }

  // Only the selected direction can display the card holder's ratings.
  function pointsFor(scope, command) {
    return scope.card && command.payload?.owner === scope.card.owner ? scope.targets ?? [] : [];
  }

  function obsolete(scope, ticket, current, ref, through=ref.rev) {
    if(active !== scope || !dialog.open || scope.card && !currentCard(scope.card)) return cancelled();
    invalidateThrough(scope,ref,through);
    if(current()) scope.timeline = null;
    // C can retire the exact version after a page change. Only the host
    // knows about skipped revisions or a refresh across context versions.
    else if(live(scope,scope.ticket) && scope.timeline && (ticket !== scope.ticket || through > ref.rev) &&
        [...pointsFor(scope,scope.timeline),...scope.page].some(row => rejected(scope,row))) {
      show(scope.intent,scope.card,true);
    }
    return fail('stale','这条经历已失效。');
  }

  function expireStory(scope, result) {
    const code = result.error?.code;
    if(['forbidden','stale','conflict'].includes(code)) {
      scope.timeline = null;
      scope.page = [];
      scope.targets = [];
      if(code === 'forbidden' && scope.card) show(scope.intent);
    }
    return result;
  }

  function remember(scope, command, reply) {
    const pair = command.action === 'relationship_story.pair';
    if(pair) {
      scope.timeline = null;
      scope.pairVersion = reply.viewVersion;
      scope.relation = reply.relationVersion;
      scope.targets = [];
    }
    if(!reply.ok) return reply;
    if(!pair && ((scope.pairVersion && scope.pairVersion !== reply.viewVersion) ||
        (scope.relation && scope.relation !== reply.relationVersion))) return fail('stale');
    scope.created ??= new Map();
    const rows = evidence(reply.data);
    let invalid = false;
    for(const row of rows) {
      const key = (row.memory_ref || row.ref)?.memory_id;
      // A verified snapshot can independently certify another row. Never
      // raise the floor for an impossible position or a rejected source.
      if(rejected(scope,row) || scope.created.has(key) && scope.created.get(key) !== row.at) {
        invalid = true;
        continue;
      }
      if(reply.relationVersion) {
        if(row.memory_ref) invalidateThrough(scope,row.memory_ref,row.memory_ref.rev-1);
        if(row.ref) invalidateThrough(scope,row.ref,row.ref.rev-1);
      }
    }
    if(invalid || rows.some(row => rejected(scope,row))) return fail('stale');
    for(const row of rows) {
      const key = (row.memory_ref || row.ref)?.memory_id;
      if(key) scope.created.set(key,row.at);
      if(pair) scope.targets.push({ref:row.ref,memory_ref:row.memory_ref});
    }
    if(!pair) {
      if(pointsFor(scope,command).some(row => rejected(scope,row))) return fail('stale');
      scope.timeline = command;
      scope.page = rows.map(({ref,memory_ref}) => ({ref,memory_ref}));
    }
    return reply;
  }

  async function verifyJump(scope, intent, current) {
    const {timeline,relation} = scope;
    if(!timeline || !relation || !reference(intent.ref)) return fail('conflict');
    const card = intent.target === 'card';
    if(card && scope.card?.owner !== intent.member) return fail('forbidden');
    // Revalidate the original cursor, audience and overview under one fresh
    // server read. A page conflict alone says nothing about a target's lifetime.
    const page = await request(timeline,scope.card?.proof,relation);
    if(!current()) return cancelled();
    if(!page.ok) return page.error?.code === 'stale' ? fail('conflict') : page;
    if(page.relationVersion !== relation) return fail('conflict');
    const visible = [...pointsFor(scope,timeline),...evidence(page.data)].some(row => {
      const ref = card ? row.memory_ref : row.ref;
      return ref?.memory_id === intent.ref.memory_id && ref.rev === intent.ref.rev && !rejected(scope,row);
    });
    return visible ? ok() : fail('conflict');
  }

  // Use the same checked AP1 anchor for a replay and a challenge from a card.
  async function albumRound(ref) {
    const response = await api('afterparty',{action:'album.detail',ref});
    if(!response.ok) return response;
    const {room,game_type,rounds} = response.data;
    const round = rounds.find(r => r.ref.memory_id === ref.memory_id && r.ref.rev === ref.rev);
    if(!round || !positive(room) || !positive(round.round)) return fail('conflict');
    return {ok:true,data:{room,game_type,round:round.round}};
  }

  async function sourceRoom(scope) {
    const ticket = scope.ticket;
    const ref = scope.context.ref;
    if(!live(scope,ticket)) return cancelled();
    if(scope.domain !== 'pledges' || !reference(ref)) return fail('invalid');
    const result = await albumRound(ref);
    if(!live(scope,ticket)) return cancelled();
    if(!result.ok) return result;
    return result.data.game_type === 'beacon' ? {ok:true,data:{room:result.data.room}} : fail('stale');
  }

  async function navigate(intent, scope) {
    const ticket = scope.ticket;
    if(!live(scope,ticket)) return cancelled();
    if(!valid(intent,scope.context.members)) return fail('invalid','无法确认跳转目标。');
    const movement = ++scope.movement;
    const current = () => live(scope,ticket) && movement === scope.movement;
    if(intent.target === 'close') {
      if(scope.directoryReturn) {
        scope.directoryReturn = false;
        await show({target:'member_home'},null,true);
        if(active === scope && scope.context.member === null) body.scrollTop = scope.directoryTop;
      } else close();
      return ok();
    }
    if(sections.has(intent.target)) {
      if(!installed(intent.target)) return fail('unavailable');
      if(scope.domain === 'member_home' && intent.target === scope.domain) {
        if(scope.context.member === null) {
          scope.directoryReturn = true;
          scope.directoryTop = body.scrollTop;
        }
        body.scrollTop = 0;
        scope.intent = intent;
        await show(intent,null,true);
        return ok();
      }
      focusSection(intent.target);
      await show(intent);
      return ok();
    }
    if(pending || controlPending || gameUI.busy) return fail('busy','请等待当前操作结束。');
    try {
      if(intent.target === 'lobby') {
        const result = await request({action:'pledges.prefill',payload:{id:intent.id}});
        if(!current()) return cancelled();
        if(!result.ok) {
          if(scope.domain === 'member_home' && ['stale','forbidden'].includes(result.error?.code)) homeTarget();
          return result;
        }
        const {invite,members,host} = result.data;
        const seats = members.map(agent => ({agent}));
        if(host) seats.unshift(null);
        close(false);
        await prefillAfterpartyGame({game_type:'beacon',seats,invite,options:{},pledge:true});
      } else if(intent.target === 'source') {
        const response = await albumRound(intent.ref);
        if(!response.ok && scope.domain === 'relationship_story' && ['stale','stale_ref'].includes(response.error?.code))
          return obsolete(scope,ticket,current,intent.ref);
        if(!current()) return cancelled();
        if(!response.ok) {
          if(scope.domain === 'relationship_story') return expireStory(scope,response);
          if(scope.domain === 'member_home' && ['stale','forbidden','conflict'].includes(response.error?.code)) homeTarget();
          return response;
        }
        if(scope.domain === 'relationship_story') {
          const verified = await verifyJump(scope,intent,current);
          if(!current()) return cancelled();
          if(!verified.ok) return expireStory(scope,verified);
        }
        close(false);
        await openAfterpartyReplay(response.data);
      } else if(intent.target === 'card') {
        if(scope.domain === 'relationship_story') {
          const verified = await verifyJump(scope,intent,current);
          if(!current()) return cancelled();
          if(!verified.ok) return expireStory(scope,verified);
          let replacedThrough = 0, unavailable = false;
          const located = await bondsUI.locate({member:intent.member,ref:intent.ref,operation:'show',
            current,unavailable:() => { unavailable = true; },replaced:rev => {
              replacedThrough = positive(rev) ? Math.max(intent.ref.rev,rev-1) : intent.ref.rev;
            }});
          if(!located && replacedThrough) return obsolete(scope,ticket,current,intent.ref,replacedThrough);
          if(!current()) return cancelled();
          if(!located) {
            return fail(unavailable ? 'unavailable' : 'conflict');
          }
          close(false);
          document.querySelector('#bondList [aria-current="true"]')?.focus({preventScroll:true});
          return ok();
        }
        close(false);
        const returning = generation;
        const onCard = () => returning === generation && view === 'card' && agent === intent.member &&
          cardSection === 'bonds' && isRendered();
        if(!onCard()) {
          cardSection = 'bonds';
          await select(intent.member,selected[intent.member]||0,'card');
        }
        if(!onCard()) return cancelled();
        if(intent.ref) {
          const found = await bondsUI.locate({member:agent,ref:intent.ref,operation:'show',current:onCard});
          if(!found && onCard()) notify('这条经历已变化，请重新选择。');
        } else document.querySelector('#bondPeer')?.focus();
      } else {
        close(false);
        await openAfterparty();
      }
      return ok();
    } catch {
      return fail('unavailable');
    }
  }

  function hint(retry) {
    const message = document.createElement('p');
    message.setAttribute('role','status');
    message.textContent = '暂时无法读取，请检查本机连接。';
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '重新读取';
    button.onclick = retry;
    const notice = document.createElement('div');
    notice.className = 'ab6Notice';
    notice.append(message, button);
    body.replaceChildren(notice);
  }

  async function directory() {
    if(installed('member_home')) {
      const result = await request({action:'member_home.directory'});
      if(result.ok && Array.isArray(result.data.members)) return result.data.members;
    }
    const data = await api('state?view=afterparty');
    return Object.entries(data.agents).filter(([,m]) => m.enabled === true).map(([id,m]) => ({
      id,name:m.name,avatar:m.avatar || '',enabled:true,eligible:m.tableEligible === true
    }));
  }

  async function show(intent, card=null, update=false) {
    const domain = intent.target;
    const reuse = update && active && active.domain === domain && mounted;
    if(!reuse) retire();
    const ticket = ++generation;
    homeTarget();
    settings.hidden = domain !== 'member_home' || typeof modelAccess === 'undefined';
    const current = () => dialog.open && generation === ticket;
    const title = sections.get(domain)[0];
    for(const button of bar.children) button.setAttribute('aria-pressed',String(button.dataset.sectionId === domain));
    const root = reuse ? active.root : document.createElement('section');
    if(!reuse) {
      root.className = 'ab6Content';
      root.tabIndex = -1;
      root.setAttribute('aria-label',title);
      body.replaceChildren(root);
      body.scrollTop = 0;
    }
    root.setAttribute('aria-busy','true');
    if(reuse) {
      root.inert = true;
      // Directory discovery is asynchronous. Conceal old evidence and
      // withdraw its navigation authority before that first await.
      if(domain === 'relationship_story') {
        root.replaceChildren();
        active.timeline = null;
        active.page = [];
        active.targets = [];
      }
    }
    try {
      const roster = await directory();
      if(!current()) return;
      // Keep a single set of ordinals even in a scene with only some members.
      const names = new Map(roster.map(m => [m.id,m.name]));
      const labels = typeof roleLabels === 'function' ? roleLabels(roster) : names;
      const label = m => names.has(m?.id) && names.get(m.id) === m.name ?
        {...m,name:labels.get(m.id)} : m;
      const members = roster.map(label);
      const present = members.some(m => m.id === intent.member);
      // Preserve C's requested direction during a temporary absence, while
      // dropping any card capability that the active directory no longer supports.
      const keep = reuse && domain === 'relationship_story';
      const member = present || keep ? intent.member ?? null : null;
      const validCard = card && domain === 'relationship_story' && present && member === card.owner && currentCard(card);
      const peer = (keep || members.some(m => m.id === intent.peer)) && intent.peer !== member ? intent.peer ?? null : null;
      // Ticket changes retire pending requests. A repeat update with the
      // same actual audience must not erase C's pending consistency checks.
      const sameScope = keep && active.card?.proof === (validCard ? card.proof : undefined) &&
        members.length === active.roster.length && active.roster.every(m => names.has(m.id));
      const context = {member,peer,ref:intent.ref ?? null,
        card_owner:validCard ? member : null,members,revision:sameScope ? active.context.revision : ++revision};
      if(reuse && active.context.card_owner === context.card_owner) {
        if(keep && !sameScope) {
          active.rejected?.clear();
          active.created?.clear();
        }
        Object.assign(active,{context,intent,roster,label});
        active.ticket = ticket;
        root.inert = false;
        await mounted.update(context);
      } else {
        if(reuse) return show(intent, null);
        const scope = active = {domain,root,context,intent,roster,label,ticket,movement:0,card:validCard ? card : null};
        if(scope.card) watchCard(scope);
        const writes = new Map();
        const send = async command => {
          const issued = scope.ticket;
          if(!live(scope,issued)) return cancelled();
          if(typeof command?.action !== 'string' || !command.action.startsWith(domain+'.')) return fail('forbidden');
          // The selected role may change inside D without changing the workbench's chat.
          const reading = domain === 'member_home' ? ++homeRead : 0;
          const requested = command.payload?.member;
          // C can change its selected direction without changing its host mount.
          const moved = domain === 'relationship_story' || reading ? ++scope.movement : null;
          if(reading) homeTarget();
          const key = command.request_id;
          const previous = key && writes.get(key);
          if(previous && previous.body !== JSON.stringify(command)) return fail('conflict');
          const expected = command.action === 'relationship_story.timeline' ? scope.relation : null;
          const result = previous ? previous.result : request(command, scope.card?.proof, expected);
          if(key && !previous) writes.set(key,{body:JSON.stringify(command),result});
          try {
            const reply = await result;
            if(!live(scope,issued) || reading && reading !== homeRead || moved && moved !== scope.movement)
              return cancelled();
            if(domain === 'relationship_story') {
              const accepted = remember(scope,command,reply);
              if(!accepted.ok) {
                expireStory(scope,accepted);
                // Another workspace can change the DB without changing the
                // local poll counter. Reacquire the directory and both reads
                // once. A second conflict stays visible for a manual retry.
                if(expected && !reply.ok && ['stale','conflict'].includes(accepted.error?.code)
                    && !scope.reconciling) {
                  scope.reconciling = true;
                  show(scope.intent,scope.card,true).finally(() => { scope.reconciling = false; });
                }
                return accepted;
              }
            }
            if(reply.viewVersion) scope.version = reply.viewVersion;
            if(reading && command.action === 'member_home.get' && reply.ok && reply.data.member?.id === requested &&
                scope.context.members.some(m => m.id === requested)) {
              reply.data.member = scope.label(reply.data.member);
              scope.intent = {target:'member_home',member:requested};
              homeTarget(requested);
            }
            if(reply.ok && ['member_home.directory','chemistry.catalog'].includes(command.action)
                && Array.isArray(reply.data.members)) reply.data.members = reply.data.members.map(scope.label);
            return reply;
          } finally {
            if(key && !previous) writes.delete(key);
          }
        };
        mounted = window[sections.get(domain)[1]].mount(root, {
          context, request:send, navigate:next => navigate(next,scope), newRequestId,
          ...(domain === 'pledges' ? {sourceRoom:() => sourceRoom(scope)} : {})
        });
        if(!mounted || typeof mounted.destroy !== 'function' || typeof mounted.update !== 'function')
          throw Error('component');
        await mounted.ready;
      }
      if(current()) root.removeAttribute('aria-busy');
    } catch {
      if(!current()) return;
      retire();
      hint(() => show(intent,card));
    }
  }

  function open(intent, from, card=null) {
    if(!installed(intent.target) || pending || controlPending || !state) return;
    if(!dialog.open) {
      trigger = from || document.activeElement;
      dialog.showModal();
    }
    focusSection(intent.target);
    return show(intent,card);
  }

  for(const domain of available) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.sectionId = domain;
    button.textContent = sections.get(domain)[0];
    button.onclick = () => {
      if(active?.domain !== domain) show({target:domain,member:domain === 'member_home' ? agent : undefined});
    };
    bar.append(button);
  }
  entry.onclick = () => open({target:available[0],member:agent},entry);
  home.onclick = () => open({target:'member_home',member:agent},home);
  dialog.querySelector('.ab6Close').onclick = () => close();
  dialog.querySelector('.ab6Refresh').onclick = () => {
    if(active) show(active.intent,active.card,true);
    else body.querySelector('.ab6Notice button')?.click();
  };
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  dialog.addEventListener('click', event => event.stopPropagation());
  dialog.addEventListener('keydown', event => {
    if(event.key === 'Escape') event.stopPropagation();
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('button[data-ab6]');
    if(!button || !isRendered() || view !== 'card' || cardSection !== 'bonds') return;
    const domain = button.dataset.ab6;
    const intent = {target:domain,member:agent};
    const peer = document.querySelector('#bondPeer')?.value;
    if(domain === 'relationship_story' && peer) intent.peer = peer;
    if(button.dataset.memory) intent.ref = {memory_id:Number(button.dataset.memory),rev:Number(button.dataset.rev)};
    const card = domain === 'relationship_story' && state.ab6_card ? {owner:agent,proof:state.ab6_card} : null;
    open(intent,button,card);
  });
  function observe(query) {
    const scope = active;
    if(!scope || !dialog.open || !['member_home','relationship_story','pledges','campaign_album'].includes(scope.domain))
      return null;
    const ticket = scope.ticket, movement = scope.movement;
    query.ab6 = scope.card ? 'card' : 'public';
    return (marker, agents, failed=false) => {
      if(active !== scope || generation !== ticket || movement !== scope.movement || !dialog.open) return;
      if(failed) {
        if(scope.card) {
          // A lost card proof can only be retried from the public view.
          const intent = scope.intent;
          retire();
          hint(() => show(intent));
        }
        return;
      }
      if(!live(scope,ticket) || !marker) return;
      const rosterChanged = agents && (scope.roster.some(m => {
        const item = agents[m.id];
        return !item?.enabled || item.name?.replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu,'') !== m.name || (item.avatar || '') !== m.avatar;
      }) || Object.values(agents).filter(m => m.enabled).length !== scope.context.members.length);
      if(rosterChanged || scope.version && scope.version !== marker) {
        scope.version = marker;
        const refresh = scope.refreshing = show(scope.intent,scope.card,true);
        refresh.finally(() => { if(scope.refreshing === refresh) scope.refreshing = null; });
      } else if(!scope.version) scope.version = marker;
    };
  }
  // The street can only use the owner's public projection. Card passes stay
  // inside this dialog, even if a caller supplies a header-shaped object.
  function readPublic(command, relation, signal) {
    const action = command?.action;
    if(!exact(command,['action','payload']) || !object(command.payload) ||
        !['member_home.directory','member_home.get','relationship_story.pair',
          'relationship_story.timeline'].includes(action) ||
        !installed(action.split('.')[0]) ||
        (relation != null && (action !== 'relationship_story.timeline' ||
          typeof relation !== 'string' || !/^[a-f0-9]{64}$/.test(relation))))
      return Promise.resolve(fail('forbidden'));
    return request({action,payload:command.payload}, null, relation, signal);
  }
  return {has:installed,observe,readPublic};
})();
