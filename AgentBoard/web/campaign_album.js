'use strict';

window.AgentBoardCampaignAlbum = (() => {
  const errors = {
    forbidden: '当前视角无权查看或更改纪念册。',
    stale: '原档或见证权限已变化，这条结局暂不可用。',
    conflict: '档案版本已变化，请刷新并重新预览。',
    duplicate: '这条结局已经确认，请刷新共同经历。',
    storage: '保存结果尚未核实，请重试。',
    timeout: '请求超时，请重试。',
    busy: '档案正在使用，请稍后重试。',
    unavailable: '暂时无法连接工作台，请重试。'
  };
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const exact = (row, fields) => row && typeof row === 'object' && !Array.isArray(row)
    && Object.keys(row).length === fields.length && fields.every(k => Object.hasOwn(row, k));
  const reference = ref => exact(ref, ['memory_id', 'rev']) && positive(ref.memory_id) && positive(ref.rev);
  const text = s => typeof s === 'string' && !!s && !/[\0\uD800-\uDFFF]/u.test(s);
  // Match Python str.strip() without changing the underlying ID.
  const memberId = id => text(id) && id !== '我' && !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$/u.test(id);
  const snapshot = ['archive_id', 'rev', 'stamp', 'ruleset', 'won', 'witnesses', 'at'];
  const ending = row => (row.ruleset === 'classic' ? '经典跑团' : 'PF2e')
    + (row.won ? ' · 冒险成功。' : ' · 冒险未成功。');
  const same = (a, b) => snapshot.every(k => k === 'witnesses'
    ? a.witnesses.length === b.witnesses.length && a.witnesses.every((m, i) => m === b.witnesses[i])
    : a[k] === b[k]);
  const time = new Intl.DateTimeFormat('zh-CN', {dateStyle: 'medium', timeStyle: 'short'});

  function mount(root, ports) {
    const element = (tag, cls, content) => {
      const node = root.ownerDocument.createElement(tag);
      if (cls) node.className = 'ca-' + cls;
      if (content !== undefined) node.textContent = content;
      return node;
    };
    const shell = element('section');
    shell.className = 'campaign-album';
    shell.setAttribute('aria-label', '跑团纪念册');
    const actions = new Map();
    const labels = new Map();
    let member, locator, saved, trail, revision = 0, destroyed = false;
    const click = event => {
      if (event.target.disabled || event.detail > 1) return;
      actions.get(event.target)?.();
    };
    shell.addEventListener('click', click);
    root.replaceChildren(shell);

    function button(label, run, cls = 'button') {
      const node = element('button', cls, label);
      node.type = 'button';
      actions.set(node, run);
      return node;
    }

    function focus(node) {
      node.tabIndex = -1;
      node.focus();
    }

    function valid(row, kind) {
      const fields = kind === 'candidates' ? snapshot : snapshot.concat(kind === 'list' ? ['body', 'ref'] : ['body']);
      return exact(row, fields) && text(row.archive_id) && /^[0-9a-f]{32}$/.test(row.archive_id)
        && text(row.stamp) && /^[0-9a-f]{64}$/.test(row.stamp)
        && positive(row.rev) && Number.isSafeInteger(row.at) && row.at >= 0
        && ['classic', 'pf2e'].includes(row.ruleset) && typeof row.won === 'boolean'
        && Array.isArray(row.witnesses) && row.witnesses.length >= 2 && row.witnesses.length <= 12
        && new Set(row.witnesses).size === row.witnesses.length && row.witnesses.every(id => labels.has(id))
        && (kind === 'candidates' || row.body === ending(row))
        && (kind !== 'list' || reference(row.ref) && (!member || row.witnesses.includes(member)));
    }

    function frame(notice = '', loading = false) {
      actions.clear();
      const wrap = element('div', 'wrap');
      const heading = element('div', 'head');
      heading.append(element('h2', 'title', '跑团纪念册'), button('刷新', () => load()));
      const tabs = element('div', 'tabs');
      for (const [label, mode] of [['待确认', false], ['共同经历', true]]) {
        const tab = button(label, () => start(mode), 'tab');
        tab.setAttribute('aria-pressed', String(saved === mode));
        tabs.append(tab);
      }
      wrap.append(heading, element('p', 'hint', '房主确认后，只有见证成员能回忆这段结局。有其他成员在场时会隐藏。'), tabs);
      if (saved && (member || locator)) {
        const filter = element('div', 'head');
        filter.append(element('strong', '', member ? labels.get(member) + ' 见证的经历' : '指定的共同经历'),
          button('查看全部', () => start(true, null)));
        wrap.append(filter);
      }
      if (notice) {
        const status = element('p', 'status', notice);
        status.setAttribute('role', 'status');
        wrap.append(status);
      }
      const body = element('div', 'content');
      wrap.append(body);
      if (loading) for (const node of actions.keys()) node.disabled = true;
      shell.setAttribute('aria-busy', String(loading));
      shell.replaceChildren(wrap);
      return body;
    }

    function problem(code, retry, notice = '') {
      const body = frame(notice);
      const alert = element('p', 'error', Object.hasOwn(errors, code) ? errors[code] : '无法核实这项操作，请刷新后重试。');
      alert.setAttribute('role', 'alert');
      body.append(alert);
      if (retry && ['busy', 'storage', 'timeout', 'unavailable'].includes(code)) {
        body.append(button('重试', retry, 'primary'));
      } else {
        body.append(button('重新加载', () => load(), 'soft'));
      }
      focus(alert);
    }

    async function send(command, accept, notice = '') {
      const token = ++revision;
      const retry = () => send(command, accept, notice);
      frame(notice || (command.request_id ? '正在核实并保存…' : '正在核实来源…'), true);
      let reply;
      try {
        reply = await (command.target ? ports.navigate(command) : ports.request(command));
      } catch {
        if (token === revision) problem('unavailable', retry, notice);
        return;
      }
      if (token !== revision) return;
      if (!reply || typeof reply.ok !== 'boolean') return problem('unavailable', retry, notice);
      if (!reply.ok) return problem(reply.error?.code, retry, notice);
      return accept(reply.data);
    }

    function write(verb, payload, rev, accept) {
      let id;
      try {
        id = ports.newRequestId();
      } catch {
        return problem('unavailable', () => write(verb, payload, rev, accept));
      }
      if (typeof id !== 'string' || !/^[A-Za-z0-9._-]{8,96}$/.test(id)) return problem('invalid');
      return send({action: 'campaign_album.' + verb, payload, expected_rev: rev, request_id: id}, accept);
    }

    function decision(row, remove) {
      const body = frame();
      const panel = element('div', 'decision');
      const title = element('h3', '', remove ? '遗忘这段共同经历？' : '预览公开结局');
      const controls = element('div', 'controls');
      const back = button('取消', () => load('', row.archive_id));
      const commit = () => {
        if (remove) {
          return write('forget', {ref: row.ref}, row.ref.rev, receipt => {
            if (!exact(receipt, ['id', 'rev', 'deleted']) || receipt.deleted !== true
                || receipt.id !== row.ref.memory_id || receipt.rev !== row.ref.rev + 1) return problem('stale');
            return start(true, member, '已遗忘这段共同经历。战役原档已保留。');
          });
        }
        return write('confirm', {archive_id: row.archive_id, stamp: row.stamp}, row.rev, result => {
          if (!valid(result, 'list') || !same(result, row)) return problem('stale');
          return start(true, null, '已记为共同经历。见证成员重聚时可以回忆。');
        });
      };
      controls.append(back, button(remove ? '确认遗忘' : '确认纪念', commit, remove ? 'danger' : 'primary'));
      panel.append(title, describe(row, true),
        element('p', 'hint', remove ? '所有见证成员都将遗忘这段经历。战役原档不受影响。'
          : '只记住上面的结局，不会带入剧情、私骰或个人笔记。'), controls);
      body.append(panel);
      focus(title);
    }

    function describe(row, detail = false) {
      const info = element('div', 'info');
      const date = new Date(row.at * 1000);
      const when = Number.isNaN(date.valueOf()) ? '时间超出显示范围' : time.format(date);
      const id = row.archive_id;
      const branch = detail ? id : id.slice(0, 8) + '…' + id.slice(-4);
      const meta = element('p', 'meta');
      meta.append(element('span', '', when + ' · 版本 ' + row.rev), element('span', '', '分支 ' + branch));
      info.append(element('p', 'result', row.body || ending(row)), meta);
      const who = element('div', 'people');
      who.append(element('span', 'hint', '见证成员'));
      for (const id of row.witnesses) {
        const label = labels.get(id);
        who.append(saved && !detail
          ? button(label, () => send({target: 'member_home', member: id}, () => load()), 'person')
          : element('span', 'name', label));
      }
      info.append(who);
      return info;
    }

    function render(rows, next, notice, restore) {
      const body = frame(notice);
      const list = element('ol', 'rows');
      let target;
      for (const row of rows) {
        const item = element('li', 'row');
        const control = saved ? button('遗忘', () => decision(row, true), 'forget')
          : button('预览结局', () => send({action: 'campaign_album.preview', payload: {archive_id: row.archive_id}}, event => {
            if (!valid(event, 'preview') || !same(event, row)) return problem('conflict');
            decision(event, false);
          }), 'soft');
        item.append(describe(row), control);
        if (restore === row.archive_id) target = control;
        list.append(item);
      }
      if (rows.length) body.append(list);
      else body.append(element('p', 'empty', saved ? '暂无可查看的共同经历。原档缺失或授权变化时，经历会隐藏。'
        : '暂无待确认的结局。战役须已结束，且至少有两位不同的 AI 成员共同见证。'));
      const pages = element('div', 'controls');
      if (!locator && trail.length > 1) pages.append(button('上一页', () => { trail.pop(); return load(); }));
      if (!locator && next) pages.append(button('下一页', () => { trail.push(next); return load(); }, 'soft'));
      if (pages.childElementCount) body.append(pages);
      if (target) target.focus();
      else if (restore !== false) focus(body);
    }

    function load(notice = '', restore) {
      const verb = saved ? 'list' : 'candidates';
      const payload = {};
      if (saved && member) payload.member = member;
      if (trail.at(-1)) payload.cursor = trail.at(-1);
      return send({action: 'campaign_album.' + verb, payload}, data => {
        if (!exact(data, ['items', 'next_cursor']) || !Array.isArray(data.items) || data.items.length > 10
            || !data.items.every(row => valid(row, verb))) return problem('stale', null, notice);
        const {items, next_cursor: next} = data;
        if (next !== null && (!text(next) || [...next].length > 2048 || !items.length || trail.includes(next))) {
          return problem('stale', null, notice);
        }
        if (saved && locator) {
          const match = items.find(item => item.ref.memory_id === locator.memory_id);
          if (match && match.ref.rev === locator.rev) return render([match], null, notice, restore);
          if (!match && next && items.at(-1).ref.memory_id > locator.memory_id) {
            trail.push(next);
            return load(notice, restore);
          }
          return problem('stale');
        }
        render(items, next, notice, restore);
      }, notice);
    }

    function start(mode, filter = member, notice = '') {
      saved = mode;
      member = mode ? filter : null;
      locator = null;
      trail = [null];
      return load(notice);
    }

    function update(context) {
      if (destroyed) return;
      ++revision;
      actions.clear();
      labels.clear();
      shell.replaceChildren();
      const counts = new Map();
      const members = context?.members;
      if (Array.isArray(members)) {
        for (const m of members) {
          if (m?.enabled === true && memberId(m.id) && text(m.name) && [...m.name].length <= 300) {
            counts.set(m.name, (counts.get(m.name) || 0) + 1);
            labels.set(m.id, m.name);
          }
        }
      }
      for (const [id, name] of labels) {
        if (counts.get(name) > 1) labels.set(id, name + '（' + id + '）');
      }
      member = context?.member;
      locator = context?.ref;
      saved = !!(member || locator);
      trail = [null];
      if (!Array.isArray(members) || labels.size !== members.length
          || member !== null && !labels.has(member) || locator !== null && !reference(locator)
          || !Number.isSafeInteger(context.revision) || context.revision < 0) {
        shell.append(element('p', 'error', '当前成员或权限已变化，请重新打开纪念册。'));
        return;
      }
      return load('', false);
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      ++revision;
      actions.clear();
      labels.clear();
      shell.removeEventListener('click', click);
      shell.remove();
    }

    return {ready: Promise.resolve(update(ports.context)), update, destroy};
  }

  return {mount};
})();
