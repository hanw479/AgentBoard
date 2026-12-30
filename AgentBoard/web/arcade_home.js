/* Social block · public member projection. The host owns selection and all routes. */
(() => {
  'use strict';

  const tabs = new Map([['activity','近期动态'], ['memories','共同回忆'], ['relations','伙伴关系']]);
  const games = new Map([['wolf','狼人杀'], ['millions','百万美金'], ['beacon','灯塔接力']]);
  const icons = {
    left:'M15 5l-7 7 7 7', right:'M9 5l7 7-7 7',
    chat:'M21 11.5a9 8.5 0 0 1-12.6 7.8L3 21l1.6-4.8A9 8.5 0 1 1 21 11.5ZM8 12h.1m3.9 0h.1m3.9 0h.1',
    dice:'M6 3h12q3 0 3 3v12q0 3-3 3H6q-3 0-3-3V6q0-3 3-3ZM8 8h.1m7.9 0h.1M12 12h.1M8 16h.1m7.9 0h.1',
    grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    mail:'M3 5h18v14H3zM3 6l9 7 9-7',
    settings:'M3 7h4m5 0h9M3 17h9m5 0h4M12 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0ZM17 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z',
    book:'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
    flag:'M5 21V4q4-2 7 0t7 0v10q-4 2-7 0t-7 0'
  };
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const exact = (row, fields) => row && Object.keys(row).length === fields.length &&
    fields.every(key => Object.hasOwn(row,key));
  const person = m => m?.enabled === true && typeof m.id === 'string' && !!m.id && m.id !== '我' &&
    !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$|[\0\ud800-\udfff]/u.test(m.id) &&
    typeof m.name === 'string' && !!m.name && typeof m.eligible === 'boolean';
  const evidence = row => exact(row?.ref,['memory_id','rev']) && positive(row.ref.memory_id) &&
    positive(row.ref.rev) && typeof row.body === 'string' && !!row.body && !row.body.includes('\0') &&
    Array.from(row.body).length <= 240 && Number.isSafeInteger(row.at) && row.at >= 0 &&
    Number.isFinite(new Date(row.at * 1000).getTime());
  const lost = result => ['stale','forbidden','conflict'].includes(result?.error?.code);

  async function invoke(operation) {
    try { return await operation(); }
    catch { return null; } // The transport's diagnostic text isn't public.
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    const bindings = new WeakMap();
    let context, member, people, profile, tab, pane, expanded;
    let ribbon, drawer, bar, content, notice, current, directoryButton, chatButton;
    let version = 0, paneVersion = 0, navigating = false, destroyed = false;

    function el(tag, cls, ...children) {
      const node = doc.createElement(tag);
      if (cls) node.className = 'arcade-home-' + cls;
      node.append(...children.filter(child => child != null));
      return node;
    }
    const box = (cls,...parts) => el('div',cls,...parts);
    const hint = text => el('p','hint',text);

    function icon(name) {
      const svg = doc.createElementNS('http://www.w3.org/2000/svg','svg');
      const path = doc.createElementNS('http://www.w3.org/2000/svg','path');
      svg.setAttribute('viewBox','0 0 24 24');
      svg.setAttribute('aria-hidden','true');
      svg.setAttribute('class','arcade-home-icon');
      path.setAttribute('d',icons[name]);
      svg.append(path);
      return svg;
    }

    function button(key, cls, run, ...children) {
      const control = el('button',cls,...children);
      control.type = 'button';
      bindings.set(control,{key,run});
      return control;
    }

    function focusKey(key, fallback) {
      const target = [...view.querySelectorAll('button')].find(b => bindings.get(b)?.key === key);
      (target || fallback)?.focus({preventScroll:true});
    }

    function snapshot() {
      return {member, tab, pane, expanded, top:root.scrollTop, focus:bindings.get(doc.activeElement)?.key};
    }

    function remember() {
      if (profile && !destroyed) ports.remember(snapshot());
    }

    const view = el('section','page');
    view.setAttribute('aria-label','角色主页');
    root.replaceChildren(view);

    function clear() {
      profile = current = directoryButton = chatButton = ribbon = bar = content = drawer = null;
      people = null;
      pane = '';
      navigating = false;
    }

    function failure(message) {
      ++version;
      clear();
      ports.remember({});
      const retry = button('retry','raised',() => update(context),'重试');
      const back = context.canBack ? button('back','link',() => go(() => ports.back()),'返回') : null;
      notice = box('notice');
      const status = box('empty',hint(message),box('links',retry,back),notice);
      status.setAttribute('role','alert');
      const focused = view.contains(doc.activeElement);
      view.replaceChildren(status);
      if (focused) retry.focus({preventScroll:true});
    }
    const denied = () => failure('当前无法查看这位角色，请重新确认角色目录。');

    async function go(operation) {
      if (navigating) return;
      const turn = version;
      navigating = true;
      remember();
      notice.textContent = '';
      const answer = await invoke(operation);
      // Navigation can retire this page synchronously, before the promise resolves.
      if (turn !== version) return;
      navigating = false;
      if (lost(answer)) return denied();
      if (!answer?.ok) notice.textContent = answer?.error?.code === 'busy' ?
        '上一次操作还在进行，请稍后再试。' : '暂时无法打开，请重试。';
    }

    function select(id) {
      if (id === member) return toggle('directory');
      if (people.has(id)) go(() => ports.navigate({target:'home',member:id},{replace:true}));
    }

    function switcher() {
      const ids = [...people.keys()];
      const index = ids.indexOf(member);
      const offset = n => ids[(index + n + ids.length) % ids.length];
      const strip = box('ribbon');
      strip.setAttribute('role','group');
      strip.setAttribute('aria-label','切换角色，可用左右方向键');
      function arrow(name, label, step) {
        const b = button(name,'arrow',() => select(offset(step)),icon(name));
        b.setAttribute('aria-label',label);
        return b;
      }
      if (ids.length > 1) strip.append(arrow('left','上一位角色',-1));
      const track = box('track');
      // Even-sized rosters get an empty place instead of a duplicate neighbour.
      const span = Math.min(2, Math.floor(ids.length / 2));
      for (let i=-span; i<=span; ++i) {
        const slot = box(!i ? 'center' : Math.abs(i) === 2 ? 'far' : 'near');
        if (i * 2 !== -ids.length) {
          const id = offset(i), entry = people.get(id);
          const badge = ports.badge(id,{size:i ? 'md' : 'lg', selected:i === 0});
          const b = button(i ? 'pick:'+id : 'current','pick',() => select(id),badge);
          b.setAttribute('aria-label',(i ? '切换到 ' : '当前角色 ') + entry.number + ' ' + entry.name +
            (i ? '' : '，查看目录'));
          if (!i) {
            current = b;
            b.setAttribute('aria-current','true');
          }
          slot.append(b);
        }
        track.append(slot);
      }
      strip.append(track);
      if (ids.length > 1) strip.append(arrow('right','下一位角色',1));
      return strip;
    }

    function identity() {
      const {name,eligible} = profile.member;
      const heading = el('h2','name');
      const chars = Array.from(name);
      const more = button('name','link',() => {
        expanded = !expanded;
        showName();
        remember();
      });
      function showName() {
        heading.textContent = chars.length > 20 && !expanded ? chars.slice(0,18).join('') + '…' : name;
        more.textContent = expanded ? '收起全名' : '展开全名';
        more.setAttribute('aria-expanded',String(expanded));
      }
      showName();
      const status = el('span',eligible ? 'eligible' : 'ineligible',eligible ? '可参与桌游' : '暂不能参与桌游');
      const title = box('title',heading,chars.length > 20 ? more : null,status);
      title.setAttribute('aria-live','polite');
      return title;
    }

    function controls() {
      const related = {target:'messages',member,source:'all',participants:[member]};
      chatButton = button('chat','primary',() => toggle('chat'),icon('chat'),'聊一聊');
      chatButton.setAttribute('aria-label','聊一聊，查看我和这位角色的对话');
      const gather = button('gather','raised',() => go(() => ports.gather({member})),icon('dice'),'约一局');
      gather.setAttribute('aria-label','约一局，打开组局提议');
      directoryButton = button('directory','link',() => toggle('directory'),icon('grid'),'全部角色');
      const secondary = box('links',directoryButton,
        button('related','link',() => go(() => ports.navigate(related)),icon('mail'),'相关消息'),
        button('settings','link',() => go(() => ports.settings(member)),icon('settings'),'角色设置'));
      return box('controls',box('actions',chatButton,gather),secondary);
    }

    function choices(rows) {
      const list = box('list');
      for (const entry of rows) {
        const b = button('member:'+entry.id,'member',() => select(entry.id),
          ports.badge(entry.id,{size:'sm',selected:entry.id === member}), el('bdi','',entry.name));
        b.setAttribute('aria-label',people.get(entry.id).number + ' ' + entry.name);
        if (entry.id === member) b.setAttribute('aria-current','true');
        list.append(b);
      }
      return list;
    }

    function conversations({items,next_cursor}) {
      if (!Array.isArray(items)) return null;
      const mine = items.filter(t => t?.key?.source === 'mine');
      if ((items.length && !mine.length) || !mine.every(t => t.key.member === member && positive(t.key.id) &&
          Array.isArray(t.members) && t.members.length === 1 && t.members[0] === member && typeof t.title === 'string'))
        return null;
      const list = box('chats');
      if (!mine.length) list.append(hint('还没有和这位角色的对话。'));
      for (const {key:{id},title} of mine) {
        list.append(button('thread:'+id,'thread',() => go(() => ports.chat({member,id})),
          el('bdi','',title || '未命名对话'),el('span','meta','#' + id),icon('right')));
      }
      if (next_cursor) list.append(button('more','link',() => go(() => ports.navigate({
        target:'messages',member,source:'mine',participants:[member]
      })),'查看全部对话'));
      list.append(button('new','link',() => go(() => ports.chat({member})),'开始新对话'));
      return list;
    }

    function toggle(next) {
      if (pane === next) {
        showPane('');
        (next === 'chat' ? chatButton : directoryButton || current)?.focus();
      } else showPane(next,doc.activeElement);
    }

    async function showPane(next,trigger) {
      pane = next;
      const ticket = ++paneVersion, turn = version;
      current?.setAttribute('aria-expanded',String(pane === 'directory'));
      directoryButton?.setAttribute('aria-expanded',String(pane === 'directory'));
      chatButton?.setAttribute('aria-expanded',String(pane === 'chat'));
      drawer.replaceChildren();
      remember();
      if (!pane) return;
      const directory = pane === 'directory';
      const heading = el('h3','subtitle',directory ? '全部角色' : '我和 ');
      if (!directory) heading.append(el('bdi','',people.get(member).number + ' ' + profile.member.name),' 的对话');
      if (member) heading.append(button('close','link',() => toggle(next),'收起'));
      const body = box('options',hint('正在读取…'));
      body.setAttribute('aria-live','polite');
      drawer.append(heading,body);
      function present(...nodes) {
        body.replaceChildren(...nodes);
        if (trigger && doc.activeElement === trigger) body.querySelectorAll('button')[0]?.focus();
      }
      const command = directory ? {action:'member_home.directory',payload:{}} :
        {action:'inbox.list',payload:{source:'mine',participants:[member]}};
      const reply = await invoke(() => ports.request(command));
      if (turn !== version || ticket !== paneVersion) return;
      if (lost(reply)) return denied();
      if (reply?.ok && reply.data) {
        if (directory && Array.isArray(reply.data.members)) {
          const rows = reply.data.members.filter(person);
          const ids = new Set(rows.map(m => m.id));
          if (ids.size !== rows.length || (member && [...people.keys()].some(id => !ids.has(id)))) return denied();
          const visible = rows.filter(m => people.has(m.id));
          if (visible.length) return present(choices(visible));
          if (!rows.length) return present(hint('暂无可查看的角色。'));
        } else if (!directory) {
          const list = conversations(reply.data);
          if (list) return present(list);
        }
      }
      present(hint(reply?.error?.code === 'unavailable' ? '暂不可用。' : '加载失败。'),
        button('retry-pane','link',() => showPane(next),'重试'));
    }

    function record(symbol,label,row) {
      const date = new Date(row.at * 1000);
      const stamp = el('time','meta',date.toLocaleString('zh-CN',
        {year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}));
      stamp.dateTime = date.toISOString();
      return box('record',box('tile',icon(symbol)),box('detail',
        box('line',el('strong','',label),stamp),el('p','body',row.body)));
    }

    function section(key, label, limit, valid, render) {
      const rows = profile[key];
      if (Array.isArray(rows) && rows.length <= limit && rows.every(valid)) {
        if (!rows.length) return hint('还没有' + label + '。');
        return box('records',...rows.map(render));
      }
      const reason = rows === null ? '暂不可用' : rows === undefined ? '资料缺失' : '加载失败';
      return box('issue',hint(label + reason + '。'),
        button('retry:'+key,'link',() => update({...context,restore:{...snapshot(),focus:tab}}),'重试'));
    }

    function partner({peer,shared_games}) {
      const entry = people.get(peer);
      const games = '共同游戏 ' + shared_games + ' 局';
      const link = button('peer:'+peer,'partner',
        () => go(() => ports.navigate({target:'relations',member,peer})),
        ports.badge(peer,{size:'sm'}),el('bdi','',entry.name),el('span','meta',games),icon('right'));
      link.setAttribute('aria-label',entry.number + ' ' + entry.name + '，' + games);
      return link;
    }

    function renderTab(next) {
      tab = next;
      for (const b of bar.children) b.setAttribute('aria-pressed',String(bindings.get(b).key === tab));
      content.setAttribute('aria-label',tabs.get(tab));
      // AB6 reads all optional summaries atomically. Only materialize the requested part.
      if (tab === 'activity') {
        content.replaceChildren(section('activity','公开动态',5,
          p => exact(p,['id','author','ref','at','body']) && p.author === member && positive(p.id) && evidence(p),
          p => record('chat','公开动态',p)));
      } else if (tab === 'memories') {
        content.replaceChildren(
          section('games','桌游记录',5,
            g => exact(g,['room','game_type','ref','at','body']) && games.has(g.game_type) &&
              positive(g.room) && evidence(g),
            g => record('dice',games.get(g.game_type) + ' · #' + g.room,g)),
          section('campaigns','跑团记录',3,
            c => exact(c,['ruleset','won','ref','at','body']) && ['classic','pf2e'].includes(c.ruleset) &&
              typeof c.won === 'boolean' && evidence(c),
            c => record('book',c.ruleset === 'classic' ? '经典跑团' : 'PF2e 跑团',c)),
          section('pledges','待兑现的约定',3,
            p => exact(p,['id','room','status','lit','won']) && positive(p.id) && p.lit === null &&
              p.won === null && (p.status === 'open' && p.room === null || p.status === 'bound' && positive(p.room)),
            p => box('record',box('tile',icon('flag')),box('detail',el('strong','','约定 #' + p.id),
              hint(p.status === 'open' ? '等待重聚' : '已开局 · #' + p.room)))));
      } else {
        content.replaceChildren(section('relationships','伙伴关系记录',3,
          r => exact(r,['peer','shared_games']) && r.peer !== member && people.has(r.peer) && positive(r.shared_games),
          partner));
      }
    }

    function sections() {
      bar = box('tabs');
      bar.setAttribute('role','group');
      bar.setAttribute('aria-label','主页内容');
      for (const [key,label] of tabs) {
        bar.append(button(key,'tab',() => {
          renderTab(key);
          remember();
        },el('span','',label)));
      }
      content = el('section','content');
      content.setAttribute('aria-live','polite');
      renderTab(tab);
      return box('sections',bar,content);
    }

    function click(event) {
      const b = event.target.closest('button');
      if (!destroyed && !b?.disabled) bindings.get(b)?.run();
    }

    function keydown(event) {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const key = event.key;
      if (key === 'Escape' && pane && member) {
        event.preventDefault();
        event.stopPropagation();
        toggle(pane);
        return;
      }
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(key)) return;
      const inRibbon = ribbon?.contains(event.target);
      if (!inRibbon && !bar?.contains(event.target)) return;
      const keys = inRibbon ? [...people.keys()] : [...tabs.keys()];
      const index = keys.indexOf(inRibbon ? member : tab);
      const step = key === 'ArrowLeft' ? -1 : 1;
      const next = key === 'Home' ? keys[0] : key === 'End' ? keys.at(-1) :
        keys[(index + step + keys.length) % keys.length];
      event.preventDefault();
      if (inRibbon) {
        if (next !== member) select(next);
      } else {
        renderTab(next);
        focusKey(next);
      }
    }

    async function update(next) {
      if (destroyed) return;
      const turn = ++version;
      const focus = view.contains(doc.activeElement) || !context;
      context = next;
      member = next.member;
      const saved = member && next.restore?.member === member ? next.restore : {};
      tab = tabs.has(saved.tab) ? saved.tab : 'activity';
      expanded = saved.expanded === true;
      clear();
      notice = box('notice');
      notice.setAttribute('role','status');
      drawer = box('drawer');
      root.scrollTop = 0;
      const entries = next.directory.filter(person);
      people = new Map(entries.map(m => [m.id,m]));
      if (people.size !== entries.length || member !== null && !people.has(member)) return denied();
      if (member === null) {
        view.replaceChildren(notice,drawer);
        return showPane('directory');
      }
      ribbon = switcher();
      notice.textContent = '正在读取角色主页…';
      const lead = box('lead');
      view.replaceChildren(ribbon,lead,notice,drawer);
      if (focus) current.focus({preventScroll:true});
      const reply = await invoke(() => ports.request({action:'member_home.get',payload:{member}}));
      if (turn !== version) return;
      if (lost(reply)) return denied();
      if (reply?.ok !== true) return failure(reply?.error?.code === 'unavailable' ?
        '角色主页暂不可用。' : '角色主页加载失败。');
      if (!person(reply.data?.member) || reply.data.member.id !== member) return denied();
      profile = reply.data;
      notice.textContent = '';
      lead.append(identity(),controls());
      view.append(sections());
      if (!pane) await showPane(['chat','directory'].includes(saved.pane) ? saved.pane : '');
      if (turn !== version) return;
      if (saved.focus && doc.activeElement === current) focusKey(saved.focus,current);
      if (Number.isFinite(saved.top)) root.scrollTop = saved.top;
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      ++version;
      clear();
      view.removeEventListener('click',click);
      view.removeEventListener('keydown',keydown);
      view.removeEventListener('focusin',remember);
      root.removeEventListener('scroll',remember);
      root.replaceChildren();
    }

    view.addEventListener('click',click);
    view.addEventListener('keydown',keydown);
    view.addEventListener('focusin',remember);
    root.addEventListener('scroll',remember);
    return {ready:update(ports.context),update,destroy};
  }

  window.AgentBoardArcadeHome = {mount};
})();
