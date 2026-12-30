'use strict';

// Loaded only by the local workspace, after the two bounded feature panels.
(() => {
  if (!window.AgentBoardAwayConsole?.mount || !window.AgentBoardGathering?.mount) return;
  const actions = {
    console: new Set(['away.status', 'away.configure', 'away.enable', 'away.pause',
      'away.resume', 'away.disable', 'away.cancel', 'away.mute']),
    gathering: new Set(['gathering.status', 'gathering.submit', 'gathering.confirm',
      'gathering.resume', 'gathering.cancel', 'gathering.revoke'])
  };
  const fail = (code, message) => ({ok:false, error:{code, message}});
  const cancelled = () => fail('cancelled', '已关闭。');
  const stale = () => fail('stale', '来源或名单已更新，请重新查看。');
  const positive = value => Number.isSafeInteger(value) && value > 0;
  const newRequestId = () => 'away-' + [...crypto.getRandomValues(new Uint8Array(16))]
    .map(n => n.toString(16).padStart(2, '0')).join('');
  const lobby = () => ({kind:'host_lobby', channel:null, thread:null, message:null,
    rev:1, ref:null, room:null, goal:null});
  const same = (a, b) => a && Object.keys(a).length === Object.keys(b).length &&
    Object.entries(b).every(([key, value]) => Object.hasOwn(a, key) && a[key] === value);
  let active = null, feed = null;

  function messageSource(m) {
    if (m?.role !== 'user' || !positive(m.id) || m.reply_to) return null;
    const source = {...lobby(), kind:'host_chat', message:m.id};
    if (view === 'chat' && positive(chat) && m.chat === chat &&
        m.turn?.status === 'completed' && positive(m.turn.attempt))
      return {...source, channel:'private', thread:chat, rev:m.turn.attempt};
    if (view === 'room' && m.author === '我' && positive(topic) && m.topic === topic &&
        !roomNow()?.interview && m.body !== '自由交流 · 从你感兴趣的一件小事、一个观察或想法聊起。')
      return {...source, channel:'group', thread:topic};
    return null;
  }

  function entry(kind, label) {
    return '<button type="button" data-away="' + kind + '" aria-haspopup="dialog">' + label + '</button>';
  }

  function message(m) {
    return messageSource(m) ? entry(m.id, '交给他们组局') : '';
  }

  function home() {
    return '<div class="away-start"><div>' + entry('lobby', '让他们自己组局') +
      '<span>大家各自决定来不来，人齐后由你确认。</span></div>' +
      entry('console', '当你不在时') + '</div>';
  }

  function seats() {
    return '<div class="away-pool">' + entry('seats', '邀请选中的角色组局') +
      '<span>只带入可邀请的角色，座位和规则另定。</span></div>';
  }

  function context(kind) {
    if (kind === 'console') return {rev:0};
    let source = lobby(), organizer = null, selected = [];
    if (kind === 'seats') {
      if (view !== 'games' || gameUI.invite || gameUI.page !== 'setup') return null;
      selected = [...new Set(gameUI.seats.map(seatMember).filter(Boolean))];
    } else if (kind !== 'lobby') {
      source = messageSource(state.items?.find(m => m.id === Number(kind)));
      if (!source) return null;
      if (source.channel === 'private') organizer = agent;
    }
    return {rev:0, source, selected, organizer};
  }

  function close(panel, restore=true) {
    if (panel !== active) return;
    active = null;
    const {dialog, trigger} = panel;
    try { panel.handle?.destroy(); }
    finally {
      dialog.close();
      dialog.remove();
      if (restore) {
        // The chat receipt or the game lobby can have been redrawn while open.
        const button = trigger.isConnected ? trigger : panel.arcade ? document.getElementById('arcade-root') :
          panel.target ? document.querySelector('[data-ap-key="gather-' + panel.invite + '"]') :
          [...document.querySelectorAll('[data-away]')].find(b => b.dataset.away === trigger.dataset.away);
        (button || document.querySelector('nav .on'))?.focus({preventScroll:true});
      }
    }
  }

  async function request(panel, cmd) {
    if (panel !== active) return cancelled();
    if (!actions[panel.kind].has(cmd?.action)) return fail('forbidden', '此处不能进行这项操作。');
    const read = cmd.action.endsWith('.status');
    if (panel.kind === 'gathering') {
      if (read || cmd.action === 'gathering.submit') {
        if (!same(cmd.payload?.source, panel.ctx.source)) return stale();
      } else if (!panel.data?.items.some(item => item.id === cmd.payload?.id)) return stale();
    }
    // Never turn a failed write into another command. The component owns the
    // request number and can check the same receipt after a transport error.
    if (!read) panel.writing++;
    const sequence = ++panel.sequence;
    try {
      const reply = await api('away', cmd);
      if (active !== panel) return cancelled();
      if (read && sequence !== panel.sequence) return stale();
      if (reply?.ok) {
        const data = reply.data;
        if (panel.target && read) {
          const index = data.items.findIndex(card => card.id === panel.target);
          if (index < 0) return stale();
          if (index) data.items.unshift(data.items.splice(index, 1)[0]);
        }
        const labels = panel.arcade ? roleLabels(data.members) : rosterLabels(state.agents);
        data.members = data.members.map(m => ({...m, name:labels.get(m.id) || m.name}));
        if (sequence >= panel.applied) {
          panel.applied = sequence;
          panel.data = data;
        }
      }
      return reply;
    } catch {
      return active === panel ? fail('storage', '连接中断，请刷新核对结果。') : cancelled();
    } finally {
      if (!read) panel.writing--;
    }
  }

  async function navigate(panel, target) {
    if (active !== panel) return cancelled();
    if (pending || controlPending || gameUI.busy || panel.writing)
      return fail('busy', '请等待当前操作完成。');
    try {
      if (target?.target === 'game' && positive(target.room) &&
          panel.data?.items?.some(card => card.room_id === target.room)) {
        close(panel, false);
        panel.arcade?.leave();
        tableDestination('room', target.room);
        await select(agent, chat, 'games');
      } else if (target?.target === 'feed' && positive(target.id) &&
                 panel.data?.recent?.some(post => post.id === target.id)) {
        close(panel, false);
        feed = {id:target.id, checks:0};
        await openAfterparty({tab:'feed'});
      } else return stale();
      return {ok:true, data:{}};
    } catch {
      return stale();
    }
  }

  function openTicket({id, invite}) {
    if (active || pending || controlPending || !isRendered() || view !== 'afterparty' ||
        !positive(id) || !positive(invite)) return stale();
    const trigger = document.querySelector('[data-ap-key="gather-' + invite + '"]');
    if (!trigger) return stale();
    mount(trigger, id, invite);
    return {ok:true, data:{}};
  }

  // No text, vote, rule or policy crosses this bridge. gathering.status and
  // gathering.submit both recheck the server's original user line.
  function openArcade(trigger, selection, leave) {
    if (!window.AgentBoardArcadeHost?.active || !isRendered() || !trigger || active ||
        pending || controlPending || typeof leave !== 'function') return stale();
    const ctx = {rev:0, source:lobby(), selected:[], organizer:null};
    const {member, key, message, rev} = selection;
    if (key) {
      if (!positive(key.id) || !positive(message) || !positive(rev) ||
          !['mine','group'].includes(key.source)) return stale();
      const mine = key.source === 'mine';
      if (mine && !key.member || !mine && rev !== 1) return stale();
      ctx.source = {...lobby(), kind:'host_chat', channel:mine ? 'private' : 'group',
        thread:key.id, message, rev};
      if (mine) ctx.organizer = key.member;
    } else if (member) ctx.selected = [member];
    mount(trigger, null, null, {ctx, leave});
    return {ok:true, data:{}};
  }

  function dismissArcade() {
    if (active?.arcade) close(active, false);
  }

  function mount(trigger, target=null, invite=null, arcade=null) {
    if (!isRendered() || active) return;
    const ctx = arcade?.ctx || context(target ? 'lobby' : trigger.dataset.away);
    if (!ctx) return notify(stale().error.message);
    const consoleView = !ctx.source;
    const dialog = document.createElement('dialog');
    dialog.className = 'away-shell';
    dialog.setAttribute('aria-labelledby', 'away-heading');
    const top = document.createElement('div');
    top.className = 'away-top';
    const title = document.createElement('h2');
    title.id = 'away-heading';
    title.textContent = consoleView ? '当你不在时' : '让他们自己组局';
    const done = document.createElement('button');
    done.type = 'button';
    done.textContent = '关闭';
    done.autofocus = true;
    top.append(title, done);
    const note = document.createElement('p');
    note.className = 'away-note';
    note.textContent = consoleView ?
      '仅在本机工作台运行时处理。关闭浏览器后仍可能产生费用，重启服务后需手动继续。允许自主组局后，角色也可在轮流发言的自由交流开场提出游戏。' :
      ctx.source.channel ? '只把这条原话交给获准的组织者。其他人分别收到邀请，可以婉拒。' :
      '角色可以商量玩法，也可以不参加。组局和开局后的调用分别计费。';
    const root = document.createElement('div');
    root.className = 'away-content';
    dialog.append(top, note, root);
    document.body.append(dialog);
    const panel = active = {ctx, trigger, dialog, target, invite, arcade, kind:consoleView ? 'console' : 'gathering',
      writing:0, sequence:0, applied:0, updating:true, ticks:0};
    const end = () => close(panel);
    done.addEventListener('click', end);
    dialog.addEventListener('cancel', event => { event.preventDefault(); end(); });
    dialog.addEventListener('close', end);
    dialog.showModal();
    const error = () => {
      if (panel !== active) return;
      panel.handle?.destroy();
      panel.handle = null;
      root.setAttribute('role', 'status');
      root.textContent = '暂时无法打开，请关闭后重试。';
    };
    try {
      const component = consoleView ? window.AgentBoardAwayConsole : window.AgentBoardGathering;
      panel.handle = component.mount(root, {
        context:structuredClone(ctx), newRequestId, close:end,
        request:cmd => request(panel, cmd), navigate:target => navigate(panel, target)
      });
      Promise.resolve(panel.handle.ready).then(() => { panel.updating = false; }, error);
    } catch { error(); }
  }

  // Piggyback on completed host refreshes. No clock, writes or model requests
  // are owned by a DOM component, and discarded panels cannot write again.
  function sync() {
    if (feed) {
      const button = document.querySelector('[data-ap-key="detail-' + feed.id + '"]');
      if (view !== 'afterparty' || ++feed.checks > 5) feed = null;
      else if (button) { feed = null; button.focus(); }
    }
    const panel = active;
    if (!panel?.handle || panel.updating || panel.writing || ++panel.ticks < 3) return;
    panel.ticks = 0;
    panel.updating = true;
    panel.ctx.rev++;
    Promise.resolve().then(() => active === panel && !panel.writing &&
      panel.handle.update(structuredClone(panel.ctx))).catch(() => {
        if (active === panel) notify('刷新未完成，请核对当前状态。');
      }).finally(() => { panel.updating = false; });
  }

  document.addEventListener('click', event => {
    const trigger = event.target.closest?.('button[data-away]');
    if (trigger && !trigger.disabled) mount(trigger);
  });
  window.AgentBoardAwayHost = Object.freeze({home, seats, message, sync, openTicket, openArcade, dismissArcade});
})();
