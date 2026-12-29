/* A source-scoped projection. Only the host can deliver a proposal, grant permission or open a room. */
(() => {
  'use strict';

  const phases = {
    organizing:'正在张罗', inviting:'征询中', ready:'人齐了', opened:'已开桌',
    declined:'已婉拒', expired:'已过期', cancelled:'已取消', exhausted:'征询已结束'
  };
  const errors = {
    invalid:'请核对提议和邀请范围。', forbidden:'当前授权不允许这项操作。',
    conflict:'进度有变化，请刷新后核对。', stale:'原消息或授权已失效，请刷新核对。',
    busy:'房间或工作台正被占用，请稍后刷新。', limit:'已达到调用上限。',
    duplicate:'请求编号已用过，请先核对进度。', timeout:'提议已过期。',
    cancelled:'提议已取消。', not_ready:'还有同伴没同意参加。', cooldown:'请晚些再邀请这位同伴。',
    unavailable:'暂时无法读取组局进度，请刷新重试。', storage:'未能确认保存结果，请用原编号核对。'
  };
  // Card.reason can be the host's display text or a compact reason code.
  // Only these exact, public messages may cross the component boundary.
  const reasons = {...errors, ask:'需要澄清，已暂停询问。', silent:'没有收到明确答复。',
    pass:'本轮不参加。', replacement:'已补邀，当前阵容需要重新征询。',
    restart:'服务已重启，等待房主继续。', pause:'已暂停，等待恢复。', quiet:'已进入静默时段，改为等待房主确认。',
    budget:'已达到调用上限。', busy:'当前牌桌忙，请空闲后手动确认。', conflict:'当前桌号已变化，请核对后确认。',
    cost:'游戏调用上限偏低，请核对后手动确认。', stale:'来源、角色或授权已变化。',
    uncertain:'未能确认上次请求，不会重发。', timeout:'本次组局已到期。', cancelled:'本次组局已取消。',
    empty:'暂时没有合适的回应。', unavailable:'暂时无法自动开桌，请核对后确认。'};
  const hostReasons = new Map(Object.entries(reasons).map(([code,value]) => [value,code]));
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const id = n => count(n) && n > 0;
  const text = s => typeof s === 'string' && s.trim() && !/[\0\ud800-\udfff]/u.test(s);
  const member = s => text(s) && s.trim() === s && s !== '我';
  const list = (items, valid) => Array.isArray(items) && items.every(valid) && new Set(items).size === items.length;
  const uniqueIds = items => new Set(items.map(x => x.id)).size === items.length;
  const games = ['beacon','millions','wolf'];
  const known = (map, key) => typeof key === 'string' && Object.hasOwn(map,key);
  const moved = (items, item, on) => on ? [...new Set([...items,item])] : items.filter(x => x !== item);

  function validContext(c) {
    const s = c?.source;
    if (!s || !count(c.rev) || !list(c.selected,member) || !(c.organizer === null || member(c.organizer)) ||
        Object.keys(s).length !== 8 || s.ref !== null || s.room !== null || s.goal !== null) return false;
    if (s.kind === 'host_lobby') {
      return s.rev === 1 && s.message === null && s.thread === null && s.channel === null;
    }
    return s.kind === 'host_chat' && ['private','group'].includes(s.channel) &&
      id(s.thread) && id(s.message) && id(s.rev);
  }

  const liveCard = card => ['organizing','inviting','ready'].includes(card.phase);
  const cardFields = ['id','rev','phase','organizer','summary','game','size','host','roster','accepted',
    'declined','policy','expires','attempts','call_limit','game_limit','room_id','paused','reason'];

  function validStatus(s) {
    return s && count(s.current) && typeof s.busy === 'boolean' && count(s.remaining) &&
      Array.isArray(s.members) && s.members.every(m => member(m?.id) && text(m.name)) &&
      uniqueIds(s.members) && list(s.organizers,member) && Array.isArray(s.games) &&
      s.games.every(g => games.includes(g?.id) && text(g.name) &&
        list(g.sizes,n => id(n) && n >= 2 && n <= 12)) && uniqueIds(s.games) &&
      Array.isArray(s.items) && s.items.every(c => id(c?.id) && id(c.rev) && known(phases,c.phase) &&
        Object.keys(c).length === cardFields.length && cardFields.every(field => Object.hasOwn(c,field)) &&
        typeof c.reason === 'string' &&
        member(c.organizer) && text(c.summary) && games.includes(c.game) && id(c.size) &&
        typeof c.host === 'boolean' && typeof c.paused === 'boolean' && ['confirm','auto'].includes(c.policy) &&
        !(c.host && c.policy === 'auto') && [c.roster,c.accepted,c.declined].every(group => list(group,member)) &&
        count(c.expires) && c.expires <= 253402214399 && count(c.attempts) && id(c.call_limit) &&
        id(c.game_limit) && (c.phase === 'opened' ? id(c.room_id) : c.room_id === null)) && uniqueIds(s.items);
  }

  function displayNames(members) {
    const names = new Map(), taken = new Set(['我', ...members.map(m => m.name)]);
    const totals = new Map();
    for (const m of members) totals.set(m.name,(totals.get(m.name) || 0) + 1);
    members.forEach(({id,name},i) => {
      let label = name;
      if (totals.get(name) > 1 || label === '我') {
        let suffix = i + 1;
        do { label = name + ' · ' + suffix++; } while (taken.has(label));
      }
      names.set(id,label);
      taken.add(label);
    });
    return names;
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    let context, status, draft, names, pending, retry, editing, savedFocus, policyNote;
    let controls = new Map(), invalid, hint;
    let serial = 0, disposed = false, loading = false, message = '', dirty = false;
    const issued = new Set(), versions = new Map();
    const chat = () => context.source.kind === 'host_chat';
    const person = m => names.get(m) || '暂不可用的成员';
    const group = members => members.map(person).join('、');
    const gameName = key => status.games.find(g => g.id === key)?.name || '玩法暂不可用';
    const locked = () => loading || !!pending;
    const active = ticket => !disposed && serial === ticket;

    function fresh(card) {
      const first = status.games.find(g => g.id === 'beacon' && g.sizes.includes(2)) ||
        status.games.find(g => g.sizes.length);
      const organizer = card ? card.organizer : context.organizer;
      const pool = [...(card ? card.roster : context.selected)];
      if (organizer && !pool.includes(organizer)) pool.unshift(organizer);
      return {
        text:card?.summary || '', organizer, pool, games:card ? [card.game] : first ? [first.id] : [],
        size:card?.size ?? (first?.id === 'beacon' && first.sizes.includes(2) ? 2 : first?.sizes[0] ?? 2), host:card?.host ?? false, auto:false,
        minutes:60, call_limit:Math.max(1,Math.min(6,status.remaining)), game_limit:40
      };
    }

    // Request order alone cannot rule out an older database projection. Never restore
    // an earlier ballot or let a terminal intent point at a second room.
    function currentProjection(data) {
      const updates = new Map();
      for (const c of data.items) {
        const prior = versions.get(c.id);
        const proposal = JSON.stringify([c.organizer,c.summary,c.size,c.host,c.expires,c.call_limit,c.game_limit]);
        const ballot = JSON.stringify([c.game,c.roster,c.accepted,c.declined,c.policy,c.attempts]);
        const terminal = liveCard(c) ? null : [c.phase,c.room_id].join('/');
        // Expiry can be a read-only projection. A transaction started before the
        // deadline can still settle the same proposal, never revive it.
        const projected = c.phase === 'expired' && !c.paused &&
          (c.reason === 'timeout' || c.reason === reasons.timeout) &&
          (!prior?.terminal || (prior.projected && c.rev === prior.rev));
        if (prior) {
          if (c.rev < prior.rev) return false;
          if (prior.terminal && terminal !== prior.terminal) {
            if (!prior.projected || c.rev === prior.rev || !terminal || proposal !== prior.proposal) return false;
            // A final vote can remove a seat. Opening or cancelling cannot change the ballot.
            const vote = c.phase === 'declined' || c.phase === 'exhausted';
            if (vote) {
              if (c.attempts !== prior.attempts + 1 || c.attempts > c.call_limit ||
                  (prior.policy === 'confirm' && c.policy === 'auto')) return false;
            } else if (ballot !== prior.ballot) return false;
          }
          if (c.rev === prior.rev && (proposal !== prior.proposal || ballot !== prior.ballot ||
              (!projected && (c.phase !== prior.phase || c.paused !== prior.paused)))) return false;
        }
        updates.set(c.id,{rev:c.rev,proposal,ballot,terminal,projected,phase:c.phase,paused:c.paused,
          attempts:c.attempts,policy:c.policy});
      }
      for (const [key, stamp] of updates) versions.set(key,stamp);
      return true;
    }

    function canConfirm(card, data) {
      return card.phase === 'ready' && !card.paused && card.policy === 'confirm' &&
        card.roster.length + Number(card.host) === card.size && card.roster[0] === card.organizer &&
        card.roster.length === card.accepted.length &&
        card.roster.every((m,i) => m === card.accepted[i] && !card.declined.includes(m) &&
          data.members.some(person => person.id === m)) &&
        data.games.some(g => g.id === card.game && g.sizes.includes(card.size));
    }

    function obsolete(command, data) {
      if (!command?.expected_rev) return false;
      const card = data.items.find(c => c.id === command.payload.id);
      return !card || !liveCard(card) || card.rev !== command.expected_rev ||
        (command.action === 'gathering.confirm' &&
          (command.payload.current !== data.current || !canConfirm(card,data)));
    }

    function automaticScope(data) {
      if (!data) return null;
      const eligible = draft.pool.filter(m => data.organizers.includes(m) &&
        (!draft.organizer || draft.organizer === m));
      const members = new Set(data.members.map(m => m.id));
      const available = draft.pool.filter(m => members.has(m));
      const choices = draft.games.filter(key => data.games.some(g => g.id === key && g.sizes.includes(draft.size)));
      return JSON.stringify([data.current,eligible,available,choices]);
    }

    function accept(data) {
      if (draft?.auto && !pending && automaticScope(status) !== automaticScope(data)) draft.auto = false;
      status = data;
      names = displayNames(status.members);
      if (!draft || (!dirty && !pending)) draft = fresh();
    }

    async function update(next) {
      if (disposed) return;
      const ticket = ++serial;
      editing = null;
      if (!validContext(next)) {
        context = status = draft = retry = pending = savedFocus = null;
        versions.clear();
        loading = dirty = false;
        message = errors.stale;
        render();
        return;
      }
      const src = next.source, old = context?.source;
      if (!old || Object.keys(src).some(k => old[k] !== src[k])) {
        status = draft = pending = retry = savedFocus = null;
        versions.clear();
        dirty = false;
      }
      context = {source:{...src},rev:next.rev,selected:[...next.selected],organizer:next.organizer};
      loading = true;
      message = '正在核对组局进度…';
      if (status) {
        // A same-source refresh must not interrupt typing or an IME composition.
        for (const el of controls.values()) if (el.type === 'button') el.disabled = true;
      } else render();
      let response;
      try {
        response = await ports.request({action:'gathering.status',payload:{source:{...src}}});
      } catch { response = null; }
      if (!active(ticket)) return;
      loading = false;
      if (response?.ok === true && validStatus(response.data)) {
        const data = response.data;
        if (!currentProjection(data)) {
          status = null;
          message = errors.conflict;
        } else {
          if (obsolete(pending?.command,data)) pending = null;
          if (obsolete(retry?.command,data)) retry = null;
          accept(data);
          message = pending ? errors.storage : '';
        }
      } else {
        status = null;
        const code = response?.error?.code;
        message = known(errors,code) ? errors[code] : errors.unavailable;
      }
      render();
    }

    function send(action, payload, card) {
      if (locked() || disposed) return;
      const command = {action:'gathering.' + action, payload};
      if (card) command.expected_rev = card.rev;
      const signature = JSON.stringify(command);
      const reuse = retry?.signature === signature;
      const key = reuse ? retry.key : ports.newRequestId();
      if (typeof key !== 'string' || !/^[A-Za-z0-9._-]{8,96}$/.test(key) || (!reuse && issued.has(key))) {
        message = errors.duplicate;
        render();
        return;
      }
      issued.add(key);
      const revisionDraft = action === 'cancel' && editing === card.id ? card : null;
      pending = {command:{...command,request_id:key},signature,key,revisionDraft};
      retry = editing = null;
      return write();
    }

    async function write() {
      const ticket = ++serial;
      loading = true;
      message = '正在核对提议…';
      render();
      let response;
      try {
        response = await ports.request(JSON.parse(JSON.stringify(pending.command)));
      } catch { response = null; }
      if (!active(ticket)) return;
      loading = false;
      const {command, revisionDraft} = pending;
      const code = response?.error?.code;
      let focus;
      if (response?.ok === true && validStatus(response.data)) {
        // An unchanged ready card is not evidence of a completed confirmation.
        const unconfirmed = command.action === 'gathering.confirm' && !response.data.items.some(c =>
          c.id === command.payload.id && c.phase === 'opened' && c.rev > command.expected_rev);
        if (!currentProjection(response.data) || unconfirmed) {
          status = null;
          message = errors.conflict;
          render();
          return;
        }
        pending = null;
        if (command.action === 'gathering.submit') dirty = false;
        accept(response.data);
        message = '组局进度已更新。';
        if (revisionDraft && status.items.some(c => c.id === revisionDraft.id && c.phase === 'cancelled')) {
          draft = fresh(revisionDraft);
          dirty = true;
          focus = 'text';
          message = '已取消原提议。请核对新范围后重新发出，所有人都需重新答复。';
        }
      } else if (response?.ok === false && known(errors,code) && code !== 'storage') {
        retry = pending;
        pending = null;
        message = errors[code];
        if (['stale','forbidden','conflict','cancelled','timeout'].includes(code)) status = null;
      } else {
        message = errors.storage;
        focus = 'retry';
      }
      render(focus);
    }

    async function enter(room) {
      const ticket = ++serial;
      loading = true;
      message = '正在进入房间…';
      render();
      let result;
      try { result = await ports.navigate({target:'game',room}); } catch { result = null; }
      if (!active(ticket)) return;
      loading = false;
      message = result?.ok === true ? '' : '暂时无法进入房间，请刷新后再试。';
      render();
    }

    function node(tag, cls, content) {
      const el = doc.createElement(tag);
      if (cls) el.className = 'away-gathering-' + cls;
      if (content !== undefined) el.textContent = content;
      return el;
    }

    function control(el, key, fn, disabled=false, event='click') {
      controls.set(key,el);
      el.disabled = loading || disabled;
      el.addEventListener(event, () => {
        if (!disposed && !el.disabled && root.contains(el)) fn(el);
      });
      return el;
    }

    function button(text, key, fn, primary=false, disabled=!!pending) {
      const b = node('button',primary ? 'primary' : 'button',text);
      b.type = 'button';
      return control(b,key,fn,disabled);
    }

    function cardView(card) {
      const box = node('article','card');
      const title = node('div','row');
      title.append(node('h3','',person(card.organizer) + ' 在张罗'),
        node('strong','phase',card.paused ? '已暂停' : phases[card.phase]));
      box.append(title, node('p','quote',card.summary),
        node('p','game',gameName(card.game) + ' · ' + card.size + ' 人' + (card.host ? '，含你' : '')));
      const live = liveCard(card);
      const waiting = card.roster.filter(m => !card.accepted.includes(m));
      if (card.accepted.length) box.append(node('p','','愿意参加　' + group(card.accepted)));
      if (live && waiting.length) box.append(node('p','','待回应　' + group(waiting)));
      if (card.declined.length) box.append(node('p','note','已婉拒　' + group(card.declined)));
      if (live && card.declined.length && waiting.length) {
        box.append(node('p','note','补邀后，大家需要重新同意当前阵容。'));
      }
      const reason = hostReasons.get(card.reason) || card.reason;
      if (known(reasons,reason)) box.append(node('p','note',reasons[reason]));
      const buttons = node('div','actions');
      const act = (label, op, primary=false, disabled=false) => {
        const payload = {id:card.id};
        if (op === 'confirm') payload.current = status.current;
        buttons.append(button(label,op + card.id,() => send(op,payload,card),primary,disabled || !!pending));
      };
      if (card.phase === 'opened') {
        buttons.append(button('进入房间','enter' + card.id,() => enter(card.room_id),true));
      }
      if (live) {
        const until = new Date(card.expires * 1000).toLocaleString('zh-CN',{hour12:false});
        const auto = card.policy === 'auto';
        box.append(node('p','note','组局调用 ' + card.attempts + ' / ' + card.call_limit +
          ' 次，游戏最多 ' + card.game_limit + ' 次。有效至 ' + until + '。'));
        if (card.paused && !['uncertain','stale'].includes(reason)) {
          box.append(node('p','note',reason === 'ask' ? '继续会再次询问并计费。如需补充，请先修改建议。' :
            '明确继续后才会恢复本次请求。'));
          act('继续组局','resume',true);
        }
        if (auto) {
          box.append(node('p','note','本次人齐自动开，开桌后可能立即开始推理并计费。'));
          act('撤销自动开','revoke');
        } else if (card.phase === 'ready' && !card.paused) {
          const complete = canConfirm(card,status);
          box.append(node('p','note',complete ? '开桌后可能立即开始推理并计费。' : errors.not_ready));
          if (complete) act('确认这个阵容并开桌','confirm',true,status.busy);
        }
        if (editing !== card.id) act('取消提议','cancel');
        if (chat()) {
          box.append(node('p','note','如需澄清或改建议，请取消后回到原对话，发一条新消息。'));
          buttons.append(button('回到对话','chat',() => ports.close()));
        } else if (editing === card.id) {
          box.append(node('p','note','修改会取消原提议和自动开许可，并用当前阵容重新起草。这会替换下方草稿。'));
          buttons.append(button('取消原提议并修改','modify' + card.id,
            () => send('cancel',{id:card.id},card)));
          buttons.append(button('保留原提议','keep' + card.id,() => { editing = null; render('edit' + card.id); }));
        } else {
          buttons.append(button('修改建议','edit' + card.id,() => {
            editing = card.id;
            render('modify' + card.id);
          }));
        }
      }
      if (buttons.children.length) box.append(buttons);
      return box;
    }

    function policyText() {
      if (draft.auto) return '仅限本次范围和期限，人齐直接开桌。开桌前可撤销。';
      return draft.host ? '你也参加时，需亲自确认开桌。' : '人齐后由你确认开桌。修改范围后需重新勾选自动开。';
    }

    function clearHint() {
      if (hint) {
        invalid.removeAttribute('aria-invalid');
        hint.remove();
        hint = invalid = null;
      }
    }

    function change(key, value) {
      clearHint();
      dirty = true;
      draft[key] = value;
      if (key !== 'auto') {
        draft.auto = false;
        const auto = controls.get('auto');
        if (auto) auto.checked = false;
        policyNote.textContent = policyText();
      }
      message = '';
    }

    function checkbox(label, key, checked, fn, disabled=false) {
      const wrap = node('label','choice');
      const el = node('input');
      el.type = 'checkbox';
      el.name = key;
      el.checked = checked;
      control(el,key,() => {
        fn(el.checked);
        render(key);
      },disabled || !!pending,'change');
      wrap.append(el,node('span','',label));
      return wrap;
    }

    function select(label, key, options) {
      const wrap = node('label','field',label);
      const el = node('select');
      el.name = key;
      const valueAt = i => key === 'size' ? String(options[i][0]) : String(i);
      options.forEach(([,title],i) => {
        const opt = node('option','',title);
        opt.value = valueAt(i);
        el.append(opt);
      });
      const selected = options.findIndex(([value]) => value === draft[key]);
      el.value = selected < 0 ? '' : valueAt(selected);
      control(el,key,() => {
        const index = options.findIndex((_,i) => valueAt(i) === el.value);
        if (index < 0) return;
        change(key,options[index][0]);
        if (key === 'size') draft.games = draft.games.filter(g => playable().some(p => p.id === g));
        render(key);
      },!!pending,'change');
      wrap.append(el);
      return wrap;
    }

    function field(label, key, max) {
      const wrap = node('label','field',label);
      const el = node(key === 'text' ? 'textarea' : 'input');
      if (key === 'text') {
        el.rows = 2;
        el.placeholder = '说说想怎么玩，也可以让大家一起挑。';
      } else {
        el.type = 'number';
        el.min = '1';
        el.max = String(max);
        el.inputMode = 'numeric';
      }
      el.name = key;
      el.value = String(draft[key]);
      control(el,key,() => change(key,el.value),!!pending,'input');
      wrap.append(el);
      return wrap;
    }

    const playable = () => status.games.filter(g => g.sizes.includes(draft.size));
    const organizers = () => draft.pool.filter(m => names.has(m) && status.organizers.includes(m));
    const fits = (value,limit) => id(Number(value)) && Number(value) <= limit;

    function submit() {
      const {organizer,pool,games,size,host,auto} = draft;
      const value = chat() ? '' : draft.text.trim();
      let focus;
      if (!chat() && (!text(value) || [...value].length > 1000)) {
        message = '请写下 1 到 1000 个字的提议。';
        focus = 'text';
      } else if (pool.length > 16 || pool.some(m => !names.has(m)) || !organizers().length ||
                 (organizer !== null && !organizers().includes(organizer))) {
        message = '请核对邀请范围，最多 16 位同伴，至少要有一位可以张罗。';
        focus = 'organizer';
      } else if (pool.length + Number(host) < size || !games.length ||
                 !games.every(g => playable().some(p => p.id === g))) {
        message = '请选够人数，并选择支持该人数的玩法。';
        focus = 'size';
      } else if (!fits(draft.minutes,1440) || !fits(draft.call_limit,20) || !fits(draft.game_limit,500)) {
        message = '请填写整数。期限 1–1440 分钟，组局 1–20 次，游戏 1–500 次。';
        focus = !fits(draft.minutes,1440) ? 'minutes' : !fits(draft.call_limit,20) ? 'call_limit' : 'game_limit';
      } else if (!status.remaining || (host && auto)) {
        message = errors.limit;
      } else {
        return send('submit',{source:{...context.source},text:value,organizer,pool:[...pool],
          games:[...games],size,host,ttl:Number(draft.minutes)*60,call_limit:Number(draft.call_limit),
          game_limit:Number(draft.game_limit),policy:auto ? 'auto' : 'confirm',current:status.current});
      }
      clearHint();
      invalid = controls.get(focus || 'submit');
      hint = node('span','notice',message);
      hint.setAttribute('role','alert');
      invalid.setAttribute('aria-invalid','true');
      invalid.parentElement.append(hint);
      invalid.focus();
      message = '';
    }

    function compose() {
      const section = node('section','compose');
      section.append(node('h3','',chat() ? '把这条消息交给同伴' : '提议玩一局'));
      if (chat()) {
        section.append(node('p','note','原话只交给张罗这局的同伴。其他人各自收到邀请，可以拒绝或改建议。'));
      } else {
        section.append(field('想对大家说什么','text'));
      }
      const people = node('fieldset','group');
      people.append(node('legend','','邀请范围'));
      const options = node('div','choices');
      status.members.forEach(({id},i) => {
        options.append(checkbox(person(id),'member-' + i,draft.pool.includes(id),on => {
          change('pool',moved(draft.pool,id,on));
          if (!on && draft.organizer === id) draft.organizer = null;
        }, !draft.pool.includes(id) && draft.pool.length >= 16));
      });
      people.append(options);
      if (!status.members.length) people.append(node('p','note','暂无可邀请的同伴。'));
      const unavailable = draft.pool.filter(m => !names.has(m));
      if (unavailable.length) {
        people.append(node('p','note','有同伴已不可用，请重新核对范围。'),
          button('移除不可用成员','remove',() => {
            change('pool',draft.pool.filter(m => names.has(m)));
            if (!draft.pool.includes(draft.organizer)) draft.organizer = null;
            render('organizer');
          }));
      }
      section.append(people);
      const range = node('div','grid');
      const seats = [...new Set(status.games.flatMap(g => g.sizes))]
        .filter(n => n <= draft.pool.length + Number(draft.host) || n === draft.size).sort((a,b) => a-b);
      range.append(select('谁来张罗','organizer',[[null,'让他们自己选'],...organizers().map(m => [m,person(m)])]),
        select('总人数','size',seats.map(n => [n,n+' 人'])),
        checkbox('我也参加，占一席','host',draft.host,on => change('host',on)));
      section.append(range);
      const order = draft.organizer ? [draft.organizer,...draft.pool.filter(m => m !== draft.organizer)] : draft.pool;
      section.append(node('p','note',order.length ?
        '邀请顺序　' + group(order) + '。先问组织者，再按顺序邀请和补位。勾选不代表同意。' :
        '请先选希望邀请的同伴。'));
      const choices = node('fieldset','group');
      choices.append(node('legend','','可选玩法'));
      const available = node('div','choices');
      for (const g of playable()) {
        available.append(checkbox(g.name,'game-' + g.id,draft.games.includes(g.id),
          on => change('games',moved(draft.games,g.id,on))));
      }
      choices.append(available);
      if (!draft.games.length || draft.games.some(key => !playable().some(g => g.id === key))) {
        choices.append(node('p','note','请核对当前人数支持的玩法。'));
      }
      section.append(choices);
      const limits = node('div','grid');
      limits.append(field('有效期（分钟）','minutes',1440),field('组局调用上限（次）','call_limit',20),
        field('游戏调用上限（次）','game_limit',500));
      section.append(limits,node('p','note','两项分别计次，沉默和失败也会占用组局次数。开桌后可能立即开始推理并产生费用。'),
        checkbox('本次人齐自动开','auto',draft.auto,on => change('auto',on),draft.host));
      policyNote = node('p','note',policyText());
      section.append(policyNote);
      const actions = node('div','actions');
      actions.append(button('发出提议','submit',submit,true,!!pending || !status.remaining),
        button('重置','reset',() => {
          dirty = false;
          draft = fresh();
          message = '';
          render(chat() ? 'organizer' : 'text');
        }));
      section.append(actions);
      return section;
    }

    function render(focus) {
      if (disposed) return;
      clearHint();
      const previous = doc.activeElement;
      const local = root.contains(previous);
      if (local) savedFocus = [...controls].find(([,el]) => previous === el)?.[0];
      const key = focus ?? savedFocus;
      const selection = local && previous.name === 'text' && !focus ?
        [previous.selectionStart,previous.selectionEnd,previous.selectionDirection] : null;
      controls = new Map();
      const shell = node('section','');
      shell.className = 'away-gathering';
      const top = node('div','row');
      top.append(node('h2','',status?.items.length ? '组局进度' : '本次提议'));
      if (context) top.append(button('刷新进度','refresh',() => update(context),false,false));
      shell.append(top);
      const notice = node('div','notice');
      notice.setAttribute('role','status');
      if (message) notice.append(node('p','',message));
      if (pending && !loading && status) {
        const busy = pending.command.action === 'gathering.confirm' && status.busy;
        notice.append(button('用原编号核对','retry',write,true,busy));
      }
      shell.append(notice);
      if (status) {
        shell.append(node('p','note',status.remaining ? '组局还可调用 ' + status.remaining + ' 次。' : '组局额度已用完。'));
        if (status.busy) shell.append(node('p','notice','有一桌正在进行，请先处理当前房间。'));
        // Keep the selected or newest result and actionable cards in reach.
        // Earlier outcomes must not push a new request behind a long history.
        const earlier = [];
        for (const card of status.items) {
          if (card === status.items[0] || liveCard(card) || card.room_id === status.current) {
            shell.append(cardView(card));
          } else earlier.push(card);
        }
        if (!chat() || !status.items.length) shell.append(compose());
        if (earlier.length) {
          shell.append(node('h2','','之前的提议'));
          for (const card of earlier) shell.append(cardView(card));
        }
      }
      root.replaceChildren(shell);
      const target = controls.get(key);
      if (!loading) {
        if (target && !target.disabled && (local || !previous || previous === doc.body || !previous.isConnected)) {
          target.focus({preventScroll:!focus});
          if (selection && key === 'text') target.setSelectionRange?.(...selection);
        }
        savedFocus = null;
      }
    }

    function destroy() {
      disposed = true;
      serial++;
      draft = context = pending = retry = status = names = null;
      versions.clear();
      controls.clear();
      root.replaceChildren();
    }

    return {ready:update(ports.context),update,destroy};
  }

  window.AgentBoardGathering = {mount};
})();
