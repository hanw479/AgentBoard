/* AB6-R1. This view owns no model, storage, route or workspace identity. */
(() => {
  'use strict';

  const labels = {
    predicting: '猜一猜', running: '独立作答中', failed: '还有人未完成',
    revealed: '答案揭晓', cancelled: '本轮已取消'
  };
  const errors = {
    invalid: '选项无效', timeout: '作答超时', unavailable: '未收到有效回复',
    stale: '席位已失效', cancelled: '已取消', limit: '已达调用上限'
  };
  const failures = {
    forbidden: '当前没有查看权限。', stale: '这一轮已失效，请重新选人。',
    selection_changed: '成员已变更，请重新选人。', conflict: '进度已变化，请刷新本轮。',
    not_ready: '本轮已进入下一阶段，请刷新。', busy: '已有一轮进行中，请查看进度。',
    invalid: '提交内容无效，请重新核对。', limit: '已达调用上限，请查看本轮进度。'
  };

  const exact = (obj, keys) => obj && typeof obj === 'object' && !Array.isArray(obj) &&
    Object.keys(obj).length === keys.length && keys.every(k => Object.hasOwn(obj, k));
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const text = (s, max) => typeof s === 'string' && s && !s.includes('\0') && [...s].length <= max;
  const key = s => typeof s === 'string' && /^[A-Za-z0-9_-]{1,48}$/.test(s);
  const roundId = s => typeof s === 'string' && /^[0-9a-f]{32}$/.test(s);
  const unique = rows => new Set(rows).size === rows.length;
  const same = (a, b) => a.length === b.length && a.every((x, i) => b[i] === x);

  function validQuestion(q) {
    return exact(q, ['id','version','text','options']) && key(q.id) && q.version === 'v1' &&
      text(q.text, 160) && Array.isArray(q.options) && q.options.length >= 2 && q.options.length <= 6 &&
      q.options.every(o => exact(o, ['id','text']) && key(o.id) && text(o.text, 80)) &&
      unique(q.options.map(o => o.id));
  }

  function validCatalog(data) {
    return exact(data, ['members','questions','active']) && (data.active === null || roundId(data.active)) &&
      Array.isArray(data.members) && data.members.every(m =>
        exact(m, ['id','name','avatar','enabled','eligible']) && m.enabled === true && m.eligible === true &&
        text(m.id, Infinity) && m.id !== '我' &&
        !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$|[\0\ud800-\udfff]/u.test(m.id) && text(m.name, 300) &&
        (m.avatar === '' || text(m.avatar, 128))) && unique(data.members.map(m => m.id)) &&
      Array.isArray(data.questions) && data.questions.length >= 2 && data.questions.length <= 100 &&
      data.questions.every(validQuestion) && unique(data.questions.map(q => q.id));
  }

  function validResult(result, members, options) {
    const choices = rows => Array.isArray(rows) && rows.length === members.length &&
      rows.every((item, i) => exact(item, ['member','option_id']) && item.member === members[i] &&
        options.some(o => o.id === item.option_id));
    if (!exact(result, ['answers','predictions','hits','total','pairs']) ||
        !choices(result.answers) || !choices(result.predictions) || result.total !== members.length ||
        !count(result.hits) || result.hits > result.total || !Array.isArray(result.pairs)) return false;
    let index = 0;
    return members.every((a, i) => members.slice(i + 1).every(b => {
      const pair = result.pairs[index++];
      return exact(pair, ['first','second','same']) && pair.first === a && pair.second === b &&
        typeof pair.same === 'boolean';
    })) && index === result.pairs.length;
  }

  function validRound(data, catalog, command, previous) {
    if (!exact(data, ['round_id','rev','question','members','status','progress','result','usage']) ||
        !roundId(data.round_id) || !count(data.rev) || !data.rev || !validQuestion(data.question) ||
        typeof data.status !== 'string' || !Object.hasOwn(labels, data.status) ||
        !Array.isArray(data.members) || data.members.length < 2 || data.members.length > 6 ||
        !unique(data.members) || !data.members.every(id => catalog.members.some(m => m.id === id)) ||
        !exact(data.usage, ['calls','total_tokens']) || !count(data.usage.calls) ||
        !(data.usage.total_tokens === null || count(data.usage.total_tokens))) return false;

    const {members, question, progress, status} = data;
    const p = command.payload;
    const original = catalog.questions.find(q => q.id === question.id);
    if (!original || original.text !== question.text || original.options.length !== question.options.length ||
        !original.options.every((o, i) => o.id === question.options[i].id && o.text === question.options[i].text) ||
        (p.question_id && p.question_id !== question.id) || (p.members && !same(p.members, members)) ||
        (previous && !same(previous.members, members))) return false;
    if (command.action === 'chemistry.next') {
      if (data.round_id === p.round_id) return false;
    } else if (p.round_id && (p.round_id !== data.round_id ||
        (previous && (previous.question.id !== question.id || data.rev < previous.rev)))) return false;

    if (!Array.isArray(progress) || progress.length !== members.length || !progress.every((seat, i) =>
      exact(seat, ['member','status','attempt','error']) && seat.member === members[i] &&
      ['waiting','running','failed','done','cancelled'].includes(seat.status) &&
      [0,1,2].includes(seat.attempt) && (seat.error === null ||
        (typeof seat.error === 'string' && Object.hasOwn(errors, seat.error))))) return false;
    return status === 'revealed'
      ? progress.every(s => s.status === 'done') && validResult(data.result, members, question.options)
      : data.result === null;
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    const el = (tag, cls, value) => {
      const node = doc.createElement(tag);
      if (cls) node.className = 'chem-' + cls;
      if (value !== undefined) node.textContent = value;
      return node;
    };
    const panel = el('section', 'panel');
    const title = el('h2', 'title', '默契大考验');
    const body = el('div', 'body');
    const hint = value => el('p', 'hint', value);
    const row = (...children) => {
      const line = el('div', 'row');
      line.append(...children);
      return line;
    };
    const statusText = value => {
      const node = hint(value);
      node.setAttribute('role', 'status');
      return node;
    };
    panel.append(title, body);
    root.replaceChildren(panel);

    let catalog, round, timer, preferred, cancelButton;
    let epoch = 0, disposed = false, navigating = false;
    const names = new Map();
    const button = (label, run, cls = 'action') => {
      const node = el('button', cls, label);
      node.type = 'button';
      node.onclick = () => {
        if (!disposed && !navigating && !node.disabled && panel.contains(node)) return run();
      };
      return node;
    };

    function page(heading, focus = false) {
      const h = el('h3', 'heading', heading);
      h.tabIndex = -1;
      body.replaceChildren(h);
      if (focus) h.focus();
    }

    function reset() {
      clearTimeout(timer);
      epoch++;
      navigating = false;
      panel.setAttribute('aria-busy', 'false');
      names.clear();
      catalog = round = cancelButton = null;
    }

    function update(next) {
      if (disposed) return;
      preferred = next?.member;
      reset();
      return send({action: 'chemistry.catalog', payload: {}});
    }

    function destroy() {
      if (disposed) return;
      disposed = true;
      reset();
      preferred = null;
      panel.remove();
    }

    function failure(code, command) {
      const known = typeof code === 'string' && Object.hasOwn(failures, code);
      const message = known ? failures[code] : '连接中断，暂时无法确认进度。';
      const notice = el('p', 'warning', message);
      notice.setAttribute('role', 'alert');
      body.replaceChildren(notice);
      if (known) reset();
      const actions = row();
      if (!known && command) {
        if (command.request_id) body.append(hint('请求可能已生效。重试会使用原编号，不会另发一次。'));
        actions.append(button('重试', () => send(command), 'primary'));
      }
      actions.append(button('刷新本轮', () => update({member: preferred})));
      body.append(actions);
      notice.tabIndex = -1;
      notice.focus();
    }

    async function send(command, background = false) {
      const ticket = ++epoch;
      clearTimeout(timer);
      if (!background) body.replaceChildren(statusText(command.request_id ? '正在提交…' : '正在读取…'));
      let response;
      try {
        response = await ports.request(command);
      } catch {
        response = null;
      }
      if (disposed || ticket !== epoch) return;
      if (response?.ok !== true) return failure(response?.error?.code, command);
      const data = response.data;
      if (command.action === 'chemistry.catalog') {
        if (!validCatalog(data)) return failure('invalid');
        catalog = data;
        const seen = new Set(), repeated = new Set();
        for (const m of data.members) {
          if (seen.has(m.name)) repeated.add(m.name);
          seen.add(m.name);
        }
        for (const m of data.members) names.set(m.id, repeated.has(m.name) ? m.name + ' · ' + m.id : m.name);
        if (data.active) return poll(data.active);
        return choose();
      }
      if (!validRound(data, catalog, command, round)) return failure('invalid');
      const unchanged = background && data.rev === round?.rev &&
        data.usage.calls === round.usage.calls && data.usage.total_tokens === round.usage.total_tokens;
      round = data;
      if (!unchanged) render(background);
      if (round.status === 'running') {
        timer = setTimeout(() => {
          if (!disposed && ticket === epoch) return poll(data.round_id, true);
        }, 1200);
      }
    }

    function poll(id, background = false) {
      return send({action: 'chemistry.poll', payload: {round_id: id}}, background);
    }

    function write(verb, payload = {}) {
      const command = {action: 'chemistry.' + verb, payload};
      if (verb !== 'start') {
        command.expected_rev = round.rev;
        payload.round_id = round.round_id;
      }
      try {
        command.request_id = ports.newRequestId();
      } catch {
        return failure('unavailable');
      }
      return send(command);
    }

    function draw(members) {
      const pool = catalog.questions.filter(q => q.id !== round?.question.id);
      const question = pool[Math.floor(Math.random() * pool.length)];
      const payload = {question_id: question.id, version: question.version};
      return members ? write('start', {...payload, members}) : write('next', payload);
    }

    function choose(focus = false) {
      round = null;
      page('选出 2 至 6 名成员', focus);
      if (catalog.members.length < 2) {
        body.append(hint('可作答的成员不足两位。请在角色设置中检查成员状态。'),
          button('重新加载', () => update({member: preferred})));
        return;
      }
      body.append(hint('抽一道情景题，先猜每个人的选择。等大家独立答完，一起看结果。'));
      const chosen = new Set();
      if (names.has(preferred)) chosen.add(preferred);
      const grid = el('div', 'roster');
      const tally = statusText('');
      const start = button('抽一道题', () => draw([...chosen]), 'primary');
      const inputs = [];
      function sync() {
        tally.textContent = '已选 ' + chosen.size + ' / 6 人';
        start.disabled = chosen.size < 2;
        for (const input of inputs) input.disabled = !input.checked && chosen.size >= 6;
      }
      for (const {id} of catalog.members) {
        const label = el('label', 'choice');
        const input = el('input');
        input.type = 'checkbox';
        input.checked = chosen.has(id);
        input.onchange = () => {
          if (input.checked) chosen.add(id);
          else chosen.delete(id);
          sync();
        };
        inputs.push(input);
        label.append(input, el('bdi', '', names.get(id)));
        grid.append(label);
      }
      sync();
      body.append(grid, row(start, tally), hint('锁定预测后才会调用模型，每位成员一次。'));
    }

    function guess() {
      const selected = new Map();
      const tally = statusText('');
      const {members, question} = round;
      const submit = button('锁定预测并开始', () => write('lock', {
        predictions: members.map(member => ({member, option_id: selected.get(member)}))
      }), 'primary');
      function sync() {
        tally.textContent = '已猜 ' + selected.size + ' / ' + members.length + ' 人';
        submit.disabled = selected.size !== members.length;
      }
      const form = el('form', 'list');
      form.onsubmit = event => event.preventDefault();
      members.forEach((member, i) => {
        const group = el('fieldset', 'group');
        group.append(el('legend', 'name', names.get(member)));
        const options = el('div', 'options');
        for (const option of question.options) {
          const label = el('label', 'choice');
          const input = el('input');
          input.type = 'radio';
          input.name = 'seat-' + i;
          input.autocomplete = 'off';
          input.onchange = () => {
            if (input.checked) selected.set(member, option.id);
            sync();
          };
          label.append(input, el('span', '', option.text));
          options.append(label);
        }
        group.append(options);
        form.append(group);
      });
      sync();
      body.append(form, tally, hint('每人选一项。锁定后不能改，每位成员将独立调用一次模型。'),
        row(submit, cancelButton));
    }

    function progress() {
      const {members, status, progress: seats} = round;
      const done = seats.filter(s => s.status === 'done').length;
      body.append(statusText('已交卷 ' + done + ' / ' + members.length + ' 人，全部交卷后一起揭晓。'));
      const list = el('ul', 'list');
      const retryable = seat => seat.status === 'failed' && seat.attempt === 1 &&
        ['invalid','timeout','unavailable'].includes(seat.error);
      for (const seat of seats) {
        const line = el('li', 'seat');
        const tag = {running:'作答中', done:'已交卷', waiting:'等待中', cancelled:'已取消'}[seat.status];
        line.append(el('bdi', 'name', names.get(seat.member)), hint(tag || errors[seat.error]));
        if (status === 'failed' && retryable(seat)) {
          const retry = button('重试一次', () => write('retry', {member: seat.member}));
          retry.setAttribute('aria-label', '重试一次 · ' + names.get(seat.member));
          line.append(retry);
        }
        list.append(line);
      }
      body.append(list);
      if (status === 'failed') {
        body.append(el('p', 'warning', seats.some(retryable)
          ? '上次调用可能已计费。重试只会再次调用所选成员，可能产生额外费用。'
          : '已无可重试的席位，请取消本轮。'));
      }
      body.append(hint('取消后不计分。已发出的调用仍可能计费。'), row(cancelButton));
    }

    async function openMember(member) {
      const ticket = ++epoch;
      navigating = true;
      panel.setAttribute('aria-busy', 'true');
      let response;
      try {
        response = await ports.navigate({target: 'member_home', member});
      } catch {
        response = null;
      }
      if (disposed || ticket !== epoch) return;
      navigating = false;
      panel.setAttribute('aria-busy', 'false');
      if (response?.ok !== true) failure(response?.error?.code);
    }

    function reveal() {
      const {members, question, result} = round;
      const choice = answer => question.options.find(o => o.id === answer.option_id).text;
      const list = el('ul', 'list');
      members.forEach((member, i) => {
        const actual = result.answers[i], guess = result.predictions[i];
        const hit = actual.option_id === guess.option_id;
        const line = el('li', 'comparison');
        const person = button(names.get(member), () => openMember(member), 'person');
        person.setAttribute('aria-label', '查看成员主页 · ' + names.get(member));
        const value = (caption, answer) => {
          const wrapper = el('div');
          wrapper.append(hint(caption), el('p', '', choice(answer)));
          return wrapper;
        };
        line.append(person, value('你猜', guess), value('实际选择', actual),
          el('strong', hit ? 'hit' : 'miss', hit ? '猜中' : '没猜中'));
        list.append(line);
      });
      body.append(list);
      const matches = result.pairs.filter(p => p.same);
      if (matches.length) {
        body.append(hint('选到一起的成员 · ' +
          matches.map(p => names.get(p.first) + ' 和 ' + names.get(p.second)).join('、')));
      }
    }

    function render(background) {
      const {status, question, usage, result} = round;
      const keepFocus = background && doc.activeElement === cancelButton;
      const heading = status === 'revealed'
        ? labels[status] + ' · 猜中 ' + result.hits + ' / ' + result.total + ' 人' : labels[status];
      page(heading, !background || (keepFocus && ['revealed','cancelled'].includes(status)));
      const prompt = el('p', 'question', question.text);
      body.append(prompt);
      cancelButton = null;
      if (status === 'revealed' || status === 'cancelled') {
        if (status === 'revealed') reveal();
        else body.append(hint('预测和未揭晓的选择已清除，本轮不计分。'));
        body.append(row(button('再来一题', () => draw(), 'primary'), button('重新选人', () => choose(true))));
      } else {
        cancelButton = button('取消本轮', () => write('cancel'), 'secondary');
        if (status === 'predicting') guess();
        else progress();
        if (keepFocus) cancelButton.focus({preventScroll: true});
      }
      if (status !== 'predicting') {
        const measured = usage.total_tokens === null ? '暂无实测用量' : '共 ' + usage.total_tokens + ' tokens';
        body.append(hint(usage.calls ? '调用回执 ' + usage.calls + ' 次 · ' + measured : '暂无调用回执'));
      }
    }

    return {ready: update(ports.context), update, destroy};
  }

  window.AgentBoardChemistry = {mount};
})();
