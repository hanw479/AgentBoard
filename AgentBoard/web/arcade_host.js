'use strict';

// This module is injected last, only by a local workspace with a complete set
// of components. No query string, hash or saved preference opts the owner in.
(() => {
  const shell = window.AgentBoardArcadeShell;
  const pages = {
    home:window.AgentBoardArcadeHome, messages:window.AgentBoardArcadeMessages,
    relations:window.AgentBoardArcadeRelations
  };
  const ab6 = window.AgentBoardAB6, away = window.AgentBoardAwayHost;
  const styles = ['shell','home','messages','relations','host'];
  function hasStyle(name) {
    // A blocked stylesheet may still expose an empty CSSStyleSheet.
    const link = document.querySelector('link[href="/arcade_' + name + '.css"]');
    try { return !link?.disabled && link?.sheet?.cssRules?.length > 0; }
    catch { return false; }
  }
  if (![shell, ...Object.values(pages)].every(component => typeof component?.mount === 'function') ||
      typeof shell.badge !== 'function' || !ab6?.readPublic || !ab6.has('member_home') ||
      !ab6.has('relationship_story') || !away?.openArcade ||
      !styles.every(hasStyle)) return;

  const ok = (data={}) => ({ok:true, data});
  const errors = {
    cancelled:'已离开此页面。', unavailable:'暂时无法载入社交街区，请在经典工作台重试。',
    forbidden:'当前无法查看该内容。', stale:'会话或角色已变化，请重新选择。',
    busy:'请等当前操作结束后再试。', invalid:'请核对所选项目。',
    storage:'请在原会话核对发送回执。', conflict:'内容已更新，请重新查看。'
  };
  const fail = code => ({ok:false, error:{code, message:errors[code]}});
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  const fields = (value, keys) => object(value) && Object.keys(value).every(k => keys.includes(k));
  const positive = value => Number.isSafeInteger(value) && value > 0;
  const same = (a,b) => a && b && a.source === b.source && a.id === b.id && a.member === b.member;
  const numbers = new Map(), stack = [];
  const entry = document.createElement('button');
  entry.type = 'button';
  entry.id = 'arcade-entry';
  entry.textContent = '社交街区';
  entry.title = '试用社交街区';
  document.querySelector('header nav').prepend(entry);
  const root = document.createElement('div');
  root.id = 'arcade-root';
  root.className = 'arcade-root';
  root.tabIndex = -1;
  root.hidden = true;
  root.setAttribute('role','region');
  root.setAttribute('aria-label','社交街区');
  // Keep classic delegated controls and shortcuts outside the component tree.
  for (const name of ['keydown','click']) root.addEventListener(name, e => e.stopPropagation());
  // The child can disable the button before invoking a port. Capture only
  // its focus destination here, never a member or a permission.
  root.addEventListener('click', event => {
    if (current) current.trigger = event.target.closest?.('button');
  }, true);
  document.body.append(root);

  let session = null, current = null, resume = null, revision = 0;
  let directory = new Map();
  const known = id => directory.has(id);
  const validKey = key => positive(key?.id) && (key.source === 'mine' ?
    fields(key,['source','id','member']) && known(key.member) :
    fields(key,['source','id']) && ['group','dm'].includes(key.source));

  function installDirectory(rows) {
    if (!Array.isArray(rows) || !rows.every(m => m?.enabled === true && typeof m.id === 'string' &&
        m.id.trim() && m.id !== '我' && typeof m.name === 'string' && typeof m.avatar === 'string' &&
        typeof m.eligible === 'boolean') || new Set(rows.map(m => m.id)).size !== rows.length)
      throw Error('directory');
    // Reserve even initially disabled IDs known to classic. Only enabled entries
    // from member_home.directory ever become visible or resolve a number.
    const ids = new Set([...Object.keys(state.agents), ...rows.map(m => m.id)]);
    for (const id of [...ids].sort()) {
      if (!numbers.has(id)) numbers.set(id, String(numbers.size + 1).padStart(2,'0'));
    }
    const next = new Map(rows.map(({id,name,avatar,enabled,eligible}) =>
      [id,{id,name,avatar,enabled,eligible,number:numbers.get(id)}]));
    const revoked = [...directory.keys()].some(id => !next.has(id));
    directory = next;
    if (revoked) {
      stack.length = 0;
      resume = null;
      away.dismissArcade();
    }
    return revoked;
  }

  const intents = {
    home:['member'], relations:['member','peer'],
    messages:['member','source','participants','key','anchor','q'],
    games:[], activity:[], classic:[]
  };

  function validRoute(r) {
    return (r.member === null ? !directory.size : known(r.member)) &&
      (r.peer === null || (r.peer !== r.member && known(r.peer))) &&
      ['all','mine','dm','group'].includes(r.source) &&
      Array.isArray(r.participants) && r.participants.length <= 16 && r.participants.every(known) &&
      new Set(r.participants).size === r.participants.length && typeof r.q === 'string' &&
      [...r.q.trim()].length <= 100 && (r.key === null || validKey(r.key) &&
        (r.source === 'all' || r.key.source === r.source)) &&
      (r.anchor === null || r.key !== null && positive(r.anchor));
  }

  function route(intent) {
    const {target, member=current?.route.member ?? [...directory.keys()].sort()[0] ?? null,
      peer=null, source='all', participants=[], key=null, anchor=null, q=''} = intent;
    return {page:target, member, peer, source, participants, key, anchor, q, restore:{}};
  }

  function context(frame) {
    return structuredClone({...frame.route, directory:[...directory.values()], rev:frame.rev,
      canBack:stack.length > 0});
  }

  async function inbox(command, signal) {
    try {
      const response = await fetch('/api/inbox', {method:'POST', signal,
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(command)});
      const result = await response.json();
      if (response.ok && result?.ok === true && object(result.data)) return result;
      if (response.ok && result?.ok === false && typeof result.error?.code === 'string') {
        // A configuration change during the transaction invalidates the
        // projection. A read error is not an uncertain send receipt.
        if (result.error.code === 'conflict') return fail('stale');
        return result.error.code === 'storage' ? fail('unavailable') : result;
      }
      if (response.status === 403) return fail('forbidden');
    } catch {
      if (signal.aborted) return fail('cancelled');
    }
    return fail('unavailable');
  }

  function visible(thread) {
    return validKey(thread?.key) && Array.isArray(thread.members) && thread.members.every(known) &&
      thread.members.length && new Set(thread.members).size === thread.members.length &&
      (thread.key.source !== 'mine' || thread.members.length === 1 && thread.members[0] === thread.key.member);
  }

  async function messages(frame, command) {
    const payload = command.payload, key = payload.key;
    const detail = command.action === 'inbox.detail';
    if (detail && !validKey(key)) return fail('stale');
    const turn = detail ? ++frame.detailSeq : ++frame.listSeq;
    if (detail && (!payload.cursor || !same(frame.detail?.key,key))) frame.detail = null;
    if (!detail) {
      if (!payload.cursor) frame.lists = [];
      // Coalesce pending full-text searches behind the current scan.
      if (payload.q && frame.scanning) {
        await frame.scanning;
        if (frame !== current || turn !== frame.listSeq) return fail('cancelled');
      }
    }
    const pendingRead = inbox(command, frame.controller.signal);
    if (!detail) frame.scanning = pendingRead;
    const result = await pendingRead;
    if (pendingRead === frame.scanning) frame.scanning = null;
    if (frame !== current || turn !== (detail ? frame.detailSeq : frame.listSeq)) return fail('cancelled');
    if (!result.ok) {
      if (detail) frame.detail = null;
      return result;
    }
    const {items,thread} = result.data;
    if (!Array.isArray(items)) return fail('unavailable');
    if (!detail) {
      if (!items.every(t => visible(t) && (!payload.source || payload.source === 'all' ||
          t.key.source === payload.source) && (payload.participants || []).every(id => t.members.includes(id))))
        return fail('stale');
      if (frame.route.page === 'messages' || frame.route.page === 'home')
        frame.lists.push({command, snapshot:JSON.stringify(result.data)});
      return result;
    }
    if (!visible(thread) || !same(key,thread.key) || !items.every(row =>
        positive(row.id) && (row.role === 'user' ? row.author === '我' && key.source !== 'dm' :
          row.role === 'assistant' && thread.members.includes(row.author)))) return fail('stale');
    const receipts = frame.detail?.receipts || new Map();
    for (const row of items) {
      if (row.author === '我' && positive(row.gather_rev)) receipts.set(row.id, {rev:row.gather_rev,payload});
      else receipts.delete(row.id);
    }
    // List ordering uses timestamps. Detail pages use line IDs, so a clock
    // rollback or an older page's newer summary cannot hide an arriving line.
    const newest = frame.detail ? frame.detail.newest : items.at(-1)?.id;
    frame.detail = {key, receipts, newest, members:thread.members.slice()};
    return result;
  }

  async function read(frame, command) {
    if (frame !== current) return fail('cancelled');
    if (!fields(command,['action','payload']) || !object(command.payload)) return fail('invalid');
    command = structuredClone(command);
    const {action,payload} = command;
    if (action === 'inbox.list' || action === 'inbox.detail') return messages(frame, command);
    if (!['member_home.directory','member_home.get','relationship_story.pair',
        'relationship_story.timeline'].includes(action)) return fail('forbidden');
    const relation = action.startsWith('relationship_story.');
    if ((action === 'member_home.get' && !known(payload.member)) ||
        (relation && (!known(payload.owner) || !known(payload.peer) || payload.owner === payload.peer)))
      return fail('forbidden');
    const direction = JSON.stringify([payload.owner,payload.peer]);
    const pair = action === 'relationship_story.pair';
    const expected = frame.versions.get(direction);
    if (relation && !pair && !expected?.value) return fail('stale');
    const token = pair ? {} : expected;
    if (pair) frame.versions.set(direction,token);
    const result = await ab6.readPublic(command, relation && !pair ? expected.value : null, frame.controller.signal);
    if (frame !== current || relation && token !== frame.versions.get(direction)) return fail('cancelled');
    if (!result.ok) {
      if (relation) frame.versions.delete(direction);
      return result;
    }
    if (action === 'member_home.get' && result.data.member?.id !== payload.member) return fail('stale');
    if (relation) {
      if (!/^[a-f0-9]{64}$/.test(result.relationVersion) || !pair && result.relationVersion !== expected.value) {
        frame.versions.delete(direction);
        return fail('conflict');
      }
      if (pair) {
        const {forward,reverse} = result.data;
        if (forward?.owner !== payload.owner || forward.peer !== payload.peer ||
            reverse?.owner !== payload.peer || reverse.peer !== payload.owner ||
            [forward,reverse].some(d => d.private !== false || !object(d.ratings) ||
              Object.values(d.ratings).some(value => value !== null))) {
          frame.versions.delete(direction);
          return fail('forbidden');
        }
        token.value = result.relationVersion;
      } else if (!result.data.items?.every(row => row.kind === 'event')) {
        frame.versions.delete(direction);
        return fail('forbidden');
      }
    }
    return result;
  }

  const busy = () => pending || controlPending || gameUI.busy || !isRendered() || !!olderRequest;
  const live = (frame,key) => frame === current && validKey(key) && same(key,frame.detail?.key);
  function checkpoint() {
    // Per-page focus targets are semantic IDs in restore, never row positions.
    const saved = {route:structuredClone(current.route), scroll:root.scrollTop};
    const field = document.activeElement;
    if (current.route.page === 'messages' && ['search','textarea'].includes(field?.type) && root.contains(field)) {
      saved.caret = {type:field.type, key:current.detail?.key,
        range:[field.selectionStart,field.selectionEnd,field.selectionDirection]};
    }
    return saved;
  }

  function retire() {
    const old = current;
    current = null;
    old?.controller.abort();
    try { old?.handle?.destroy(); }
    catch { console.warn('街区页面没有完整卸载。'); }
    session.shell?.slots?.page?.replaceChildren();
  }

  function leave(save=true) {
    if (!session) return;
    const old = session;
    if (save && current && old.shell) resume = checkpoint();
    old.controller.abort();
    try {
      retire();
      old.shell?.destroy();
    } finally {
      session = null;
      root.replaceChildren();
      root.hidden = true;
      for (const node of old.background) node.inert = false;
      entry.textContent = resume ? '返回街区' : '社交街区';
      entry.title = entry.textContent;
      entry.focus({preventScroll:true});
    }
  }

  async function restoreClassic() {
    await refresh(true);
    if (!session && isRendered() && (view === 'chat' || isRoom())) syncStream();
  }

  const temporary = result => ['unavailable','storage'].includes(result.error?.code);

  function staleView(retry=null) {
    // Keep only a retry position on transport failure. A revoked scope
    // cannot be replaced by a wider default filter.
    resume = retry;
    if (!retry) stack.length = 0;
    away.dismissArcade();
    retire();
    session.shell?.destroy();
    session.shell = null;
    const note = document.createElement('section');
    note.className = 'arcade-expired';
    const message = document.createElement('p');
    message.setAttribute('role','status');
    message.textContent = retry ? '暂时无法核对消息，已收起内容。请重试。' :
      '角色名单或会话已变化。请从主页重新选择。';
    const home = document.createElement('button');
    home.type = 'button';
    home.textContent = retry ? '重新读取' : '回到街区主页';
    const owner = session;
    home.addEventListener('click', async () => {
      if (home.disabled || owner !== session || !root.contains(home)) return;
      home.disabled = true;
      try {
        // Keep the safe screen and the classic exit available until both
        // services respond. A second failure must not strand a paused stream.
        const people = await handshake(owner.controller.signal);
        if (owner !== session) return;
        if (!people.ok) {
          if (!temporary(people)) return fallback();
          message.textContent = '仍未连上工作台。请重试或回到经典工作台。';
          return;
        }
        return resumePage(people);
      } catch {
        if (owner === session) return fallback();
      } finally { home.disabled = false; }
    });
    const classic = document.createElement('button');
    classic.type = 'button';
    classic.textContent = '经典工作台';
    classic.addEventListener('click', () => { leave(false); return restoreClassic(); });
    note.append(message,home,classic);
    root.replaceChildren(note);
    home.focus();
    return fail(retry ? 'unavailable' : 'stale');
  }

  function fallback(code='unavailable') {
    stack.length = 0;
    resume = null;
    away.dismissArcade();
    leave(false);
    restoreClassic();
    notify(errors[code]);
    return fail(code);
  }

  // A one-line preflight must not replace the page of authorized messages
  // being read. In particular, older user lines may still be actionable.
  async function checkThread(frame,key) {
    const turn = frame.detailSeq;
    const result = await inbox({action:'inbox.detail',payload:{key,limit:1}},frame.controller.signal);
    if (frame !== current || turn !== frame.detailSeq || busy()) return fail('cancelled');
    if (result.ok && visible(result.data.thread) && same(result.data.thread.key,key)) return result;
    if (!result.ok && result.error.code === 'unavailable') return result;
    if (same(frame.detail?.key,key)) frame.detail = null;
    return result.ok ? fail('stale') : result;
  }

  async function openChat(frame, target, text) {
    if (!fields(target,['member','id']) || !known(target.member) ||
        ('id' in target && !positive(target.id))) return fail('invalid');
    const {member,id=0} = target;
    const original = chatDraft(member,id);
    if (busy() || frame.opening) return fail('busy');
    frame.opening = true;
    try {
      if (id) {
        const key = {source:'mine',member,id};
        const result = await checkThread(frame,key);
        if (!result.ok) return result;
      }
      if (frame !== current || busy()) return fail('cancelled');
      const activeRead = frame.detailSeq;
      // This is an explicit conversation action. Validate the native
      // snapshot before it can replace the current page or prompt.
      const page = await api('state?' + new URLSearchParams({agent:member,chat:id,view:'chat',take:80}));
      if (frame !== current || activeRead !== frame.detailSeq || busy()) return fail('cancelled');
      checkChat(page,{agent:member,chat:id});
      if (!page.agents?.[member]?.enabled) return fail('stale');
      if (text !== undefined) {
        if (chatDraft(member,id) !== original || !live(frame,{source:'mine',id,member})) return fail('conflict');
        if (!canChat(page.agents[member]) || Object.hasOwn(page.running,member)) return fail('busy');
        chatDraft(member,id,text);
      }
      leave();
      await select(member,id,'chat',null,page);
      if (!isRendered() || view !== 'chat' || agent !== member || chat !== id || session ||
          !state.agents[member]?.enabled) return fail('stale');
      const prompt = $('#prompt');
      if (!prompt.disabled) prompt.focus();
      if (text === undefined) return ok();
      if ($('#send').disabled || prompt.value !== text) return fail('busy');
      const sent = await sendChat();
      return sent ? ok({id:sent}) : fail('storage');
    } catch {
      return fail('unavailable');
    } finally { frame.opening = false; }
  }

  async function manage(frame, key) {
    if (!live(frame,key) || key.source !== 'group') return fail('stale');
    if (busy() || frame.opening) return fail('busy');
    frame.opening = true;
    const id = key.id, detail = frame.detail;
    try {
      const checked = await checkThread(frame,structuredClone(key));
      if (!checked.ok) return checked;
      // Only an explicit request to manage this room may load the classic
      // management snapshot. Never display its legacy latest-room fallback.
      const owner = frame.route.member;
      const page = await api('state?' + new URLSearchParams({agent:owner,chat:id,view:'room',take:80}));
      if (frame !== current || frame.detail !== detail || busy()) return fail('cancelled');
      const room = page.room;
      if (!live(frame,key) || room?.id !== id || room.interview || room.invalid_roster ||
          !page.agents?.[owner]?.enabled || !room.members?.every(m => page.agents[m]?.enabled) ||
          JSON.stringify(room.members) !== JSON.stringify(checked.data.thread.members)) return fail('stale');
      leave();
      await select(owner,selected[owner] || 0,'room',null,page);
      if (!isRendered() || !isRoom() || topic !== id) return fail('stale');
      $('#roomControls').scrollIntoView({block:'nearest'});
      return ok();
    } catch {
      return fail('unavailable');
    } finally { frame.opening = false; }
  }

  async function gather(frame, intent) {
    if (busy() || frame.opening) return fail('busy');
    const trigger = frame.trigger?.isConnected ? frame.trigger : document.activeElement || root;
    let selection;
    if (fields(intent,['member']) && known(intent.member)) {
      selection = {member:directory.get(intent.member).eligible ? intent.member : null};
    } else if (fields(intent,['key','message']) && live(frame,intent.key) && intent.key.source !== 'dm') {
      const detail = frame.detail, message = intent.message;
      const receipt = detail.receipts.get(message);
      if (!receipt) return fail('forbidden');
      frame.opening = true;
      try {
        const reply = await inbox({action:'inbox.detail',payload:receipt.payload},frame.controller.signal);
        if (current !== frame || frame.detail !== detail) return fail('cancelled');
        if (!reply.ok && reply.error.code === 'unavailable') return reply;
        const line = reply.data?.items?.find(row => row.id === message);
        if (!reply.ok || !same(reply.data.thread?.key,detail.key) || line?.role !== 'user' ||
            line.author !== '我' || line.gather_rev !== receipt.rev) {
          detail.receipts.delete(message);
          return fail('stale');
        }
        selection = {key:detail.key, message, rev:receipt.rev};
      } finally { frame.opening = false; }
    } else return fail('forbidden');
    return away.openArcade(trigger, selection, () => leave());
  }

  function makePorts(frame, outer=false) {
    const owner = session;
    const active = () => session === owner && current && (outer || current === frame);
    const call = fn => async (...args) => active() ? fn(current, ...args) : fail('cancelled');
    const ports = {
      context:context(frame),
      badge(id, options) {
        return active() && known(id) ? shell.badge({...directory.get(id)},options) : document.createElement('span');
      },
      resolve:number => active() && [...directory.values()].find(m => m.number === number)?.id || null,
      navigate:async (intent,options) => {
        // back() retires the child before checking the directory. Its old
        // ports expire immediately, but the shell can still leave.
        if (active() || (outer && owner === session && owner.shell && intent?.target === 'classic'))
          return navigate(current,intent,options);
        return fail('cancelled');
      },
      back:call(back),
      settings:call((_, member) => {
        if (!known(member)) return fail('forbidden');
        if (typeof modelAccess === 'undefined') return fail('unavailable');
        modelAccess.open(member,'binding',document.activeElement);
        return ok();
      })
    };
    if (outer) return ports;
    return {...ports, request:call(read), chat:call((scope,target) => openChat(scope,target)), gather:call(gather), manage:call(manage),
      remember(snapshot) {
        if (!active() || !object(snapshot)) return;
        if (frame.route.page === 'messages') {
          const previous = frame.route.restore;
          // A child can leave the reader without changing routes, including
          // for an invalid local number that never produces a list request.
          if (snapshot.reading === false && (previous.reading || frame.detail)) {
            frame.detail = null;
            ++frame.detailSeq;
          }
          if (Object.hasOwn(previous,'query') && (previous.query !== snapshot.query || previous.source !== snapshot.source ||
              JSON.stringify(previous.pinned) !== JSON.stringify(snapshot.pinned))) {
            frame.lists = [];
            ++frame.listSeq;
          }
        }
        frame.route.restore = structuredClone(snapshot);
      },
      draft(key,text) {
        if (!active() || !validKey(key) || key.source !== 'mine' ||
            (text !== undefined && (typeof text !== 'string' || text.length > 4000))) return '';
        return chatDraft(key.member,key.id,text);
      },
      send:call((scope, request) => {
        if (!fields(request,['key','text']) || !live(scope,request.key) || request.key.source !== 'mine')
          return fail('forbidden');
        const {key,text} = request;
        if (typeof text !== 'string' || !text.trim() || text.length > 4000) return fail('invalid');
        return openChat(scope,{member:key.member,id:key.id},text);
      })
    };
  }

  async function back() {
    const owner = session;
    const saved = stack.pop() || {route:route({target:'home'})};
    retire();
    try {
      const people = await ab6.readPublic({action:'member_home.directory',payload:{}},null,owner.controller.signal);
      if (owner !== session) return fail('cancelled');
      if (!people.ok) return temporary(people) ? staleView(saved) : fallback();
      owner.roster = JSON.stringify(people.data.members);
      owner.version = people.viewVersion;
      if (installDirectory(people.data.members)) return staleView();
      return show(saved);
    } catch {
      return owner === session ? fallback() : fail('cancelled');
    }
  }

  async function navigate(frame, intent, options={}) {
    const target = intent?.target;
    if (typeof target !== 'string' || !Object.hasOwn(intents,target) ||
        !fields(intent,['target',...intents[target]])) return fail('invalid');
    if (!Object.hasOwn(pages,target)) {
      if (busy()) return fail('busy');
      leave();
      if (target === 'games') await select(agent,chat,'games');
      else if (target === 'activity') await openAfterparty({tab:'feed'});
      else await restoreClassic();
      return ok();
    }
    const next = route(structuredClone(intent));
    if (!validRoute(next)) return fail('stale');
    if (!options.replace) {
      stack.push(checkpoint());
      if (stack.length > 40) stack.shift();
    }
    return show({route:next});
  }

  async function show(saved) {
    const owner = session;
    let frame;
    try {
      retire();
      if (!validRoute(saved.route)) return staleView();
      frame = current = {
        route:saved.route, rev:++revision, controller:new AbortController(), versions:new Map(),
        listSeq:0, detailSeq:0, detail:null, lists:[], probe:0, opening:false
      };
      if (!owner.shell) {
        owner.shell = shell.mount(root,makePorts(frame,true));
        await owner.shell.ready;
      } else await owner.shell.update(context(frame));
      if (current !== frame) return fail('cancelled');
      const page = owner.shell.slots.page;
      if (!root.contains(page)) return fallback();
      const handle = pages[frame.route.page].mount(page,makePorts(frame));
      frame.handle = handle;
      await handle.ready;
      if (current !== frame) return fail('cancelled');
      root.scrollTop = saved.scroll || 0;
      const {caret} = saved, field = document.activeElement;
      if (caret && field?.type === caret.type && page.contains(field) &&
          (caret.type === 'search' || same(caret.key,frame.detail?.key))) field.setSelectionRange(...caret.range);
      if (!root.contains(field)) root.focus({preventScroll:true});
      return ok();
    } catch {
      if (owner !== session || frame && frame !== current) return fail('cancelled');
      return fallback();
    }
  }

  async function handshake(signal) {
    const [people,check] = await Promise.all([
      ab6.readPublic({action:'member_home.directory',payload:{}},null,signal),
      inbox({action:'inbox.list',payload:{source:'dm',limit:1}},signal)
    ]);
    return people.ok && !check.ok ? check : people;
  }

  function resumePage(people) {
    session.version = people.viewVersion;
    session.roster = JSON.stringify(people.data.members);
    const saved = resume;
    resume = null;
    if (installDirectory(people.data.members) && saved) return staleView();
    return show(saved || {route:route({target:'home'})});
  }

  async function enter() {
    if (session || entry.disabled) return;
    if (busy()) return notify(errors.busy);
    entry.disabled = true;
    try {
      const controller = new AbortController();
      const people = await handshake(controller.signal);
      if (!people.ok) return notify(errors.unavailable);
      if (busy() || document.querySelector('dialog[open]')) return notify(errors.busy);
      // Invalidate a classic poll already in flight. Do not cancel a model
      // attempt, close a room, clear any draft or start another refresh timer.
      ++version;
      refreshing = false;
      closePanels();
      closePreview();
      const background = [...document.querySelectorAll('body > header, body > main, #gameView, #afterpartyPanel')]
        .filter(node => !node.inert);
      for (const node of background) node.inert = true;
      session = {controller, background, ticks:0, checking:false};
      root.hidden = false;
      root.focus({preventScroll:true});
      return resumePage(people);
    } catch {
      fallback();
    } finally { entry.disabled = false; }
  }

  async function sync(force) {
    const owner = session;
    const frame = current;
    if (!owner || owner.checking || !frame) return;
    owner.checking = true;
    try {
      const result = await ab6.readPublic({action:'member_home.directory',payload:{}},null,owner.controller.signal);
      if (owner !== session || frame !== current) return;
      if (!result.ok) return temporary(result) ? staleView(checkpoint()) : fallback();
      const roster = JSON.stringify(result.data.members);
      const changed = roster !== owner.roster;
      const renewed = result.viewVersion !== owner.version;
      if (changed || renewed) {
        owner.version = result.viewVersion;
        owner.roster = roster;
        if (installDirectory(result.data.members)) return staleView();
        if (changed || frame.route.page !== 'messages') return show(checkpoint());
      }
      away.sync();
      if (frame.opening || frame.scanning || (!force && ++owner.ticks % 3)) return;
      const {detail, lists, listSeq, detailSeq} = frame;
      const obsolete = () => frame !== current || frame.opening || frame.listSeq !== listSeq ||
        detail !== frame.detail || frame.detailSeq !== detailSeq;
      // The directory revision does not describe conversation history.
      // Bound work to one visible list page and one detail on the original clock.
      if (lists.length && (frame.route.page === 'messages' || frame.route.restore.pane === 'chat')) {
        const page = lists[frame.probe++ % lists.length];
        const result = await inbox(page.command,frame.controller.signal);
        if (obsolete()) return;
        if (!result.ok && temporary(result)) return staleView(checkpoint());
        if (!result.ok || JSON.stringify(result.data) !== page.snapshot) return show(checkpoint());
      }
      if (!detail) return;
      const latest = await inbox({action:'inbox.detail',payload:{key:detail.key,limit:1}},frame.controller.signal);
      if (obsolete()) return;
      if (!latest.ok && temporary(latest)) return staleView(checkpoint());
      const thread = latest.data?.thread;
      if (!latest.ok || !visible(thread) || !same(detail.key,thread.key) ||
          JSON.stringify(detail.members) !== JSON.stringify(thread.members)) return staleView();
      if (detail.newest !== latest.data.items?.at(-1)?.id) return show(checkpoint());
    } catch {
      if (owner === session) fallback();
    } finally { owner.checking = false; }
  }

  entry.addEventListener('click',enter);
  window.AgentBoardArcadeHost = Object.freeze({get active() { return !!session; }, refresh:sync});
})();
