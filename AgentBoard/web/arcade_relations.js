'use strict';

window.AgentBoardArcadeRelations = (() => {
  const games = {wolf:'狼人杀', millions:'百万美金', beacon:'灯塔接力'};
  const bubble = 'M20 11a8 8 0 0 1-8 8H5l-3 2 1.5-6A8.5 8.5 0 1 1 20 11ZM8 11h.1M12 11h.1M16 11h.1';
  const icons = {
    chat:bubble, related:bubble, tag:bubble,
    toggle:'M4 6h16M4 12h16M4 18h16',
    gather:'M6 3h12q3 0 3 3v12q0 3-3 3H6q-3 0-3-3V6q0-3 3-3ZM8 8h.2M12 12h.2M16 16h.2'
  };
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const exact = (row, keys) => row && typeof row === 'object' && !Array.isArray(row) &&
    Object.keys(row).length === keys.length && keys.every(k => Object.hasOwn(row,k));
  const date = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit'});
  const cursor = value => typeof value === 'string' && value.length > 0 && value.length <= 2048;

  function publicDirection(row, owner, peer) {
    return row?.owner === owner && row.peer === peer && row.private === false &&
      Number.isSafeInteger(row.shared_games) && row.shared_games >= 0 &&
      exact(row.ratings, ['trust','cooperation','competition']) &&
      Object.values(row.ratings).every(value => value === null);
  }

  function publicEvent(row) {
    return exact(row, ['kind','ref','room','round','game_type','at','body']) && row.kind === 'event' &&
      exact(row.ref, ['memory_id','rev']) && positive(row.ref.memory_id) && positive(row.ref.rev) &&
      positive(row.room) && positive(row.round) && typeof row.game_type === 'string' && Object.hasOwn(games,row.game_type) &&
      Number.isSafeInteger(row.at) && row.at >= 0 && typeof row.body === 'string' &&
      row.body.length > 0 && !row.body.includes('\0') && [...row.body].length <= 240;
  }

  // A confirmed room can have several public rounds. The total is directional
  // and must agree with the distinct rooms once the last page is reached.
  function acceptPage(page, history, count) {
    if (!Array.isArray(page?.items) || !page.items.length || page.items.length > 10) return false;
    const next = page.next_cursor;
    if (next !== null && (!cursor(next) || history.cursors.has(next))) return false;
    for (const row of page.items) {
      if (!publicEvent(row)) return false;
      const id = row.ref.memory_id;
      const last = history.last;
      if (history.ids.has(id) || last && (row.at > last.at || row.at === last.at && id >= last.id)) return false;
      history.ids.add(id);
      history.rooms.add(JSON.stringify([row.game_type,row.room]));
      history.last = {at:row.at,id};
    }
    history.cursors.add(next);
    return next === null ? history.rooms.size === count : history.rooms.size <= count;
  }

  // The public relationship authorizes no thread. Only the independently
  // filtered inbox can supply a dm key, and the destination verifies it again.
  function messageIntent(data, member, peer) {
    const participants = [member,peer];
    const intent = {target:'messages',member,source:'group',participants,q:''};
    if (!Array.isArray(data?.items)) return null;
    if (data.dm_available === false) return intent;
    const {items,next_cursor:next} = data;
    if (data.dm_available !== true || (next !== null && (!cursor(next) || !items.length))) return null;
    if (!items.every(t => exact(t?.key, ['source','id']) && t.key.source === 'dm' && positive(t.key.id) &&
        Array.isArray(t.members) && t.members.length === 2 && participants.every(id => t.members.includes(id)))) {
      return null;
    }
    if (items.length) intent.source = 'dm';
    if (items.length === 1 && next === null) intent.key = {source:'dm',id:items[0].key.id};
    return intent;
  }

  async function invoke(operation) {
    try { return await operation(); }
    catch { return {ok:false,error:{code:'unavailable'}}; }
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    let generation = 0, destroyed = false, handlers = new WeakMap();

    function el(tag, part, text) {
      const node = doc.createElement(tag);
      if (part) node.className = 'arcade-relations-' + part;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    function button(part, label, run, description) {
      const node = el('button',part);
      node.type = 'button';
      if (icons[part]) {
        const ns = 'http://www.w3.org/2000/svg';
        const icon = doc.createElementNS(ns,'svg');
        const path = doc.createElementNS(ns,'path');
        icon.setAttribute('viewBox','0 0 24 24');
        icon.setAttribute('aria-hidden','true');
        path.setAttribute('d',icons[part]);
        icon.append(path);
        node.append(icon);
      }
      if (label) node.append(label);
      if (description) node.setAttribute('aria-label', description);
      handlers.set(node,run);
      return node;
    }

    function click(event) {
      const control = event.target.closest('button');
      handlers.get(control)?.();
    }
    root.addEventListener('click',click);

    function status(text) {
      const node = el('p','status',text);
      node.setAttribute('role','status');
      return node;
    }

    async function update(context) {
      if (destroyed) return;
      const ticket = ++generation;
      const live = () => !destroyed && ticket === generation;
      handlers = new WeakMap();
      root.replaceChildren(status('正在读取公开关系…'));
      const {member,directory} = context;
      const members = new Map(directory.filter(m => m.enabled === true).map(m => [m.id,m]));
      const center = members.get(member);
      const restore = context.restore?.member === member ? context.restore : {};
      let peer = restore.peer ?? context.peer;
      let list = restore.list === true;
      let storyTurn = 0, actionTurn = 0;
      const notice = status('');
      const snapshot = (focus,id) => ({member,peer,list,focus,id});
      const request = (action,payload) => invoke(() => ports.request({action,payload}));

      function failure(code, retry=true) {
        if (!live()) return;
        const errorTicket = ++generation;
        handlers = new WeakMap();
        const panel = el('section','empty');
        const message = !center ? members.size ? '所选角色已不可用。' : '还没有可查看的角色。'
          : code === 'forbidden' ? '当前关系已不可用，请重新核对查看权限。'
          : ['stale','conflict','invalid'].includes(code) ? '共同经历已变化，请重新读取。'
          : '暂时无法读取关系，请稍后重试。';
        const error = status(message);
        const again = retry && button('action','重试',restart);
        panel.append(error);
        if (again) panel.append(again);
        const back = button('action','返回',async () => {
          const result = await invoke(() => ports.back());
          if (result?.ok !== true && generation === errorTicket) error.textContent = '暂时无法返回。';
        });
        panel.append(back);
        root.replaceChildren(panel);
        (again || back).focus({preventScroll:true});
      }

      function restart() {
        return update({...context,restore:snapshot('related',member)});
      }

      if (!center) return failure('forbidden',false);
      if (peer != null && (peer === member || !members.has(peer))) return failure('forbidden',false);
      const home = await request('member_home.get',{member});
      if (!live()) return;
      if (home?.ok !== true) return failure(home?.error?.code);
      const {member:who,relationships} = home.data || {};
      if (who?.id !== member || who.enabled !== true) return failure('stale');
      if (relationships !== null && !Array.isArray(relationships)) return failure('unavailable');

      const partners = new Map();
      for (const row of relationships || []) {
        if (exact(row,['peer','shared_games']) && row.peer !== member && members.has(row.peer) &&
            positive(row.shared_games)) partners.set(row.peer,row.shared_games);
      }
      peer ??= partners.keys().next().value;
      const view = el('section');
      view.className = 'arcade-relations';
      const head = el('div','head');
      const tools = el('div','tools');
      const map = el('div','map');
      const hub = el('div','hub');
      const timeline = el('section','history');
      let returnFocus;

      function control(part, label, id, run, description) {
        const node = button(part,label,run,description);
        if (restore.focus === part && restore.id === id) returnFocus = node;
        return node;
      }

      function link(part, label, id, operation, description) {
        return control(part,label,id,() => go(part,id,operation),description);
      }

      async function go(name, id, operation) {
        const turn = ++actionTurn;
        const current = () => live() && turn === actionTurn;
        notice.textContent = '正在打开…';
        if (name === 'tag') {
          const result = await request('inbox.list',{source:'dm',participants:[member,id],limit:2});
          if (!current()) return;
          if (result?.ok !== true) return failure(result?.error?.code);
          const intent = messageIntent(result.data,member,id);
          if (!intent) return failure('stale');
          operation = () => ports.navigate(intent);
        }
        ports.remember(snapshot(name,id));
        const result = await invoke(operation);
        if (!current()) return;
        const code = result?.error?.code;
        if (['forbidden','stale','conflict'].includes(code)) return failure(code);
        notice.textContent = result?.ok === true ? '' : '暂时无法打开，请稍后再试。';
      }

      tools.append(link('related','相关消息',member,
        () => ports.navigate({target:'messages',member,source:'all',participants:[member]})));
      const compact = entry => [...entry.name].length <= 8 && entry.number.length <= 3;
      const diagram = partners.size > 0 && partners.size <= 3 && compact(center) &&
        [...partners].every(([id,count]) => compact(members.get(id)) && count < 100000);
      if (diagram) {
        const toggle = control('toggle','列表',member,() => {
          list = !list;
          mode();
          ports.remember(snapshot('toggle',member));
        });
        function mode() {
          toggle.setAttribute('aria-pressed',list);
          map.setAttribute('data-arcade-relations-list',list);
        }
        mode();
        map.setAttribute('data-arcade-relations-count',partners.size);
        tools.append(toggle);
      }
      head.append(el('h1','title',center.number + ' 的关系圈'),tools);
      if (partners.size) head.append(el('p','hint','点编号换人，点同桌标签看两人的消息。'));
      const face = el('div','face');
      face.append(ports.badge(member,{size:'lg',selected:true}));
      const actions = el('div','actions');
      actions.append(
        link('chat','聊天',member,() => ports.chat({member})),
        link('gather','约一局',member,() => ports.gather({member}))
      );
      hub.append(face,el('h2','name',center.name),actions);
      map.append(hub);
      for (const [id,count] of partners) {
        const person = members.get(id);
        const branch = el('div','branch');
        const switcher = link('switch',undefined,id,
          () => ports.navigate({target:'relations',member:id},{replace:true}),
          '切换到 ' + person.number + ' ' + person.name + ' 的关系圈');
        switcher.append(ports.badge(id,{size:'md'}), el('b','peer',person.name));
        const label = '同桌 ' + count + ' 局';
        const tag = link('tag',label,id,null,
          center.number + ' 和 ' + person.number + ' ' + label + '，查看两人的消息');
        branch.append(switcher,tag);
        map.append(branch);
      }
      view.append(head,notice,map,timeline);
      root.replaceChildren(view);

      const filters = new Map();
      const entries = el('ol','events');
      const footer = el('div','pages');
      const loading = status('');
      const historyTitle = el('h2','heading','共同经历');
      const bar = el('div','bar');
      bar.append(historyTitle);
      if (partners.size > 1 || partners.size && !partners.has(peer)) {
        const choices = el('div','filters');
        for (const id of partners.keys()) {
          const person = members.get(id);
          const label = '与 ' + person.number;
          const choice = control('filter',label,id,() => {
            if (peer === id) return;
            ++actionTurn;
            notice.textContent = '';
            peer = id;
            ports.remember(snapshot('filter',id));
            readStory();
          },label + ' ' + person.name + ' 的共同经历');
          choice.setAttribute('aria-pressed',false);
          filters.set(id,choice);
          choices.append(choice);
        }
        bar.append(choices);
      } else if (partners.has(peer)) {
        bar.append(el('span','duo',center.number + ' 与 ' + members.get(peer).number));
      }

      function record(row) {
        const line = el('li','event');
        const meta = el('div','meta');
        const time = new Date(row.at * 1000);
        meta.append(el('strong','game',games[row.game_type] + ' · 第 ' + row.round + ' 轮'));
        if (Number.isFinite(time.getTime())) meta.append(el('span','date',date.format(time)));
        line.append(meta,el('p','body',row.body));
        return line;
      }

      async function readStory() {
        const turn = ++storyTurn;
        const current = () => live() && turn === storyTurn;
        const payload = {owner:member,peer};
        const count = partners.get(peer);
        for (const [id,choice] of filters) choice.setAttribute('aria-pressed',id === peer);
        entries.replaceChildren();
        footer.replaceChildren();
        loading.textContent = '正在核对共同经历…';
        const result = await request('relationship_story.pair',payload);
        if (!current()) return;
        if (result?.ok !== true) return failure(result?.error?.code);
        const {forward,reverse} = result.data || {};
        if (!publicDirection(forward,member,peer) || !publicDirection(reverse,peer,member) ||
            forward.shared_games !== count) return failure('stale');

        const history = {ids:new Set(),rooms:new Set(),cursors:new Set()};
        async function readPage(cursor) {
          if (!current()) return;
          loading.textContent = '正在读取共同经历…';
          footer.replaceChildren();
          const page = await request('relationship_story.timeline',cursor ? {...payload,cursor} : payload);
          if (!current()) return;
          if (page?.ok !== true) return failure(page?.error?.code);
          if (!acceptPage(page.data,history,count)) return failure('stale');
          const rows = page.data.items.map(record);
          entries.append(...rows);
          loading.textContent = '';
          const next = page.data.next_cursor;
          if (next) footer.append(button('action','更早经历',() => readPage(next)));
          if (cursor) {
            rows[0].tabIndex = -1;
            rows[0].focus();
          }
        }
        await readPage();
      }

      if (partners.size) timeline.append(bar);
      timeline.append(loading,entries,footer);
      if (partners.has(peer)) {
        await readStory();
      } else {
        const missing = peer != null;
        loading.textContent = relationships === null ? '同桌记录暂时不可用。'
          : missing ? '所选伙伴的共同经历已不可用。' : '暂无可查看的同桌记录。';
        if (missing || relationships === null) footer.append(button('action','重试',restart));
        if (missing && context.canBack) footer.append(button('action','返回',() => go('back',member,() => ports.back())));
      }
      if (live()) returnFocus?.focus({preventScroll:true});
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      ++generation;
      root.removeEventListener('click',click);
      handlers = new WeakMap();
      root.replaceChildren();
    }

    return {ready:update(ports.context),update,destroy};
  }

  return {mount};
})();
