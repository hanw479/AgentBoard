'use strict';

window.AgentBoardRelationshipStory = (() => {
  const axes = {trust:'信任', cooperation:'合作', competition:'竞争'};
  const games = {wolf:'狼人杀', millions:'百万美金', beacon:'灯塔接力'};
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const timestamp = n => Number.isSafeInteger(n) && n >= 0;
  const signed = n => n === 1 || n === -1;
  const tendency = n => n === 1 ? '增强' : '减弱';
  const ref = r => positive(r?.memory_id) && positive(r.rev) ? {memory_id:r.memory_id, rev:r.rev} : null;
  const sameRef = (a, b) => a?.memory_id === b?.memory_id && a?.rev === b?.rev;
  const refKey = r => r.memory_id + '/' + r.rev;
  const orderKey = r => ({at:r.at, id:(r.memory_ref || r.ref).memory_id});
  const compare = (a, b) => a.at - b.at || a.id - b.id;
  const point = p => signed(p?.value) && timestamp(p.at) && ref(p.memory_ref) && (!('ref' in p) || ref(p.ref));
  const belongs = (d, a, b) => d?.owner === a && d.peer === b && timestamp(d.shared_games);
  const stale = code => ['forbidden','stale','conflict'].includes(code);
  const date = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});

  function when(at) {
    const time = new Date(at * 1000);
    return Number.isNaN(time.getTime()) ? '时间超出范围' : date.format(time);
  }

  function visible(item, owner, peer, personal) {
    if (!timestamp(item?.at)) return false;
    if (item.kind === 'event') {
      return Object.keys(item).every(k => ['kind','at','ref','room','round','game_type','body'].includes(k))
        && ref(item.ref) && positive(item.room) && positive(item.round)
        && Object.hasOwn(games, item.game_type) && typeof item.body === 'string' && item.body.length > 0;
    }
    if (!personal || item.kind !== 'impression' || item.owner !== owner || item.peer !== peer
        || !ref(item.memory_ref) || ('ref' in item && !ref(item.ref)) || !item.tags || 'body' in item) return false;
    const entries = Object.entries(item.tags);
    return entries.length && entries.every(([axis, value]) => Object.hasOwn(axes, axis) && signed(value));
  }

  // The highest observed revision can still be valid. Only a definite
  // rejection excludes that exact revision, including revision one.
  function observe(versions, r, revoked = false) {
    let known = versions.get(r.memory_id);
    if (!known || known.rev < r.rev) {
      known = {rev:r.rev, revoked:false};
      versions.set(r.memory_id, known);
    }
    if (revoked && known.rev === r.rev) known.revoked = true;
  }

  function outdated(versions, r) {
    const known = versions.get(r.memory_id);
    return known && (r.rev < known.rev || (r.rev === known.rev && known.revoked));
  }

  // Keep only explicit signs, positions and source IDs. A new cursor path
  // can settle an outstanding gap without erasing a same-revision conflict.
  function evidenceState(versions, facts = new Map()) {
    return {versions, facts, missingRefs:new Set(), missingAxes:new Map(),
      displaced:new Set(), depth:null, until:null, missingSource:false};
  }

  function revisit(state, key) {
    if (!state.until || compare(key, state.until) < 0) state.until = key;
  }

  function evidenceRows(items, direction, personal) {
    const rows = items.slice();
    if (personal) {
      for (const axis of Object.keys(axes)) {
        const current = direction.ratings?.[axis];
        if (point(current)) rows.push(current);
        if (point(current?.previous)) rows.push(current.previous);
      }
    }
    return rows;
  }

  function references(rows) {
    return rows.flatMap(r => [r.memory_ref, r.ref]).filter(Boolean);
  }

  // A first page of public events cannot settle a missing axis on an older page.
  function axisConfirmed(axis, current, latest, covers, state) {
    if (!current && latest) {
      const key = orderKey(latest);
      state.missingAxes.set(axis, key);
      revisit(state, key);
      return false;
    }
    const missing = state.missingAxes.get(axis);
    return !missing || covers(missing) || (current && compare(orderKey(current), missing) >= 0);
  }

  // A newer observation displaces the current value, but the displaced
  // reference can still legitimately become the previous one.
  function matchesOrder(axis, current, notes, more, covers, state, tail) {
    const {displaced} = state;
    const [latest, prior] = notes.filter(n => Object.hasOwn(n.tags, axis));
    if (!axisConfirmed(axis, current, latest, covers, state)) return false;
    if (!current) return true;
    const head = axis + '/' + refKey(current.memory_ref);
    const previous = current.previous;
    const change = head + '/adjacent';
    if (latest && compare(orderKey(latest), orderKey(current)) > 0) {
      displaced.add(head);
      revisit(state, orderKey(latest));
      return false;
    }
    const seesCurrent = sameRef(current.memory_ref, latest?.memory_ref);
    if (!seesCurrent && displaced.has(head)) return false;
    // Only adjacent observations establish a change. Equal consecutive
    // values omit previous, even if a still older value was different.
    const next = seesCurrent ? prior : latest;
    const intervening = previous && next && compare(orderKey(next), orderKey(current)) < 0
      && compare(orderKey(next), orderKey(previous)) > 0;
    // A revision can change the sign, but it never moves the observation.
    const boundary = tail?.[axis];
    const adjacent = seesCurrent || (boundary && compare(boundary, orderKey(current)) === 0);
    if (intervening || (adjacent && next && !previous && next.tags[axis] !== current.value)) {
      displaced.add(change);
      revisit(state, orderKey(next));
      return false;
    }
    if (!displaced.has(change)) return true;
    if (!seesCurrent) return false;
    if (prior || !more) return true;
    // The withdrawn point's position may already be covered. We still
    // need the next tag on this axis, or a verified end of the timeline.
    state.seekingPrevious = true;
    return false;
  }

  // The cursor is opaque. The previous page's last key is an exclusive
  // upper bound. A terminal page covers everything below that bound.
  function consistent(direction, items, {personal, before, more, tail, blocked, retryNotes}, state) {
    state.seekingPrevious = false;
    const events = items.filter(r => r.kind === 'event');
    const rooms = new Set(events.map(r => r.game_type + '/' + r.room));
    const complete = !before && !more;
    const gamesMatch = rooms.size <= direction.shared_games && (!complete || rooms.size === direction.shared_games);
    // A public event has no overview rating. Its own verified timeline
    // row and a consistent room count suffice even if a private tag is missing.
    if (gamesMatch) for (const e of events) observe(state.versions, e.ref);
    if (!personal) return gamesMatch;
    let valid = gamesMatch;

    const notes = items.filter(r => r.kind === 'impression');
    const sources = new Map(events.map(e => [e.ref.memory_id,e.ref]));
    const confirmed = new Set();
    const end = more ? orderKey(items.at(-1)) : null;
    function covers(key) {
      return (!before || compare(key, before) < 0) && (!end || compare(key, end) >= 0);
    }
    // A missing row is not a revocation. Require the same reference to
    // reappear in a fresh timeline before accepting it in the overview.
    function missing(r, key) {
      state.missingRefs.add(r.memory_id);
      if (key) revisit(state, key);
      else state.missingSource = true;
      valid = false;
    }
    // Missing tags provide no contrary value. Explicit values, creation
    // times and the identity of the originating game cannot change in-place.
    function checkFacts(row, tags) {
      const r = row.memory_ref, key = refKey(r), source = row.ref?.memory_id ?? null;
      const fact = state.facts.get(key) || {at:row.at, source, tags:{}};
      if (fact.at !== row.at || fact.source !== source) fact.conflict = true;
      for (const [axis, value] of Object.entries(tags)) {
        if (Object.hasOwn(fact.tags, axis) && fact.tags[axis] !== value) fact.conflict = true;
        else fact.tags[axis] = value;
      }
      if (fact.conflict) valid = false;
      state.facts.set(key, fact);
      return !fact.conflict;
    }
    function checkSource(r) {
      if (!r.ref) return;
      if (!direction.shared_games) valid = false;
      if (!sources.has(r.ref.memory_id) && (complete || state.missingRefs.has(r.ref.memory_id))) missing(r.ref);
    }
    for (const note of notes) {
      checkFacts(note, note.tags);
      checkSource(note);
    }
    for (const axis of Object.keys(axes)) {
      const current = direction.ratings?.[axis], previous = current?.previous;
      for (const p of [current, previous]) {
        if (p == null) continue;
        if (!point(p)) return false;
        const stable = checkFacts(p, {[axis]:p.value});
        checkSource(p);
        const note = notes.find(row => row.memory_ref.memory_id === p.memory_ref.memory_id);
        if (!note) {
          if (covers(orderKey(p))) missing(p.memory_ref, orderKey(p));
          else if (state.missingRefs.has(p.memory_ref.memory_id)) {
            // An immediately corrected overview can itself corroborate the
            // exact earlier-page row. Manual retries follow new cursors.
            const matched = stable && retryNotes?.some(n => sameRef(n.memory_ref, p.memory_ref)
              && sameRef(n.ref, p.ref) && n.tags[axis] === p.value);
            if (!matched) missing(p.memory_ref, orderKey(p));
            else if (!p.ref || (direction.shared_games && !outdated(state.versions, p.ref)
                && !state.missingRefs.has(p.ref.memory_id))) observe(state.versions, p.memory_ref);
          }
        } else if (!sameRef(p.memory_ref, note.memory_ref) || !sameRef(p.ref, note.ref)
            || !Object.hasOwn(note.tags, axis)) {
          missing(p.memory_ref, orderKey(p));
        } else confirmed.add(note);
      }
      if (!matchesOrder(axis, current, notes, more, covers, state, tail)) valid = false;
    }
    // A denial on another ID must not discard an independently verified
    // revision. A lone overview or a missing row proves no replacement.
    for (const note of notes) {
      const id = note.memory_ref, source = note.ref;
      if (outdated(state.versions, id) || state.facts.get(refKey(id)).conflict) continue;
      const event = source && sources.get(source.memory_id);
      if (source && (!direction.shared_games || outdated(state.versions, source) ||
          (event ? !sameRef(source, event) : complete))) continue;
      // An authorized timeline with the exact originating game is also a
      // witness if the overview lags behind, but never in a rejected batch.
      if (confirmed.has(note) || (!blocked && gamesMatch && event)) observe(state.versions, id);
    }
    return valid;
  }

  // Forward navigation and recovery apply the very same exclusive boundary.
  // Only the last observation per axis can be adjacent on the following page.
  function readPage(page, path, owner, peer, personal) {
    const prior = path.at(-1);
    const items = page.items.filter(item => visible(item, owner, peer, personal));
    const cursor = page.next_cursor;
    if ((prior || cursor !== null) && items.length !== page.items.length) return null;
    if (cursor !== null && (!items.length || typeof cursor !== 'string'
        || !cursor || cursor.includes('\0') || [...cursor].length > 2048 || path.some(p => p.cursor === cursor))) {
      return null;
    }
    let last = prior?.before;
    const tail = personal ? {...prior?.tail} : {};
    const ids = new Set();
    for (const item of items) {
      const key = orderKey(item);
      if (last && compare(key, last) >= 0) return null;
      // Count the row itself, never its reference to a shared game.
      if (ids.has(key.id) || path.some(p => p.ids.has(key.id))) return null;
      ids.add(key.id);
      last = key;
      if (item.kind === 'impression') {
        for (const axis of Object.keys(item.tags)) tail[axis] = key;
      }
    }
    return {items, next:cursor === null ? null : {cursor, before:last, tail, ids}};
  }

  function mount(root, ports) {
    const doc = root.ownerDocument;
    let generation = 0, destroyed = false, handlers = new WeakMap();
    let names, member, companion, card, reversed, destination, versions, clearInvalid, missing = [];
    const checks = new Map();
    function resetEvidence() {
      for (const check of checks.values()) check.facts.clear();
      checks.clear();
      versions?.clear();
      versions = new Map();
    }

    function el(tag, cls, text) {
      const node = doc.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    }
    function box(cls, ...children) {
      const node = el('div', cls);
      node.append(...children);
      return node;
    }
    const hint = text => el('p', 'rs-hint', text);
    function button(label, action, cls = '') {
      const node = el('button', cls, label);
      node.type = 'button';
      handlers.set(node, action);
      return node;
    }
    function act(event) {
      const control = event.target.closest(event.type === 'click' ? 'button' : 'select');
      if (control && control.getAttribute('aria-disabled') !== 'true') handlers.get(control)?.(control);
    }
    root.addEventListener('click', act);
    root.addEventListener('change', act);

    function picker(label, current, other, change) {
      const field = el('label', 'rs-field', label);
      const select = el('select');
      for (const [id, name] of names) {
        if (id === other) continue;
        const option = el('option', '', name);
        option.value = id;
        select.append(option);
      }
      select.value = current;
      handlers.set(select, () => {
        if (!names.has(select.value) || select.value === other || select.value === current) return;
        change(select.value);
        missing = [];
        reversed = false;
        load([], label);
      });
      field.append(select);
      return {field, select};
    }

    function comparison(direction, personal, open) {
      const panel = el('section', 'rs-overview');
      const count = el('p', 'rs-count', '共同参与 ');
      count.append(el('strong', '', direction.shared_games), ' 局');
      panel.append(el('h3', '', '熟悉度'), count, hint('只计已确认的公开对局，同局多轮只计一次。'),
        hint('亲近程度和默契暂无依据。'));
      if (!personal) return panel;

      function observation(axis, data, earlier) {
        const text = (earlier ? '上次' : '') + tendency(data.value);
        const jump = button(text + ' · ' + when(data.at),
          () => open({target:'card', member:direction.owner, ref:ref(data.memory_ref)}), 'rs-link');
        jump.setAttribute('aria-label', axis + text + '，' + when(data.at) + '，查看原卡记录');
        const line = box('rs-point', jump);
        if (data.ref) {
          const source = button('原局', () => open({target:'source', ref:ref(data.ref)}), 'rs-link');
          source.setAttribute('aria-label', axis + text + '，查看公开原局');
          line.append(source);
        }
        return line;
      }

      panel.append(el('h3', 'rs-private', '个人评价'), hint('点标记回原卡。方向变化时显示上次标记。'));
      for (const [key, axis] of Object.entries(axes)) {
        const current = direction.ratings?.[key];
        const row = box('rs-axis', el('strong', '', axis));
        if (point(current)) {
          const values = box('rs-values', observation(axis, current, false));
          const prev = current.previous;
          if (point(prev) && current.value !== prev.value && prev.memory_ref.memory_id !== current.memory_ref.memory_id) {
            values.append(observation(axis, prev, true));
          }
          row.append(values);
        } else row.append(hint('暂无依据'));
        panel.append(row);
      }
      return panel;
    }

    function record(item, recent, open) {
      const entry = el('li', 'rs-entry');
      const links = box('rs-actions');
      let title, text;
      if (item.kind === 'event') {
        title = games[item.game_type] + ' · 第 ' + item.round + ' 轮';
        text = item.body;
        if (recent) entry.append(el('p', 'rs-recent', '最近共同经历'));
        links.append(hint('对局编号 ' + item.room));
      } else {
        title = '个人标记';
        text = Object.entries(axes).filter(([k]) => Object.hasOwn(item.tags, k))
          .map(([k, name]) => name + tendency(item.tags[k])).join(' · ');
        links.append(button('查看原卡', () => open({target:'card', member:item.owner, ref:ref(item.memory_ref)}), 'rs-link'));
      }
      if (item.ref) links.append(button('查看原局', () => open({target:'source', ref:ref(item.ref)}), 'rs-link'));
      entry.append(box('rs-line', el('strong', '', title), el('time', 'rs-hint', when(item.at))),
        el('p', 'rs-text', text), links);
      return entry;
    }

    async function load(cursors = [], focus = '', retryNotes = null) {
      if (destroyed) return;
      const ticket = ++generation;
      const active = () => ticket === generation && !destroyed;
      clearInvalid = null;
      handlers = new WeakMap();
      const shell = el('section', 'relationship-story');
      const heading = el('h2', '', '双向关系');
      const head = box('rs-line', heading);
      shell.append(head);
      root.replaceChildren(shell);
      if (names.size < 2) {
        shell.append(hint('至少需要两位已启用的成员才能查看共同经历。'));
        return;
      }

      const [owner, peer] = reversed ? [companion, member] : [member, companion];
      const first = picker('成员', member, companion, id => { member = id; });
      const second = picker('同伴', companion, member, id => { companion = id; });
      const refresh = button('刷新', () => load([], 'refresh'), 'rs-link');
      refresh.setAttribute('aria-disabled', 'true');
      head.append(refresh);
      const directions = box('rs-choices');
      directions.setAttribute('role', 'group');
      directions.setAttribute('aria-label', '查看方向');
      let selected;
      for (const flip of [false, true]) {
        const [from, to] = flip ? [companion, member] : [member, companion];
        const tab = button(names.get(from) + ' 对 ' + names.get(to), () => {
          if (reversed === flip) return;
          reversed = flip;
          load([], 'direction');
        });
        tab.setAttribute('aria-pressed', String(flip === reversed));
        if (flip === reversed) selected = tab;
        directions.append(tab);
      }

      const notice = box('rs-notice');
      notice.setAttribute('role', 'status');
      const content = box('rs-content');
      content.setAttribute('aria-busy', 'true');
      const status = hint('正在核对共同经历…');
      status.setAttribute('role', 'status');
      shell.append(box('rs-pair', first.field, second.field), directions, notice, content, status);
      const restore = {成员:first.select, 同伴:second.select, direction:selected, refresh};
      if (focus === 'page') {
        status.tabIndex = -1;
        status.focus();
      } else restore[focus]?.focus({preventScroll:true});

      function complete() {
        content.setAttribute('aria-busy', 'false');
        status.textContent = '';
        refresh.setAttribute('aria-disabled', 'false');
      }
      function failure(code, detail) {
        if (code === 'forbidden') resetEvidence();
        clearInvalid = null;
        complete();
        content.replaceChildren();
        const expired = stale(code) || (code === 'invalid' && cursors.length > 0);
        const restart = expired && cursors.length > 0;
        const retry = button(restart ? '返回最新记录' : '重试',
          () => load(expired ? [] : cursors, 'page'));
        const message = restart ? '这页记录已失效，请从最新记录重新查看。'
          : expired ? '记录或查看权限已变化，请重新读取。' : '暂时无法读取共同经历。';
        notice.replaceChildren(hint(detail || message), retry);
        if (doc.activeElement === status || expired) retry.focus();
      }

      let navigating = false;
      async function open(intent) {
        if (!active() || !clearInvalid || navigating) return;
        navigating = true;
        notice.replaceChildren(hint('正在打开…'));
        let result;
        try { result = await ports.navigate(intent); }
        catch { result = null; }
        // Changing pages retires this DOM, not a definite rejection in
        // the same authorization scope. Never overwrite an unrelated view.
        if (scope === versions && result?.ok === false && result.error?.code === 'stale') {
          observe(scope, intent.ref, true);
          if (!active()) return clearInvalid?.();
        }
        if (!active() || !clearInvalid) return;
        navigating = false;
        if (result?.ok === true) {
          observe(scope, intent.ref);  // The host checked an exact target outside the current page.
          notice.replaceChildren();
        } else if (stale(result?.error?.code)) failure(result.error.code);
        else {
          const retry = button('重试', () => open(intent));
          notice.replaceChildren(hint('暂时无法打开这条记录。'), retry);
          retry.focus();
        }
      }

      let pair;
      try {
        pair = await ports.request({action:'relationship_story.pair', payload:{owner:member, peer:companion}});
      } catch {
        if (active()) failure('unavailable');
        return;
      }
      if (!active()) return;
      if (pair?.ok !== true) return failure(pair?.error?.code);
      if (!belongs(pair.data?.forward, member, companion) || !belongs(pair.data?.reverse, companion, member)) {
        return failure('stale');
      }
      const direction = reversed ? pair.data.reverse : pair.data.forward;
      const personal = direction.private === true && card === owner;
      if (card === owner && !personal) resetEvidence();
      const scope = versions;
      const key = JSON.stringify([owner,peer]);
      const recovery = checks.get(key) ?? evidenceState(scope);
      checks.set(key, recovery);
      const {before, tail} = cursors.at(-1) || {};
      const path = cursors.slice(), batch = [];
      // One automatic restart. A manual retry can then follow a fresh
      // cursor chain to the unresolved range, allowing one page of drift.
      const replay = !retryNotes && !cursors.length && recovery.depth !== null;
      let page;
      for (;;) {
        const cursor = path.at(-1)?.cursor;
        let timeline;
        try {
          timeline = await ports.request({action:'relationship_story.timeline',
            payload:cursor ? {owner, peer, cursor} : {owner, peer}});
        } catch {
          if (active()) failure('unavailable');
          return;
        }
        if (!active()) return;
        if (timeline?.ok !== true) return failure(timeline?.error?.code);
        if (!Array.isArray(timeline.data?.items)) return failure('unavailable');
        page = readPage(timeline.data, path, owner, peer, personal);
        if (!page) return failure('stale');
        batch.push(...page.items);
        const rows = evidenceRows(batch, direction, personal);
        const refs = references(rows);
        const blocked = refs.some(r => outdated(scope, r));
        const observed = new Map();
        for (const r of refs) observe(observed, r);
        const agreed = consistent(direction, batch, {personal, before, more:!!page.next, tail, blocked, retryNotes}, recovery);
        // Keep the original depth even when another target already expired.
        if (!agreed && !retryNotes && !replay) recovery.depth = cursors.length;
        if (blocked) return failure('stale');
        if (agreed && !refs.some(r => outdated(observed, r))) {
          for (const row of batch) observe(scope, row.memory_ref || row.ref);
          break;
        }
        if (replay && page.next && path.length < recovery.depth + 1 &&
            (recovery.seekingPrevious || recovery.missingSource || (recovery.until && compare(page.next.before, recovery.until) > 0))) {
          path.push(page.next);
          continue;
        }
        if (!retryNotes && !replay) return load([], focus, batch.filter(r => r.kind === 'impression'));
        return failure('stale', '概览和时间线不一致，请重新读取。');
      }
      checks.set(key, evidenceState(scope, recovery.facts));
      cursors = path;
      const {items, next} = page, cursor = path.at(-1)?.cursor;
      const displayed = references(evidenceRows(items, direction, personal));
      clearInvalid = () => {
        if (active() && displayed.some(r => outdated(scope, r))) failure('stale');
      };

      const history = el('section', 'rs-history');
      const title = el('h3', '', '时间线');
      history.append(box('rs-line', title, hint(personal ? '持卡视角' : '公开视角')));
      if (!items.length) {
        history.append(hint(cursor ? '没有更早的记录。' : '暂无可见记录。'));
      } else {
        const list = el('ol', 'rs-timeline');
        const recent = !cursor && items.find(item => item.kind === 'event');
        for (const item of items) list.append(record(item, item === recent, open));
        history.append(list);
      }
      const pages = box('rs-pages');
      if (cursor) pages.append(button('较新记录', () => load(cursors.slice(0, -1), 'page')));
      if (next) pages.append(button('更早记录', () => load([...cursors, next], 'page')));
      if (cursor || next) history.append(pages);
      content.append(comparison(direction, personal, open), history);
      if (doc.activeElement === status) {
        title.tabIndex = -1;
        title.focus();
      }
      complete();
    }

    function update(next) {
      if (destroyed) return;
      const members = next.members.filter(m => m.enabled === true);
      if (!destination || destination.revision !== next.revision || card !== next.card_owner ||
          names.size !== members.length || members.some(m => !names.has(m.id))) resetEvidence();
      const counts = new Map();
      for (const m of members) counts.set(m.name, (counts.get(m.name) || 0) + 1);
      names = new Map(members.map(m => [m.id, counts.get(m.name) > 1 ? m.name + ' · ' + m.id : m.name]));
      const keepSelection = destination && next.member === destination.member && next.peer === destination.peer
        && card === next.card_owner && names.has(member) && names.has(companion)
        && !missing.some(id => names.has(id));
      destination = {member:next.member, peer:next.peer, revision:next.revision};
      card = next.card_owner;
      if (!keepSelection) {
        missing = [next.member, next.peer].filter(id => id != null && !names.has(id));
        member = names.has(next.member) ? next.member : names.has(card) ? card : members[0]?.id;
        companion = names.has(next.peer) && next.peer !== member ? next.peer : members.find(m => m.id !== member)?.id;
        reversed = false;
      }
      return load();
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      ++generation;
      root.removeEventListener('click', act);
      root.removeEventListener('change', act);
      root.replaceChildren();
      resetEvidence();
      handlers = names = destination = missing = versions = clearInvalid = null;
    }
    return {ready:update(ports.context), update, destroy};
  }
  return {mount};
})();
