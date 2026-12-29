/* AB6 public member page. The host owns routes, settings and external focus. */
(() => {
  'use strict';

  const games = new Map([['wolf','狼人杀'], ['millions','百万美金'], ['beacon','灯塔接力']]);
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const validRef = ref => positive(ref?.memory_id) && positive(ref.rev);
  const publicRef = ({memory_id,rev}) => ({memory_id,rev});
  const memberId = id => typeof id === 'string' && !!id && id !== '我' &&
    !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$|[\0\ud800-\udfff]/u.test(id);
  const validPerson = m => m?.enabled === true && memberId(m.id) && typeof m.name === 'string' &&
    !!m.name && typeof m.eligible === 'boolean';
  const event = row => validRef(row?.ref) && typeof row.body === 'string' && !!row.body &&
    Number.isSafeInteger(row.at) && row.at >= 0;

  // Names are display-only. Disambiguate locally without printing the underlying keys.
  function directory(members) {
    const people = new Map(), totals = new Map(), order = new Map();
    for (const {id,name,avatar,eligible} of members.filter(validPerson)) {
      people.set(id, {id,name,avatar,eligible});
      totals.set(name, (totals.get(name) || 0) + 1);
    }
    for (const item of people.values()) {
      const n = (order.get(item.name) || 0) + 1;
      order.set(item.name, n);
      item.label = totals.get(item.name) > 1 ? item.name + ' · ' + n : item.name;
    }
    return people;
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    const actions = new Map();
    let generation = 0, disposed = false, navigating = false, returnTo = null;
    let people = new Map(), selected = null;

    function el(tag, cls, ...content) {
      const node = doc.createElement(tag);
      if (cls) node.className = cls;
      for (const part of content) if (part != null) node.append(part);
      return node;
    }
    const box = (cls, ...children) => el('div', cls, ...children);
    const hint = text => el('p', 'mh-hint', text);
    const title = text => el('h3', 'mh-title', text);
    const body = text => el('p', 'mh-body', text);

    function button(label, action, cls = '') {
      const control = el('button', 'mh-button ' + cls, label);
      control.type = 'button';
      actions.set(control, action);
      return control;
    }

    const link = (label, intent, cls) => button(label, () => navigate(intent), cls);
    const shell = box('mh-shell');
    const view = el('section', 'member-home', shell);
    view.setAttribute('aria-label', '成员主页');
    const tools = box('mh-tools');
    const notice = box('mh-notice');
    notice.setAttribute('role', 'status');
    const content = box('mh-content');
    shell.append(tools, notice, content);
    root.replaceChildren(view);

    function click(e) {
      const control = e.target.closest('button');
      if (!disposed && !control?.disabled) actions.get(control)?.(control);
    }

    function reset(message = '') {
      const focused = view.contains(doc.activeElement);
      actions.clear();
      navigating = false;
      tools.replaceChildren(link('返回', {target:'close'}, 'mh-back'));
      content.replaceChildren();
      notice.textContent = message;
      if (focused) tools.children[0].focus({preventScroll:true});
    }

    function failed(code, retry) {
      ++generation;
      const denied = code === 'forbidden' || code === 'stale';
      reset(denied ? '当前无法查看此内容。' : '暂时不可用');
      if (denied) {
        people.clear();
        returnTo = null;
      }
      notice.append(button('重试', retry));
    }

    async function navigate(intent) {
      if (navigating || disposed) return;
      const switching = intent.target === 'member_home';
      const leaving = intent.target === 'close';
      if (switching || leaving) {
        ++generation;
        reset(leaving ? '正在返回…' : '正在切换成员…');
      }
      const turn = generation;
      navigating = true;
      let reply;
      try {
        reply = await ports.navigate(intent);
      } catch {
        reply = {ok:false};
      }
      // The host can update or unmount us inside navigate, even before it resolves.
      if (turn !== generation) return;
      navigating = false;
      if (reply?.ok !== true) {
        const code = reply?.error?.code;
        if (switching || leaving) {
          failed(code, () => navigate(intent));
        } else if (code === 'forbidden' || code === 'stale') {
          failed(code, () => load(selected));
        } else {
          notice.textContent = '暂时不可用，请稍后再试。';
        }
      } else if (switching) {
        await load(intent.member);
      }
    }

    function avatar(person) {
      const initial = Array.from(person.name)[0];
      const frame = el('span', 'mh-avatar', initial);
      frame.setAttribute('aria-hidden', 'true');
      const version = person.avatar;
      if (typeof version === 'string' && version && !/[\0\ud800-\udfff]/u.test(version)) {
        const img = el('img');
        img.alt = '';
        img.loading = 'lazy';
        img.onerror = () => frame.replaceChildren(initial);
        img.src = '/api/avatar?agent=' + encodeURIComponent(person.id) + '&v=' + encodeURIComponent(version);
        frame.replaceChildren(img);
      }
      return frame;
    }

    function date(at) {
      const d = new Date(at * 1000);
      if (!Number.isFinite(d.getTime())) return null;
      const time = el('time', 'mh-hint', d.toLocaleString('zh-CN',
        {year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}));
      time.dateTime = d.toISOString();
      return time;
    }

    function choices(current) {
      const list = box('mh-list');
      for (const person of people.values()) {
        if (current === person.id) continue;
        const entry = button(avatar(person), () => {
          if (current === null) returnTo = {id:person.id, top:root.scrollTop};
          navigate({target:'member_home',member:person.id});
        }, 'mh-person');
        entry.append(el('bdi','',person.label));
        if (!person.eligible) entry.append(el('span','mh-hint','暂时不可用'));
        list.append(entry);
        if (current === null && returnTo?.id === person.id) returnTo.focus = entry;
      }
      return list;
    }

    function showDirectory(members) {
      people = directory(members);
      content.append(el('h2','mh-name','成员'));
      if (people.size) content.append(choices(null));
      else content.append(hint('暂无可查看的成员。'));
      if (returnTo) {
        root.scrollTop = returnTo.top;
        returnTo.focus?.focus({preventScroll:true});
        returnTo = null;
      }
    }

    function more(rows, render, count = 1) {
      const list = box('mh-records', ...rows.slice(0, count).map(render));
      if (rows.length > count) {
        list.append(el('details', 'mh-more', el('summary', '', '查看更多'),
          ...rows.slice(count).map(render)));
      }
      return list;
    }

    function showProfile(data, member) {
      const person = data.member;
      const known = people.get(member);
      const name = known?.name === person.name ? known.label : person.name;
      if (known && people.size > 1) {
        tools.append(el('details','mh-picker', el('summary','','切换成员'), choices(member)));
      }
      const nickname = el('h2','mh-name',name);
      const bio = box('mh-bio', nickname, hint(person.eligible ? '可入席' : '暂时不可用'));
      if (Array.from(name).length > 36) {
        nickname.className = 'mh-name mh-short';
        let expanded = false;
        const toggle = button('展开全名', control => {
          expanded = !expanded;
          nickname.className = expanded ? 'mh-name' : 'mh-name mh-short';
          control.textContent = expanded ? '收起全名' : '展开全名';
          control.setAttribute('aria-expanded', String(expanded));
        });
        toggle.setAttribute('aria-expanded', 'false');
        bio.append(toggle);
      }
      const identity = box('mh-identity', avatar(person), bio,
        link('查看角色卡', {target:'card',member}, 'mh-card'));
      const lead = box('mh-lead', identity);
      const history = box('mh-history');
      content.append(lead);
      const unavailable = [];
      function rows(key, label, limit, valid) {
        const items = data[key];
        if (!Array.isArray(items)) {
          unavailable.push(label);
          return [];
        }
        return items.slice(0, limit).filter(valid);
      }

      const posts = rows('activity', '最近动态', 5, p => event(p) && p.author === member && positive(p.id));
      if (posts.length) {
        const heading = box('mh-line', title('最近动态'), link('去散场', {target:'afterparty'}));
        lead.append(el('section','mh-news', heading,
          more(posts, p => box('mh-item', body(p.body), date(p.at)))));
      }

      const pledges = rows('pledges', '待兑现约定', 3, p => positive(p?.id) &&
        (p.status === 'open' && p.room === null || p.status === 'bound' && positive(p.room)));
      if (pledges.length) {
        const heading = box('mh-line', title('待兑现约定'), link('查看约定', {target:'pledges',member}));
        content.append(el('section', 'mh-pledges', heading, more(pledges, p => {
          const open = p.status === 'open';
          const state = open ? '等待原班重聚' : '已开局 · #' + p.room;
          const action = open && person.eligible ? link('准备再战', {target:'lobby',id:p.id}, 'mh-primary') : null;
          return box('mh-line mh-item', box('', el('strong','','灯塔接力 · 点亮三座灯塔'),
            hint('约定 #' + p.id + ' · ' + state)), action);
        })));
      }

      const campaigns = rows('campaigns', '共同经历', 3, c => event(c) &&
        ['classic','pf2e'].includes(c.ruleset) && typeof c.won === 'boolean');
      if (campaigns.length) {
        history.append(el('section','mh-section', title('共同经历'), more(campaigns, c =>
          box('mh-item', body(c.body), box('mh-line', date(c.at),
            link('查看纪念册', {target:'campaign_album',member,ref:publicRef(c.ref)}))))));
      }

      const companions = rows('relationships', '常互动成员', 3, r =>
        memberId(r?.peer) && r.peer !== member && positive(r.shared_games));
      if (companions.length) {
        const group = el('section','mh-section', title('常互动成员'));
        for (const {peer,shared_games} of companions) {
          const other = people.get(peer);
          const relation = link(other ? avatar(other) : null,
            {target:'relationship_story',member,peer}, 'mh-person');
          relation.append(el('bdi','',other?.label || '同桌成员'),
            el('span','mh-hint','共同游戏 ' + shared_games + ' 局'));
          group.append(relation);
        }
        history.append(group);
      }

      const records = rows('games', '游戏记录', 5, g => event(g) && games.has(g.game_type) && positive(g.room));
      if (records.length) {
        history.append(el('section','mh-section mh-games', title('游戏记录'), more(records, g =>
          box('mh-item', box('mh-line', el('strong','',games.get(g.game_type) + ' · #' + g.room), date(g.at)),
            body(g.body), link('查看原局', {target:'source',ref:publicRef(g.ref)})), 2)));
      }
      if (history.children.length) content.append(history);
      if (unavailable.length) {
        const retry = button('重试', control => load(member, control));
        content.append(box('mh-retry', hint(unavailable.join('、') + '暂时不可用'), retry));
      } else if (!posts.length && !pledges.length && !history.children.length) {
        content.append(hint('还没有公开动态、约定或共同经历。'));
      }
    }

    async function load(member, retry) {
      if (retry && navigating) return;
      selected = member;
      const turn = ++generation;
      if (retry) {
        retry.disabled = true;
        retry.textContent = '正在重试…';
      } else {
        reset('正在读取成员资料…');
      }
      const command = member === null ? {action:'member_home.directory',payload:{}} :
        {action:'member_home.get',payload:{member}};
      let reply;
      try {
        reply = await ports.request(command);
      } catch {
        reply = {ok:false};
      }
      if (turn !== generation) return;
      const data = reply?.data;
      if (reply?.ok !== true || (member === null ? !Array.isArray(data?.members) :
          !validPerson(data?.member) || data.member.id !== member)) {
        failed(reply?.error?.code, () => load(member));
        return;
      }
      reset();
      if (member === null) showDirectory(data.members);
      else showProfile(data, member);
      if (retry && !view.contains(doc.activeElement)) tools.children[0].focus({preventScroll:true});
    }

    async function update(next) {
      if (disposed) return;
      people = new Map();
      if (next?.member !== null && !memberId(next?.member)) {
        failed('forbidden', () => navigate({target:'close'}));
        return;
      }
      if (Array.isArray(next.members)) people = directory(next.members);
      return load(next.member);
    }

    function destroy() {
      if (disposed) return;
      disposed = true;
      ++generation;
      actions.clear();
      people.clear();
      selected = null;
      returnTo = null;
      view.removeEventListener('click', click);
      root.replaceChildren();
    }

    view.addEventListener('click', click);
    return {ready:update(ports.context), update, destroy};
  }

  window.AgentBoardMemberHome = {mount};
})();
