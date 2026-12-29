// The host supplies an authorized projection. No background reads or automatic writes.
(() => {
  'use strict';

  const limits = [
    ['day_limit', '工作台每天', 1, 20],
    ['member_limit', '每个角色每天', 1, 8],
    ['post_limit', '每人每天发帖', 0, 2],
    ['invite_limit', '每人每天邀约', 0, 2],
    ['goal_limit', '每人同时跟进的目标', 0, 3],
    ['interval', '检查间隔（秒）', 60, 3600]
  ];
  const errors = {
    invalid:'请核对设置后再试。', forbidden:'当前授权不允许这项操作，请刷新。',
    conflict:'版本已更新，请刷新后核对。', stale:'来源或授权已失效，请刷新。',
    duplicate:'请求编号已被使用，请刷新后核对。', limit:'已达到上限。',
    busy:'工作台正忙，请稍后再试。', cancelled:'本次操作已取消。'
  };
  const number = (v, low=0, high=Number.MAX_SAFE_INTEGER) => Number.isSafeInteger(v) && v >= low && v <= high;
  const minute = v => number(v, 0, 1439);
  const validMember = id => typeof id === 'string' && id && id !== '我' &&
    !/[\0\uD800-\uDFFF]|^[\p{White_Space}\x1c-\x1f]|[\p{White_Space}\x1c-\x1f]$/u.test(id);

  function validStatus(s) {
    const cfg = s?.settings;
    if (!cfg || typeof cfg.allow_goals !== 'boolean' ||
        !limits.every(([key,,low,high]) => number(cfg[key], low, high))) return false;
    const {quiet_start:a, quiet_end:b} = cfg;
    return ((a === null && b === null) || (minute(a) && minute(b) && a !== b)) &&
      number(s.rev, 1) && ['off','active','paused'].includes(s.mode) &&
      ['manual','active','paused'].includes(s.ap1) && typeof s.running === 'boolean' &&
      typeof s.day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s.day) &&
      [s.attempts, s.remaining, s.pending, s.uncertain].every(v => number(v)) &&
      (s.next_at === null || number(s.next_at, 0, 253402214399)) &&
      Array.isArray(s.members) && s.members.every(m => validMember(m?.id) &&
        typeof m.name === 'string' && typeof m.muted === 'boolean') &&
      new Set(s.members.map(m => m.id)).size === s.members.length &&
      Array.isArray(s.recent) && s.recent.length <= 5 && s.recent.every(item => number(item?.id, 1) &&
        typeof item.author === 'string' && typeof item.body === 'string');
  }

  function formatTime(value) {
    if (value === null) return '';
    return [Math.floor(value / 60), value % 60].map(n => String(n).padStart(2, '0')).join(':');
  }

  // Keep homonyms distinguishable if the port reorders a roster. Never display internal IDs.
  function labels(members) {
    const names = new Set(members.map(m => m.name));
    const groups = new Map(), result = new Map();
    for (const {name,id} of members) {
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(id);
    }
    for (const [name,ids] of groups) {
      let n = 0;
      for (const id of ids.sort()) {
        let label = name;
        if (ids.length > 1) {
          do { label = name + '（' + (++n) + '）'; } while (names.has(label));
        }
        result.set(id, label);
      }
    }
    return result;
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    const issued = new Set();
    let dead = false, generation = 0, reading = false, navigating = false;
    let status = null, writing = null, retry = null, confirmation = '', selected = null;
    let editRev = null, edits = 0, conflict = false;

    function element(tag, cls, text) {
      const node = doc.createElement(tag);
      if (cls) node.className = 'away-console-' + cls;
      if (text !== undefined) node.textContent = text;
      return node;
    }
    function row(cls, ...children) {
      const group = element('div', cls);
      group.append(...children);
      return group;
    }
    function button(label, run, cls) {
      const node = element('button', cls, label);
      node.type = 'button';
      node.addEventListener('click', () => {
        if (!dead && !node.hidden && !node.disabled) run();
      });
      return node;
    }
    function message(role, cls) {
      const node = element('p', cls);
      node.setAttribute('role', role);
      return node;
    }
    const note = text => element('p', 'note', text);
    const title = text => element('h3', '', text);
    const shell = element('section');
    shell.className = 'away-console';
    shell.setAttribute('aria-label', '自主模式');
    const refresh = button('刷新', () => update(ports.context));
    const notice = message('status', 'notice');
    const error = message('alert', 'error');
    const replay = button('重试原操作', () => send(retry, replay), 'primary');
    const abandon = button('放弃重试', () => {
      retry = null;
      update(ports.context);
      refresh.focus();
    });
    const uncertain = row('recovery', note('上次操作结果未确认。请先刷新核对，重试会使用原请求号和原内容。'),
      row('actions', replay, abandon));

    const mode = element('h3', 'mode');
    const service = element('span', 'service');
    const guidance = note();
    const budget = element('strong');
    const activity = note();
    const upstream = note();
    const warning = element('p', 'warning');
    const primary = button('', () => {
      if (status.mode === 'off') confirm('enable');
      else write(status.mode === 'active' ? 'pause' : 'resume', {}, primary);
    }, 'primary');
    const off = button('关闭自主模式', () => confirm('disable'));
    const cancel = button('取消待办', () => confirm('cancel'));
    const explain = element('p');
    const accept = button('', () => write(confirmation, {}, primary));
    const back = button('', () => {
      const trigger = {enable:primary, disable:off, cancel}[confirmation];
      confirmation = '';
      sync();
      trigger.focus();
    });
    const question = row('confirmation', explain, row('actions', accept, back));
    const summary = row('summary', row('line', mode, service), guidance,
      row('actions', primary, off, cancel), question, row('usage', budget, activity), warning, upstream);

    const inputs = {}, messages = {};
    const grid = element('div', 'grid');
    function field(name, label, type) {
      const input = inputs[name] = element('input');
      input.type = type;
      input.name = name;
      const wrapper = element('label', type === 'checkbox' ? 'check' : 'field');
      const caption = element('span', '', label);
      if (type === 'checkbox') wrapper.append(input, caption);
      else wrapper.append(caption, input);
      messages[name] = message('alert', 'error');
      wrapper.append(messages[name]);
      input.addEventListener('input', () => {
        if (dead || !status || input.disabled) return;
        edits++;
        if (editRev === null) editRev = status.rev;
        clearErrors();
        formStatus.textContent = '';
        sync();
      });
      return wrapper;
    }
    for (const [key, label, low, high] of limits) {
      const wrapper = field(key, label, 'number');
      Object.assign(inputs[key], {min:String(low), max:String(high), step:'1', required:true});
      grid.append(wrapper);
    }
    const save = button('保存设置', saveSettings, 'primary');
    const reload = button('载入最新设置', () => read(true));
    const formStatus = message('status', 'notice');
    formStatus.tabIndex = -1;
    const revision = message('status', 'warning');
    const configuration = row('settings', title('每日预算与检查频率'),
      note('每次尝试最多调用一次，沉默和失败也计次。散场互动同时受原有上限约束。'),
      grid, field('allow_goals','允许角色主动跟进目标','checkbox'),
      title('静默时段'), note('按工作台本地时间，可跨午夜。两项都留空即不静默。'),
      row('grid', field('quiet_start','开始','time'), field('quiet_end','结束','time')),
      revision, row('actions', save, reload), formStatus);

    const member = element('select');
    member.name = 'member';
    const memberLabel = element('label', 'field', '选择角色');
    memberLabel.append(member);
    const mute = button('', () => {
      const person = selectedMember();
      if (person) write('mute', {member:person.id, muted:!person.muted}, mute);
    });
    member.addEventListener('change', () => {
      if (!status || dead) return;
      selected = member.value === '' ? null : status.members[Number(member.value)]?.id;
      sync();
    });
    const feed = element('div', 'feed');
    const side = row('side',
      row('section', title('角色静音'), row('choose', memberLabel, mute)),
      row('section', title('最近动态'), feed),
      row('section', title('单次委托'), note('组局委托单独授权。请回到原消息或桌游大厅的组局卡，查看进度、继续或撤销本次委托。'),
        button('返回原处', () => ports.close())));
    const content = row('content', summary, row('columns', configuration, side));
    shell.append(row('line', element('h2', '', '自主模式'), refresh), notice, error, uncertain, content);
    root.replaceChildren(shell);

    function selectedMember() {
      return status?.members.find(m => m.id === selected);
    }

    function sync() {
      content.hidden = !status;
      shell.setAttribute('aria-busy', String(!!writing || reading));
      uncertain.hidden = !retry;
      abandon.disabled = !!writing || reading;
      replay.disabled = abandon.disabled || !status;
      if (!status) return;
      const busy = !!writing || reading || !!retry;
      const editing = editRev !== null;
      const changed = conflict || (editing && editRev !== status.rev);
      const person = selectedMember();
      primary.textContent = {off:'开启自主模式',active:'暂停',paused:'继续'}[status.mode];
      off.hidden = status.mode === 'off';
      cancel.hidden = !status.pending;
      question.hidden = !confirmation;
      mute.hidden = !person;
      mute.textContent = person?.muted ? '取消静音' : '静音';
      primary.disabled = cancel.disabled = off.disabled = mute.disabled = busy || !!confirmation;
      accept.disabled = busy;
      revision.textContent = changed ? '设置版本已更新。草稿仍保留，载入最新设置会替换草稿。' : '';
      save.disabled = busy || !!confirmation || !editing || changed;
      reload.hidden = !changed && !editing;
      reload.disabled = busy;
      for (const input of Object.values(inputs)) {
        input.disabled = writing?.action === 'away.configure' || retry?.action === 'away.configure';
      }
    }

    function clearErrors() {
      for (const [key, input] of Object.entries(inputs)) {
        input.removeAttribute('aria-invalid');
        messages[key].textContent = '';
      }
    }

    function fillSettings(cfg) {
      for (const [key, input] of Object.entries(inputs)) {
        if (input.type === 'checkbox') input.checked = cfg[key];
        else input.value = input.type === 'time' ? formatTime(cfg[key]) : String(cfg[key]);
      }
      editRev = null;
      conflict = false;
      formStatus.textContent = '';
      clearErrors();
    }

    function render(s, reset) {
      status = s;
      mode.textContent = {off:'常驻未开启', paused:'已暂停', active:'常驻已开启'}[s.mode];
      service.textContent = s.running ? '本机服务已响应 · 后台运行中' : '本机服务已响应 · 后台未运行';
      service.className = 'away-console-service' + (s.running ? ' away-console-live' : '');
      guidance.textContent = s.mode === 'paused'
        ? '手动暂停或重启后待恢复。继续后只处理仍有效的事件。'
        : '开启后，关闭网页仍会运行。停止工作台服务会中断处理，重启后需要手动继续。';
      budget.textContent = '今日已尝试 ' + s.attempts + ' 次，还可尝试 ' + s.remaining + ' 次';
      activity.textContent = s.pending ? '有待跟进事件' : '没有可跟进事件';
      warning.textContent = s.uncertain ? '有请求的用量未确认，请核对账单。已发出的请求不会自动重发。' : '';
      upstream.textContent = {
        manual:'未开启散场自动互动。如需发布动态，请到「散场之后 → 设置」选择「允许自动生成」并保存。',
        paused:'散场自动互动已暂停，请到「散场之后 → 设置」继续自动生成。',
        active:'散场自动互动已开启。只跟进获得授权的新事件。'
      }[s.ap1];
      if (reset || editRev === null) fillSettings(s.settings);

      const placeholder = element('option', '', s.members.length ? '请选择' : '暂无可选角色');
      placeholder.value = '';
      member.replaceChildren(placeholder);
      member.disabled = !s.members.length;
      const names = labels(s.members);
      s.members.forEach((m, index) => {
        const option = element('option', '', names.get(m.id) + (m.muted ? ' · 已静音' : ''));
        option.value = String(index);
        member.append(option);
      });
      const index = s.members.findIndex(m => m.id === selected);
      if (index < 0) selected = null;
      member.value = index < 0 ? '' : String(index);
      feed.replaceChildren();
      if (!s.recent.length) feed.append(note('还没有可见动态。'));
      for (const item of s.recent) {
        const link = button('', () => {
          if (status === s && !reading && !writing) navigate(item.id);
        }, 'entry');
        link.append(element('strong', '', item.author), element('span', '', item.body));
        feed.append(link);
      }
      sync();
    }

    function confirm(action) {
      confirmation = action;
      const enable = action === 'enable';
      const verb = enable ? '开启' : action === 'disable' ? '关闭' : '取消待办';
      explain.textContent = enable
        ? '按已保存的设置，每天最多尝试 ' + status.settings.day_limit + ' 次。模型调用可能产生费用，失败或沉默也计次。关闭网页不会暂停，停止服务才会停下，重启后需手动继续。'
        : (action === 'disable' ? '关闭后不再跟进常驻事件。' : '只取消尚未发出的常驻待办。') +
          '已发出的请求无法撤回。单次委托在组局卡中管理。';
      accept.textContent = '确认' + verb;
      accept.className = enable ? 'away-console-primary' : 'away-console-danger';
      back.textContent = enable ? '暂不开启' : '返回';
      sync();
      back.focus();
    }

    function invalid(input, reason) {
      messages[input.name].textContent = reason;
      input.setAttribute('aria-invalid', 'true');
      input.focus();
    }

    function saveSettings() {
      const cfg = {allow_goals:inputs.allow_goals.checked};
      for (const [key, label, low, high] of limits) {
        const {value} = inputs[key];
        if (!/^\d+$/.test(value) || !number(Number(value), low, high)) {
          return invalid(inputs[key], label + '请填写 ' + low + ' 至 ' + high + ' 之间的整数。');
        }
        cfg[key] = Number(value);
      }
      for (const key of ['quiet_start','quiet_end']) {
        const input = inputs[key];
        if (input.validity?.badInput || (input.value && !/^([01]\d|2[0-3]):[0-5]\d$/.test(input.value))) {
          return invalid(input, '请填写完整的小时和分钟。');
        }
        const [hour, min] = input.value.split(':');
        cfg[key] = input.value ? Number(hour)*60 + Number(min) : null;
      }
      const {quiet_start:a, quiet_end:b} = cfg;
      if ((a === null) !== (b === null)) {
        return invalid(a === null ? inputs.quiet_start : inputs.quiet_end, '请同时填写开始和结束时间，或同时留空。');
      }
      if (a !== null && a === b) return invalid(inputs.quiet_end, '开始和结束时间不能相同。');
      write('configure', cfg, save);
    }

    function write(verb, payload, focus) {
      if (!status || writing || reading || retry || !verb) return;
      let id;
      try { id = ports.newRequestId(); }
      catch { error.textContent = '无法创建请求，请刷新后再试。'; return; }
      if (typeof id !== 'string' || !/^[A-Za-z0-9._-]{8,96}$/.test(id) || issued.has(id)) {
        error.textContent = '请求编号无效或已被使用，请刷新后再试。';
        return;
      }
      issued.add(id);
      send({action:'away.' + verb, payload, request_id:id, expected_rev:status.rev}, focus);
    }

    async function request(command) {
      try { return await ports.request(command); }
      catch { return null; }
    }

    function failure(response) {
      const code = response?.error?.code;
      return typeof code === 'string' && Object.hasOwn(errors, code)
        ? errors[code] : '工作台服务暂时无法连接，请稍后刷新。';
    }

    function retire() {
      status = null;
      selected = null;
      member.replaceChildren();
      feed.replaceChildren();
      sync();
    }

    async function send(command, focus) {
      if (!command || writing || reading) return;
      const token = ++generation;
      writing = command;
      confirmation = '';
      error.textContent = '';
      notice.textContent = '正在提交…';
      sync();
      const response = await request(command);
      if (dead) return;
      writing = null;
      if (token !== generation) {
        sync();
        return;
      }
      notice.textContent = '';
      retry = null;
      const result = response?.data;
      if (response?.ok === true && validStatus(result) && (!status || result.rev >= status.rev)) {
        const configuring = command.action === 'away.configure';
        const original = configuring ? command.payload : status?.settings;
        const unchanged = Object.keys(inputs).every(k => original?.[k] === result.settings[k]);
        const saved = configuring && unchanged;
        if (!configuring && unchanged && editRev === command.expected_rev && editRev === status?.rev) {
          editRev = result.rev;
        }
        render(result, saved);
        if (saved) formStatus.textContent = '设置已保存。';
        else notice.textContent = '操作已完成。';
      } else {
        const code = response?.error?.code;
        if (response?.ok !== false || typeof code !== 'string' || !Object.hasOwn(errors, code)) retry = command;
        else {
          if (code === 'conflict' && editRev !== null) conflict = true;
          if (code === 'forbidden' || code === 'stale') retire();
          error.textContent = failure(response);
        }
        sync();
      }
      if (!doc.activeElement || doc.activeElement === doc.body || doc.activeElement === accept ||
          doc.activeElement === replay || doc.activeElement === focus) {
        if (!status) refresh.focus();
        else if (retry) replay.focus();
        else if (conflict) reload.focus();
        else if (formStatus.textContent && command.action === 'away.configure') formStatus.focus();
        else if (!focus.disabled && !focus.hidden) focus.focus();
        else refresh.focus();
      }
    }

    async function read(reset) {
      if (dead) return;
      const token = ++generation;
      const before = edits;
      if (writing) retry = writing;
      reading = true;
      confirmation = '';
      error.textContent = '';
      notice.textContent = '正在读取…';
      sync();
      const response = await request({action:'away.status', payload:{}});
      if (dead || token !== generation) return;
      reading = false;
      notice.textContent = '';
      if (response?.ok === true && validStatus(response.data) && (!status || response.data.rev >= status.rev)) {
        const replace = reset && before === edits;
        render(response.data, replace);
        if (replace) inputs.day_limit.focus();
      } else {
        error.textContent = failure(response);
        retire();
      }
    }

    async function navigate(id) {
      if (navigating) return;
      navigating = true;
      const token = generation;
      let result;
      try { result = await ports.navigate({target:'feed', id}); }
      catch { result = null; }
      navigating = false;
      if (!dead && token === generation && result?.ok !== true) {
        if (['forbidden','stale'].includes(result?.error?.code)) retire();
        error.textContent = failure(result);
      }
    }

    function update(context) {
      return read(false);
    }

    function destroy() {
      if (dead) return;
      dead = true;
      generation++;
      status = retry = writing = null;
      root.replaceChildren();
    }
    return {ready:update(ports.context), update, destroy};
  }

  window.AgentBoardAwayConsole = {mount};
})();
