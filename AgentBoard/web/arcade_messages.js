'use strict';

(() => {
  const sources = {all:'全部',mine:'与我',dm:'角色私聊',group:'群聊'};
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const token = key => JSON.stringify([key.source,key.id,key.member]);
  const same = (a,b) => a && b && token(a) === token(b);
  const route = c => JSON.stringify([c.member,c.source,c.participants,c.q,c.key && token(c.key),c.anchor]);
  const clock = new Intl.DateTimeFormat('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  const revoked = code => code === 'forbidden' || code === 'stale';
  const errors = {
    forbidden:'当前无权查看这段会话，内容已清除。',
    stale:'会话或消息已失效，请重新选择。',
    unavailable:'暂时无法读取消息，请重试。',
    busy:'当前操作尚未结束，请稍后重试。',
    storage:'未收到发送回执，草稿已保留。请到原会话核对或重试。',
    conflict:'内容已更新，请重新读取。'
  };

  function mount(root,ports) {
    const doc = root.ownerDocument;
    const actions = new WeakMap();
    function el(tag,part,text) {
      const node = doc.createElement(tag);
      if (part) node.className = 'arcade-messages-' + part;
      if (text !== undefined) node.textContent = text;
      return node;
    }
    function mark(node,name) {
      node.setAttribute('data-arcade-messages-focus',name);
      return node;
    }
    function button(text,fn,part='link',name=text) {
      const b = mark(el('button',part,text),name);
      b.type = 'button';
      actions.set(b,fn);
      return b;
    }
    function label(node,text) {
      node.setAttribute('aria-label',text);
      return node;
    }
    const page = el('div');
    page.className = 'arcade-messages';
    const grid = el('div','grid');
    const sidebar = label(el('section','side'),'消息列表');
    const reader = label(el('section','reader'),'会话正文');
    const list = label(el('div','list'),'会话');
    const stream = mark(label(el('div','stream'),'消息记录'),'stream');
    stream.tabIndex = 0;
    const search = mark(label(el('input','search'),'搜索编号、群名或聊天内容'),'search');
    search.type = 'search';
    search.placeholder = '搜编号、群名或聊天内容';
    search.autocomplete = 'off';
    const picker = mark(label(el('select','picker'),'按角色筛选'),'picker');
    const title = el('div','title');
    const goBack = button('返回上页',() => act('back'));
    title.append(el('h1',null,'消息'),goBack,picker);
    const tabs = label(el('div','tabs'),'会话类型');
    tabs.setAttribute('role','group');
    const filters = el('div','filters');
    const status = el('div','status');
    status.setAttribute('role','status');
    const feedback = el('div','feedback');
    feedback.setAttribute('role','status');
    const toolbar = el('div','toolbar');
    toolbar.append(title,search,tabs,filters,status);
    sidebar.append(toolbar,list);
    grid.append(sidebar,reader);
    page.append(grid);
    root.replaceChildren(page);

    let context, people, source, pinned, query, selected, reading;
    let listVersion = 0, detailVersion = 0, destroyed = false;
    let rows = [], listCursor, pages, listTop = 0, thread, lines, cursor, editor, send;
    let activeAction = null, loadingEarlier = false, membersPanel = null;
    const positions = new Map(), lineNodes = new Map(), rowNodes = new Map();
    const option = (id,text) => {
      const node = el('option',null,text);
      node.value = id;
      return node;
    };
    const name = id => people.get(id).number + ' ' + people.get(id).name;
    const choices = Object.entries(sources).map(([value,text]) => {
      const b = button(text,() => { source = value; reload(); },'tab');
      tabs.append(b);
      return [value,b];
    });

    function validKey(key) {
      if (!positive(key?.id)) return false;
      if (key.source === 'mine') return people.has(key.member);
      return ['group','dm'].includes(key.source) && key.member === undefined;
    }
    function validThread(t) {
      if (!validKey(t?.key) || !Array.isArray(t.members) || !t.members.every(id => people.has(id)) ||
          new Set(t.members).size !== t.members.length) return false;
      if (t.key.source === 'mine') return t.members.length === 1 && t.members[0] === t.key.member;
      return t.key.source === 'dm' ? t.members.length === 2 : t.members.length >= 2;
    }
    function matches(t) {
      return validThread(t) && (source === 'all' || source === t.key.source) &&
        query.participants.every(id => t.members.includes(id));
    }
    function parse() {
      const ids = new Set(pinned);
      if ([...ids].some(id => !people.has(id))) return {error:'所选角色已不可用，请重置筛选。'};
      // Remove only whole numeric terms. The remaining text is a literal
      // substring, including any repeated spaces or punctuation.
      const words = search.value.split(/(\s+)/);
      for (let i = 0; i < words.length; i += 2) {
        const word = words[i];
        if (!/^\d+$/.test(word)) continue;
        const id = ports.resolve(word);
        if (!people.has(id) || people.get(id).number !== word) return {error:'编号无效，请输入完整的角色编号。'};
        ids.add(id);
        words[i] = words[i + 1] = '';
      }
      const q = words.join('').trim();
      if (ids.size > 16) return {error:'一次最多筛选 16 位角色。'};
      if ([...q].length > 100) return {error:'搜索文字不能超过 100 个字。'};
      return {source,participants:[...ids],q,limit:20};
    }
    function reset() {
      source = 'all';
      pinned = [];
      search.value = '';
      reload();
      search.focus();
    }
    function showFilters() {
      for (const [s,b] of choices) b.setAttribute('aria-pressed',String(source === s));
      picker.replaceChildren(option('','按角色'),...[...people.keys()].map(id => option(id,name(id))));
      picker.value = '';
      filters.replaceChildren();
      for (const id of query.participants || []) {
        const b = button('',() => {
          pinned = pinned.filter(other => other !== id);
          search.value = search.value.replace(/(^|\s)(\d+)(?=\s|$)/g,
            (match,space,n) => n === people.get(id).number ? '' : match).trim();
          reload();
          search.focus();
        },'tag','remove-' + id);
        label(b,'移除筛选 ' + name(id));
        b.append(ports.badge(id,{size:'sm'}),people.get(id).name,'×');
        filters.append(b);
      }
      if (source !== 'all' || pinned.length || search.value) filters.append(button('重置',reset));
      search.setAttribute('aria-invalid',String(!!query.error));
    }

    // A checkpoint holds only navigation state. Re-reading by key is mandatory
    // even when the host remounts this page in response to a refresh.
    function position() {
      const pos = {top:stream.scrollTop};
      const rect = stream.getBoundingClientRect?.();
      if (!rect?.height) return pos;
      for (const [id,node] of lineNodes) {
        const box = node.getBoundingClientRect();
        if (box.bottom > rect.top) {
          pos.anchor = id;
          pos.offset = box.top - rect.top;
          break;
        }
      }
      pos.end = stream.scrollTop + stream.clientHeight >= stream.scrollHeight - 2;
      return pos;
    }
    function snapshot() {
      // A display:none mobile list reports zero even when it was scrolled.
      if (list.clientWidth !== 0) listTop = list.scrollTop;
      if (thread && reader.contains(stream)) positions.set(token(thread.key),position());
      const focus = page.contains(doc.activeElement) ?
        doc.activeElement.getAttribute('data-arcade-messages-focus') : null;
      return {source,pinned:[...pinned],query:search.value,selected,reading,
        listTop,pages,position:selected && positions.get(token(selected)),membersOpen:!!membersPanel?.open,focus};
    }
    function remember() {
      if (!destroyed) ports.remember(snapshot());
    }
    function place(pos) {
      const node = pos && lineNodes.get(pos.anchor);
      if (node && !pos.end && stream.getBoundingClientRect) {
        stream.scrollTop += node.getBoundingClientRect().top - stream.getBoundingClientRect().top - (pos.offset || 0);
      } else {
        stream.scrollTop = pos && !pos.end ? pos.top || 0 : stream.scrollHeight || 0;
      }
    }
    function clearReader() {
      detailVersion++;
      loadingEarlier = false;
      thread = editor = send = activeAction = membersPanel = null;
      cursor = null;
      lines = [];
      lineNodes.clear();
      feedback.replaceChildren();
      stream.replaceChildren();
      reader.replaceChildren();
    }
    function backToList() {
      remember();
      clearReader();
      reading = false;
      grid.setAttribute('data-reading','false');
      list.scrollTop = listTop;
      reader.append(el('p','hint','选择一段会话查看消息'));
      (selected && rowNodes.get(token(selected)) || search).focus({preventScroll:true});
      remember();
    }
    function errorView(code,fromList=false) {
      const message = errors[code] || '读取失败，请重试。';
      const pos = selected && positions.get(token(selected));
      const retry = () => reload({selected,reading,position:pos,listTop,pages});
      clearReader();
      if (revoked(code) || fromList) {
        listVersion++;
        positions.clear();
        if (pos) positions.set(token(selected),pos);
        rowNodes.clear();
        rows = [];
        list.replaceChildren();
        status.textContent = '';
      }
      const note = el('div','empty');
      note.setAttribute('role','alert');
      const again = button('重试',retry,'primary');
      note.append(el('p',null,message),again);
      if (reading) {
        note.append(button('返回列表',backToList));
        if (context.canBack) note.append(button('返回上页',() => act('back')));
        reader.replaceChildren(note);
        if (!rows.length) list.replaceChildren(el('p','hint',message),button('重新读取列表',() => reload({listOnly:true})));
      } else {
        list.replaceChildren(note);
      }
      if (!page.contains(doc.activeElement)) again.focus({preventScroll:true});
      remember();
    }
    async function request(action,payload) {
      try {
        const result = await ports.request({action,payload});
        if (result?.ok && !Array.isArray(result.data?.items)) return null;
        return result;
      }
      catch { return {ok:false,error:{code:'unavailable'}}; }
    }
    async function act(method,value,trigger) {
      if (activeAction || destroyed) return;
      const turn = detailVersion;
      activeAction = method;
      remember();
      if (trigger) trigger.disabled = true;
      if (editor) editor.readOnly = true;
      let result;
      try { result = await ports[method](value); }
      catch { result = null; }
      if (destroyed || turn !== detailVersion) return;
      activeAction = null;
      if (trigger) trigger.disabled = false;
      if (editor) editor.readOnly = false;
      if (!result?.ok) {
        const code = result?.error?.code;
        if (revoked(code)) return errorView(code);
        const message = method === 'send' && !result ? errors.storage : errors[code] || '操作未完成，请重试。';
        if (reading) feedback.textContent = message;
        else status.textContent = message;
      } else if (method === 'send') {
        // Normally the host has already entered the original conversation.
        if (ports.draft(value.key) === value.text) ports.draft(value.key,'');
        editor.value = ports.draft(value.key);
        send.disabled = !editor.value.trim();
        feedback.textContent = '已发送';
      } else feedback.replaceChildren();
    }
    const jump = intent => act('navigate',intent);
    function related(ids,kind) {
      const member = ids[0] ?? context.member;
      return jump({target:'messages',...(member ? {member} : {}),source:kind,participants:ids,q:''});
    }
    function emptyList(dmAvailable) {
      const empty = el('div','empty');
      const missing = source === 'dm' && !dmAvailable;
      const filtered = source !== 'all' || query.participants.length || query.q;
      empty.append(el('strong',null,missing ? '尚未接入角色私聊' :
        filtered ? '没有匹配的会话' : '还没有消息'));
      if (missing) empty.append(el('p',null,'双人讨论仍归在群聊里。'));
      const ids = query.participants;
      if (source === 'dm') {
        empty.append(button(ids.length >= 2 ? '查看共同群聊' : '查看群聊',() => related(ids,'group')));
      }
      if (source === 'dm' || source === 'group') {
        empty.append(button('查看相关消息',() => related(ids,'all')));
      }
      if (filtered) empty.append(button('重置筛选',reset,'primary'));
      return empty;
    }
    function timestamp(ts) {
      const utc = ts.replace(' ','T') + 'Z';
      const time = el('time',null,clock.format(new Date(utc)));
      time.dateTime = utc;
      time.title = ts + ' UTC';
      return time;
    }
    function row(t) {
      const key = t.key, id = token(key);
      const b = button('',() => open(key,positions.get(id),{focus:true}),'row','row-' + id);
      const badges = el('span','badges');
      const ids = t.members;
      const show = key.source === 'mine' ? 1 : 2;
      for (const member of ids.slice(0,show)) badges.append(ports.badge(member,{size:'sm'}));
      if (ids.length > show) badges.append(el('span','count','+' + (ids.length - show)));
      const copy = el('span','copy');
      const subject = el('span','subject');
      subject.append(el('strong',null,t.title || '未命名会话'));
      if (t.ts) subject.append(timestamp(t.ts));
      const preview = el('span','preview');
      const kind = key.source === 'mine' ? '与我 · #' + key.id : sources[key.source];
      preview.append(el('span','kind',kind),el('span',null,t.preview || '还没有消息'));
      copy.append(subject,preview);
      b.append(badges,copy);
      label(b,[kind,ids.map(name).join('、'),t.title,t.preview].join('，'));
      b.setAttribute('aria-current',String(!!same(selected,key)));
      rowNodes.set(id,b);
      return b;
    }
    async function loadList(turn,wanted=1) {
      const items = [];
      let dmAvailable;
      do {
        const payload = {...query};
        if (listCursor) payload.cursor = listCursor;
        const result = await request('inbox.list',payload);
        if (turn !== listVersion) return false;
        if (!result?.ok) return errorView(result?.error?.code,true);
        const data = result.data;
        if (!data.items.every(t => matches(t) && (t.key.source !== 'dm' || data.dm_available)) ||
            data.next_cursor && (!data.items.length || data.next_cursor === listCursor))
          return errorView('stale',true);
        items.push(...data.items);
        dmAvailable = data.dm_available;
        listCursor = data.next_cursor;
        pages++;
      } while (listCursor && pages < wanted);

      const top = list.scrollTop;
      rows.push(...items);
      rowNodes.clear();
      list.replaceChildren(...rows.map(row));
      if (!rows.length) list.append(emptyList(dmAvailable));
      if (listCursor) {
        const more = button('加载更多会话',async () => {
          more.disabled = true;
          const count = rows.length;
          if (await loadList(turn) && turn === listVersion && rows[count]) rowNodes.get(token(rows[count].key)).focus();
        },'more');
        list.append(more);
      }
      list.scrollTop = top;
      status.textContent = rows.length ? '已显示 ' + rows.length + ' 段会话' : '';
      remember();
      return true;
    }
    async function reload(saved={}) {
      const turn = ++listVersion;
      clearReader();
      selected = saved.selected || null;
      reading = !!selected && saved.reading;
      grid.setAttribute('data-reading',String(!!reading));
      rows = [];
      pages = 0;
      listTop = saved.listTop || 0;
      listCursor = null;
      rowNodes.clear();
      list.replaceChildren();
      list.scrollTop = 0;
      status.textContent = '';
      query = parse();
      showFilters();
      if (query.error || !people.size) {
        selected = null;
        reading = false;
        grid.setAttribute('data-reading','false');
        list.append(el('p','hint',query.error || '暂无可用角色。'));
        remember();
        return;
      }
      if (selected && (!validKey(selected) || source !== 'all' && selected.source !== source))
        return errorView('forbidden');
      if (saved.position && selected) positions.set(token(selected),saved.position);
      list.append(el('p','hint','正在读取会话…'));
      if (reading) reader.append(el('p','hint','正在读取消息…'));
      if (!saved.selected) remember();
      if (!await loadList(turn,saved.pages) || turn !== listVersion) return;
      listTop = saved.listTop || 0;
      list.scrollTop = listTop;
      const wide = reader.clientWidth > 0;
      if (reading) {
        await open(selected,saved.position,{membersOpen:saved.membersOpen});
      } else if (!selected && !saved.listOnly && wide && rows.length) {
        await open(rows[0].key);
      } else {
        reader.append(el('p','hint',rows.length ? '选择一段会话查看消息' : '暂无会话可查看'));
      }
      if (turn !== listVersion) return;
      if (saved.focus) {
        const targets = page.querySelectorAll?.('[data-arcade-messages-focus]') || [];
        [...targets].find(n => n.getAttribute('data-arcade-messages-focus') === saved.focus)
          ?.focus({preventScroll:true});
      }
      remember();
    }

    function lineNode(line) {
      const me = line.role === 'user';
      const right = me || thread.key.source === 'dm' && line.author === thread.members[1];
      const wrap = el('div','line');
      wrap.setAttribute('data-side',right ? 'right' : 'left');
      wrap.tabIndex = -1;
      const meta = el('div','meta');
      meta.append(el('strong',null,me ? '我' : name(line.author)),timestamp(line.ts));
      if (!me) wrap.append(ports.badge(line.author,{size:'md',selected:right}));
      const content = el('div','content');
      content.append(meta,el('p','bubble',line.body));
      if (me && positive(line.gather_rev) && thread.key.source !== 'dm') {
        const key = thread.key;
        const gather = button('用这条消息组局',() => act('gather',{key,message:line.id},gather),
          'gather','gather-' + line.id);
        content.append(gather);
      }
      wrap.append(content);
      lineNodes.set(line.id,wrap);
      return wrap;
    }
    function showLines() {
      lineNodes.clear();
      stream.replaceChildren();
      if (cursor) stream.append(button('查看更早的消息',earlier,'more','earlier'));
      if (!lines.length) stream.append(el('p','hint','这段会话还没有消息。'));
      for (const line of lines) stream.append(lineNode(line));
    }
    function links(t) {
      const tools = el('div','links');
      const ids = t.members;
      const pair = ids.length === 2 ? ids : query.participants.filter(id => ids.includes(id));
      if (t.key.source === 'mine') {
        const {member,id} = t.key;
        tools.append(button('原会话与续答',() => act('chat',{member,id})));
        return tools;
      }
      if (t.key.source === 'group') {
        tools.append(button('进入群聊管理',() => act('manage',t.key)));
      }
      if (pair.length === 2) {
        const [member,peer] = pair;
        const dm = t.key.source === 'dm';
        tools.append(button(dm ? '查看共同群聊' : '查看成员私聊',() => related(pair,dm ? 'group' : 'dm')),
          button('查看关系',() => jump({target:'relations',member,peer})));
      }
      return tools;
    }
    function roster(t) {
      const box = el('details','roster');
      const summary = el('summary',null,t.key.source === 'group' ?
        '群成员与可见私聊（' + t.members.length + '）' : '相关消息');
      box.append(mark(summary,'roster'));
      const members = el('div','members');
      for (const id of t.members) {
        const b = button('',() => related([id],'all'),'member','related-' + id);
        b.append(ports.badge(id,{size:'sm'}),people.get(id).name,'相关消息');
        members.append(b);
      }
      box.append(members);
      if (t.key.source === 'group' && t.members.length > 2) {
        const pairs = el('div','pairs');
        pairs.append(el('strong',null,'查询两位群成员之间的可见私聊'));
        for (const [index,first] of t.members.entries()) {
          for (const second of t.members.slice(index + 1)) {
            const pair = [first,second];
            const b = button('',() => related(pair,'dm'),'pair','dm-' + JSON.stringify(pair));
            label(b,'查询 ' + name(first) + ' 与 ' + name(second) + ' 的可见私聊');
            b.append(ports.badge(first,{size:'sm'}),'与',ports.badge(second,{size:'sm'}));
            pairs.append(b);
          }
        }
        box.append(pairs);
      }
      return box;
    }
    function composer(key) {
      const box = el('div','compose');
      editor = mark(label(el('textarea','editor'),'给 ' + name(key.member) + ' 发消息'),'draft');
      editor.rows = 2;
      editor.maxLength = 4000;
      editor.placeholder = '给 ' + name(key.member) + ' 发消息…';
      editor.value = ports.draft(key);
      send = button('发送',submit,'primary');
      send.disabled = !editor.value.trim();
      box.append(editor,send);
      return box;
    }
    function submit() {
      if (!editor || activeAction || thread?.key.source !== 'mine' || !editor.value.trim()) return;
      return act('send',{key:thread.key,text:editor.value},send);
    }
    function showReader(membersOpen) {
      const head = el('div','head');
      const heading = mark(el('h2',null,thread.title || '未命名会话'),'heading');
      heading.tabIndex = -1;
      const key = thread.key;
      const bar = el('div','bar');
      bar.append(button('返回列表',backToList,'return'),heading,
        el('span','pill',key.source === 'mine' ? '与我' : sources[key.source] + ' · 只读'));
      head.append(bar,links(thread));
      if (key.source !== 'mine') {
        membersPanel = roster(thread);
        membersPanel.open = !!membersOpen;
        head.append(membersPanel);
      }
      showLines();
      reader.replaceChildren(head,stream,feedback);
      if (key.source === 'mine') reader.append(composer(key));
      return heading;
    }

    // Never append a page under a different key, roster or message order.
    async function readPage(turn,key,before) {
      const payload = {key,limit:40};
      if (before) payload.cursor = before;
      const result = await request('inbox.detail',payload);
      if (turn !== detailVersion) return false;
      if (!result?.ok) return errorView(result?.error?.code);
      const {thread:t,items,next_cursor:next} = result.data;
      const expected = thread || rows.find(row => same(row.key,key));
      const valid = matches(t) && same(key,t.key) &&
        (!expected || JSON.stringify(t.members) === JSON.stringify(expected.members)) &&
        (!next || items.length && next !== before) &&
        items.every((line,i) => positive(line.id) && (!i || items[i-1].id < line.id) &&
          (!lines.length || line.id < lines[0].id) &&
          (line.role === 'user' ? line.author === '我' && key.source !== 'dm' :
            line.role === 'assistant' && t.members.includes(line.author)));
      if (!valid) return errorView('stale');
      thread = t;
      lines = items.concat(lines);
      cursor = next;
      return true;
    }
    async function earlier(b) {
      if (!cursor || loadingEarlier || activeAction) return;
      const turn = detailVersion, first = lines[0].id;
      loadingEarlier = true;
      b.setAttribute('aria-busy','true');
      if (!await readPage(turn,selected,cursor) || turn !== detailVersion) return;
      const pos = position();
      pos.end = false;
      const focus = doc.activeElement === b;
      showLines();
      place(pos);
      if (focus) lineNodes.get(first).focus({preventScroll:true});
      loadingEarlier = false;
      remember();
    }
    async function open(key,pos,{focus=false,membersOpen=false}={}) {
      if (list.clientWidth !== 0) listTop = list.scrollTop;
      if (thread) remember();
      clearReader();
      const turn = detailVersion;
      selected = key;
      reading = true;
      grid.setAttribute('data-reading','true');
      for (const [id,b] of rowNodes) b.setAttribute('aria-current',String(id === token(key)));
      reader.append(el('p','hint','正在读取消息…'),button('返回列表',backToList,'return'));
      remember();
      do {
        if (!await readPage(turn,key,cursor) || turn !== detailVersion) return;
      } while (pos?.anchor && cursor && lines[0].id > pos.anchor);
      if (pos?.anchor && !lines.some(line => line.id === pos.anchor)) return errorView('stale');
      const heading = showReader(membersOpen);
      place(pos);
      if (focus) heading.focus({preventScroll:true});
      remember();
    }

    function click(event) {
      const b = event.target.closest('button');
      if (!b || !page.contains(b) || b.disabled) return;
      event.stopPropagation();
      actions.get(b)?.(b);
    }
    function input(event) {
      if (event.target === search && !event.isComposing) reload();
      if (event.target === editor && !activeAction) {
        ports.draft(thread.key,editor.value);
        send.disabled = !editor.value.trim();
        feedback.replaceChildren();
      }
    }
    function keys(event) {
      if (event.key !== 'Enter') return;
      event.stopPropagation();
      if (event.target === editor && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        submit();
      }
    }
    function pick() {
      if (!people.has(picker.value)) return;
      if (!pinned.includes(picker.value)) pinned.push(picker.value);
      reload();
    }
    const listeners = [[page,'click',click],[page,'input',input],[page,'keydown',keys],
      [picker,'change',pick],[list,'scroll',remember],[stream,'scroll',remember],[page,'focusin',remember]];
    for (const [node,type,fn] of listeners) node.addEventListener(type,fn);

    async function update(next) {
      if (destroyed) return;
      const previous = context && route(context) === route(next) ? snapshot() : null;
      context = next;
      people = new Map(next.directory.filter(m => m.enabled).map(m => [m.id,m]));
      goBack.hidden = !next.canBack;
      positions.clear();
      const saved = Array.isArray(next.restore?.pinned) ? next.restore : previous || {
        source:next.source,pinned:next.participants,query:next.q,selected:next.key,
        reading:!!next.key,position:next.anchor ? {anchor:next.anchor} : null
      };
      source = saved.source;
      pinned = [...saved.pinned];
      search.value = saved.query;
      await reload(saved);
    }
    function destroy() {
      if (destroyed) return;
      destroyed = true;
      listVersion++;
      for (const [node,type,fn] of listeners) node.removeEventListener(type,fn);
      clearReader();
      positions.clear();
      rowNodes.clear();
      root.replaceChildren();
    }
    return {ready:update(ports.context),update,destroy};
  }

  window.AgentBoardArcadeMessages = Object.freeze({mount});
})();
