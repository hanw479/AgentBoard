/* Local workspace only. The host owns permission checks, invitations and the final deal. */
(() => {
  'use strict';

  const errors = {
    forbidden: '当前视角无法查看这份约定。',
    stale: '原局或邀约已失效，请重新选择。',
    conflict: '约定有变化，请刷新后再核对。',
    duplicate: '这项操作已经完成，请刷新查看。',
    limit: '已达邀约上限，请稍后再试。',
    cancelled: '操作已取消，请重新核对约定。',
    not_ready: '约定状态有变化，请重新核对。',
    selection_changed: '原班阵容已变化。换人请另开普通局。',
    invalid: '内容无法核对，请重新加载。',
    busy: '工作台正忙，请稍后重试。',
    storage: '暂时无法确认保存结果，请重试。',
    timeout: '工作台响应超时，请重试。',
    unavailable: '暂时无法连接工作台，请重试。'
  };
  class Failure extends Error {}
  const valid = condition => { if (!condition) throw new Failure('invalid'); };
  const exact = (value, keys) => value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value, k));
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const lights = n => Number.isInteger(n) && n >= 0 && n <= 3;
  const ticket = t => exact(t, ['id', 'rev']) && positive(t.id) && positive(t.rev);
  const ref = r => exact(r, ['memory_id', 'rev']) && positive(r.memory_id) && positive(r.rev);
  const sameRef = (a, b) => a?.memory_id === b.memory_id && a.rev === b.rev;
  const sameTicket = (a, b) => a.id === b.id && a.rev === b.rev;

  function checkOrigin(value, member) {
    valid(exact(value, ['ref', 'room', 'members', 'host', 'lit']) && ref(value.ref)
      && positive(value.room) && lights(value.lit) && typeof value.host === 'boolean');
    const team = value.members;
    valid(Array.isArray(team) && team.length >= 2 && team.length + Number(value.host) <= 6
      && new Set(team).size === team.length && (!member || team.includes(member))
      && team.every(id => typeof id === 'string' && id && id !== '我'
        && !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$|[\0\ud800-\udfff]/u.test(id)));
  }

  function checkPledge(item, member) {
    valid(exact(item, ['id', 'rev', 'source', 'goal', 'invite', 'status', 'room', 'lit', 'won'])
      && positive(item.id) && positive(item.rev) && ticket(item.invite) && item.goal === 'all_lit');
    checkOrigin(item.source, member);
    const {room, lit, won, status} = item;
    valid(room === null || (positive(room) && room > item.source.room));
    if (status === 'fulfilled' || status === 'missed') {
      valid(room !== null && lights(lit) && won === (lit >= 2) && (status === 'fulfilled') === (lit === 3));
    } else {
      valid(lit === null && won === null && (status === 'cancelled' || status === (room ? 'bound' : 'open')));
    }
  }

  function unpack(response) {
    if (response?.ok === false) throw new Failure(response.error?.code);
    valid(exact(response, ['ok', 'data']) && response.ok === true);
    return response.data;
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    const element = (tag, className, text) => {
      const node = doc.createElement(tag);
      node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    const line = text => element('p', 'pl-note', text);
    const shell = element('section', 'pledges');
    shell.setAttribute('aria-label', '再战约定');
    const body = element('div', 'pl-shell');
    const notice = element('p', 'pl-notice');
    notice.setAttribute('role', 'status');
    shell.append(notice, body);
    root.replaceChildren(shell);

    let generation = 0, busy = false, destroyed = false;
    let member, selected, names, pages, history;
    const parked = new Set();
    const actions = new Map();
    function click(event) {
      if (!busy && !destroyed) actions.get(event.target)?.();
    }
    shell.addEventListener('click', click);

    function button(label, action, kind = '') {
      const node = element('button', 'pl-button ' + kind, label);
      node.type = 'button';
      actions.set(node, action);
      return node;
    }

    function clear(text = '') {
      actions.clear();
      body.replaceChildren();
      notice.textContent = text;
    }

    // Each context update retires all callbacks, including prefill -> lobby continuations.
    async function perform(operation, message) {
      const turn = ++generation;
      const current = () => !destroyed && turn === generation;
      busy = true;
      shell.setAttribute('aria-busy', 'true');
      for (const control of actions.keys()) control.disabled = true;
      notice.textContent = message;
      try {
        await operation(current);
      } catch (error) {
        if (!current()) return;
        const code = error instanceof Failure && Object.hasOwn(errors, error.message) ? error.message : 'unavailable';
        const retryable = ['busy', 'storage', 'timeout', 'unavailable'].includes(code);
        pages = null;
        clear();
        const warning = element('p', 'pl-warning', errors[code]);
        warning.setAttribute('role', 'alert');
        const retry = retryable
          ? button('重试', () => perform(operation, message), 'pl-primary')
          : button('重新加载', () => refresh(), 'pl-primary');
        body.append(warning, retry);
        if (retryable) body.append(button('刷新状态', () => refresh()));
        retry.focus();
      } finally {
        if (current()) {
          busy = false;
          shell.setAttribute('aria-busy', 'false');
          for (const control of actions.keys()) control.disabled = false;
        }
      }
    }

    async function read(kind, cursor = history[kind].at(-1)) {
      if (member !== null && !names.has(member)) throw new Failure('forbidden');
      const payload = member ? {member} : {};
      if (cursor) payload.cursor = cursor;
      const page = unpack(await ports.request({action: 'pledges.' + kind, payload}));
      valid(exact(page, ['items', 'next_cursor']) && Array.isArray(page.items) && page.items.length <= 10);
      const next = page.next_cursor;
      valid(next === null || (typeof next === 'string' && next && next !== cursor
        && [...next].length <= 2048 && !next.includes('\0')));
      let previous = Infinity;
      for (const item of page.items) {
        (kind === 'list' ? checkPledge : checkOrigin)(item, member);
        const source = kind === 'list' ? item.source : item;
        const key = kind === 'list' ? item.id : source.room;
        if (key >= previous) throw new Failure('stale');
        previous = key;
        if (!source.members.every(id => names.has(id))) throw new Failure('stale');
      }
      return page;
    }

    // A card may refer to an older round of the same game. The host revalidates
    // that exact memory. Find its game in descending, authorized options without
    // substituting a different memory when the owner accepts the challenge.
    async function locate(first, current, fromCard) {
      const target = selected;
      valid(ref(target));
      const match = first.items.find(item => sameRef(target, item.ref));
      const room = match?.room ?? unpack(await ports.sourceRoom()).room;
      if (!current()) return;
      valid(positive(room));
      let page = first;
      const cursors = [];
      for (;;) {
        if (page.items.some(item => item.room === room)) {
          const items = page.items.map(item => item.room === room ? {...item, ref:target} : item);
          return {options:{...page, items}, cursors, focus:'offer-' + room};
        }
        if (!fromCard) return null;  // Browsing another page is an explicit choice.
        const last = page.items.at(-1)?.room;
        const cursor = page.next_cursor;
        if (!last || last < room || !cursor || cursors.includes(cursor)) throw new Failure('stale');
        cursors.push(cursor);
        page = await read('options', cursor);
        if (!current()) return;
        if (!page.items.length || page.items[0].room >= last) throw new Failure('stale');
      }
    }

    function load(message = '', focus = '', fromCard = false) {
      pages = null;
      clear();
      return perform(async current => {
        const [list, options] = await Promise.all([read('list'), read('options')]);
        if (!current()) return;
        const found = selected && typeof ports.sourceRoom === 'function' ?
          await locate(options, current, fromCard) : null;
        if (!current()) return;
        if (found && fromCard) history.options = found.cursors;
        pages = {list, options:found?.options ?? options};
        draw('', fromCard && found ? found.focus : focus, message);
      }, '正在核对原局与约定…');
    }

    function refresh(message, focus = 'list') {
      history = {list: [], options: []};
      return load(message, focus, true);
    }

    function save(kind, item) {
      const create = kind === 'create';
      const command = {action: 'pledges.' + kind, payload: create ? {ref: item.ref} : {id: item.id}};
      if (!create) command.expected_rev = item.rev;
      // A lost reply retries this exact intent, not a second invitation.
      return perform(async current => {
        command.request_id ??= ports.newRequestId();
        valid(typeof command.request_id === 'string' && /^[A-Za-z0-9._-]{8,96}$/.test(command.request_id));
        const result = unpack(await ports.request(command));
        if (!current()) return;
        checkPledge(result, member);
        valid(create ? sameRef(result.source.ref, item.ref) : result.id === item.id && result.status === 'cancelled');
        const saved = result.status === 'open' ? '已保存约定。开局仍需到大厅确认。' : '已重新核对约定。';
        await refresh(create ? saved : '已取消约定并撤回邀约。');
      }, create ? '正在接受约定…' : '正在撤回邀约…');
    }

    function navigate(intent, item) {
      return perform(async current => {
        if (item) {
          const plan = unpack(await ports.request({action: 'pledges.prefill', payload: {id: item.id}}));
          if (!current()) return;
          const team = item.source.members;
          valid(exact(plan, ['id', 'invite', 'members', 'host']) && plan.id === item.id
            && ticket(plan.invite) && sameTicket(plan.invite, item.invite) && plan.host === item.source.host
            && Array.isArray(plan.members) && plan.members.length === team.length
            && new Set(plan.members).size === team.length && team.every(id => plan.members.includes(id)));
        }
        const result = unpack(await ports.navigate(intent));
        if (current()) {
          valid(exact(result, []));
          notice.textContent = '';
        }
      }, item ? '正在核对原班阵容…' : '正在打开…');
    }

    function row(...children) {
      const group = element('div', 'pl-row');
      group.append(...children);
      return group;
    }

    function lamps(count) {
      const group = element('span', 'pl-lamps');
      group.setAttribute('aria-hidden', 'true');
      for (let i = 0; i < 3; i++) group.append(element('i', i < count ? 'pl-lit' : ''));
      return group;
    }

    function status(item) {
      switch (item.status) {
        case 'open': return parked.has(item.id)
          ? ['已搁置', '本页暂时收起，邀约仍按原期限有效。']
          : ['已接受', '等房主确认开局。换人或加入访客请另开普通局。'];
        case 'bound': return ['已绑定', '等待这一局正常结束后结算。'];
        case 'fulfilled': return ['已达成', '三轮全部点亮，兑现约定。'];
        case 'missed': return ['未达成', item.won ? '赢了游戏，还差一座才兑现。' : '本局未获胜，三座全亮的目标也未达成。'];
        case 'cancelled': return item.room
          ? ['未结算', '对局提前结束或结算不完整，本次不计分。']
          : ['已取消', '邀约已撤回或失效。'];
      }
    }

    function entry(kind, item, prompt) {
      const option = kind === 'options';
      const source = option ? item : item.source;
      const key = option ? 'offer-' + source.room : 'pledge-' + item.id;
      const active = sameRef(selected, source.ref);
      const card = element('article', 'pl-entry' + (active ? ' pl-selected' : ''));
      const title = element('h4', 'pl-title', option ? '第 ' + source.room + ' 局' : '三座全亮');
      const who = source.members.map(id => names.get(id)).join('、');
      const seats = element('p', 'pl-seats', who + (source.host ? ' · 房主入席' : ' · 房主旁观'));
      const controls = row();
      const ask = () => draw(key, key);
      if (active) card.append(line('当前选中的原局'));
      if (option) {
        card.append(row(title, lamps(source.lit), line('上局点亮 ' + source.lit + ' / 3')), seats);
        if (prompt !== key) controls.append(button('发起挑战', ask, 'pl-soft'));
      } else {
        const [state, reason] = status(item);
        const place = '房主发起 · 原局 ' + source.room + (item.room ? ' → 再战 ' + item.room : '');
        card.append(row(title, element('strong', 'pl-state', state)), line(place), seats);
        if (item.lit !== null) {
          card.append(row(lamps(item.lit), element('strong', 'pl-score', '点亮 ' + item.lit + ' / 3')), line(reason),
            line('与成员分享成绩前，请另行确认新局共同经历。'));
        } else {
          card.append(line(reason));
        }
        if (item.status === 'open' && prompt !== key) {
          if (parked.has(item.id)) {
            controls.append(button('恢复约定', () => {
              parked.delete(item.id);
              load('已重新核对约定。', key);
            }, 'pl-soft'));
          } else {
            controls.classList.add('pl-open-actions');
            controls.append(button('去大厅确认', () => navigate({target: 'lobby', id: item.id}, item), 'pl-primary'),
              button('先搁置', () => {
                parked.add(item.id);
                draw('', key);
              }), button('取消约定', ask));
          }
        }
      }
      if (prompt === key) {
        card.append(line(option ? '房主发起并接受邀约，稍后在大厅开局。' : '取消会同时撤回原邀约。'));
        controls.append(button(option ? '接受约定' : '确认取消', () => save(option ? 'create' : 'cancel', item),
          option ? 'pl-primary' : 'pl-danger'), button(option ? '暂不接受' : '保留约定', () => draw('', key)));
      } else {
        controls.append(button('查看原局', () => navigate({target: 'source', ref: source.ref})));
      }
      card.append(controls);
      return {card, key, control: controls.firstElementChild};
    }

    function draw(prompt, focus, message = '') {
      clear(message);
      const title = element('h2', 'pl-heading', '再战约定');
      const intro = row(title, button('刷新', () => refresh()),
        button('普通邀约', () => navigate({target: 'afterparty'}), 'pl-soft'));
      intro.classList.add('pl-intro');
      const goal = element('div', 'pl-goal');
      goal.append(lamps(3), element('strong', 'pl-title', '灯塔接力 · 三座全亮'),
        line('原班再战。亮两座获胜，全亮才兑现。'));
      body.append(intro, goal);
      if (member) body.append(line('只看 ' + names.get(member) + ' 参与的对局'));
      const columns = element('div', 'pl-columns');
      let target;
      for (const kind of ['list', 'options']) {
        const records = pages[kind];
        const option = kind === 'options';
        const column = element('section', 'pl-column');
        const label = element('h3', 'pl-subtitle', option ? '从原局发起' : '我的约定');
        label.tabIndex = -1;
        column.append(label);
        if (focus === kind) target = label;
        if (!records.items.length) {
          const empty = line(option ? '暂无可用原局。请先确认一局正常结束、没有访客的灯塔共同经历。'
            : '还没有约定。选择一局已确认的灯塔接力，邀请原班成员再战。');
          empty.classList.add('pl-empty');
          column.append(empty);
        }
        for (const item of records.items) {
          const {card, key, control} = entry(kind, item, prompt);
          column.append(card);
          if (focus === key) target = control;
        }
        const pager = row();
        const turn = forward => {
          if (forward) history[kind].push(records.next_cursor);
          else history[kind].pop();
          return load('', kind);
        };
        if (history[kind].length) pager.append(button('上一页', () => turn(false)));
        if (records.next_cursor) pager.append(button('下一页', () => turn(true)));
        if (pager.firstElementChild) column.append(pager);
        columns.append(column);
      }
      body.append(columns);
      target?.focus();
    }

    function update(next) {
      if (destroyed) return;
      member = next.member;
      selected = next.ref;
      parked.clear();
      names = new Map();
      const seen = new Set(), repeated = new Set();
      for (const {id, name, enabled} of next.members) {
        if (enabled !== true) continue;
        if (seen.has(name)) repeated.add(name);
        seen.add(name);
        names.set(id, name);
      }
      for (const [id, name] of names) {
        if (repeated.has(name)) names.set(id, name + '（' + id + '）');
      }
      return refresh('', '');
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      generation++;
      shell.removeEventListener('click', click);
      clear();
      names.clear();
      parked.clear();
      pages = history = member = selected = null;
      root.replaceChildren();
    }

    return {ready: update(ports.context), update, destroy};
  }

  window.AgentBoardPledges = {mount};
})();
