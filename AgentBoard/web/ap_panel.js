'use strict';

/*
 * S5 host contract. Load style.css, ap_reactions.css, ap_panel.css, then defer
 * ap_reactions.js before ap_panel.js on the local workbench only. See the
 * executable lighthouse fixture in tests/ap_panel.test.js (--offline-browser).
 *
 * const panel = window.AgentBoardAfterparty.mount(root, {
 *   access:'owner', actor, members, candidate, request, subscribe, draftStore,
 *   confirmMemory, manageMemory, openSource, openCard, openRoom, prefillGame
 * });
 * await panel.ready; await panel.update({members, candidate}); panel.destroy();
 * For a game footer use mount(slot,{access:'owner',mode:'entry',members,candidate,openPanel}).
 * It only passes a locator to openPanel. Never mount or serve these assets to guests or campaigns.
 * For a confirmed source use mount(root,{...ports,ref}) or await panel.update({ref}).
 * An optional intent can open an editor. No action is written on navigation.
 * For an unconfirmed locator, host rechecks that room + round, then supplies the
 * matching public candidate via update({ref:null,candidate}). No personal fields.
 *
 * All actions use request({action,payload?,ref?,expected_rev?,request_id?}).
 * Ports return (or resolve to) {ok:true,data} or {ok:false,error:{code,message}}.
 * Navigation callbacks may omit data. subscribe(invalidate) returns unsubscribe.
 * update({access:'guest'}) revokes and destroys the view. Remount for another owner.
 * The host checks access, audience, rev and original room on every operation.
 * Supply only owner projections, UTC seconds and stable workbench member IDs.
 * S5 owns all transactions. No local storage, polling, model calls, database writes or game creation.
 *
 * AP1 alignment: S1 838d25a, S2 a8e72ce, S3 f3f8952. S5 translates existing
 * host APIs in the ports, never exposing a raw archive or a second identity.
 * members[] = trusted workbench AI {id,name,avatar?,portrait?,enabled?}, no
 * visitors, actors or model IDs. candidate is one host-verified
 * {status:'ended',verified:true,game_type,room,round,body,witnesses,ref?}.
 * openPanel({room,round,ref?}) navigates. confirmMemory({room,round,automation_rev}) -> data.ref.
 * Optional draftStore is a Map for this owner, directory and Document only.
 * Replace it on owner/directory changes. No storage or automatic resubmission.
 * manageMemory({operation,ref,member}) opens the existing revise/forget flow.
 * openSource({ref?,room?,round?,topic?,line?,
 * channel:'public',god:false,roster:false},isCurrent) checks isCurrent() before navigating.
 * openCard({member,section:'bonds',ref?}), openRoom({topic}).
 *
 * S1 album.list -> {items:[{ref,room,game_type,witnesses,at,round_count}]}.
 * album.detail(ref) -> {room,game_type,witnesses,at,rounds:[{round,ref,body}]}.
 * relation.overview/timeline({owner,peer}) -> {items,next_cursor}. Keep
 * shared_games and authorized ratings, memory_ref and tags. Only supply
 * cardOwner when S5 has verified the existing single holder management view
 * (relation_scope card, never the model view). Call update({cardOwner:null})
 * on leaving the card. Only the host grants a scope, never the browser.
 * A changed direction defaults to public data. Never return private raw text.
 * S2 feed.list({before?}) -> {items,muted,more,before}, feed.detail({id,before?})
 * -> {post,comments,more,before}. Use S2's body, created, author, generated,
 * depth, root_id, parent_id, likes, liked, unread, unread_count, comments and
 * ref directly. actor is the trusted local display ID, never sent. The port
 * may further restrict can_hide/can_delete, or label kind:'suggestion'.
 * Only for a verified public context supplement an authorized S2 item with
 * {room,hidden:false,visibility:'public',authorized:true,committed:true}.
 * Missing or withdrawn emoji is neutral. Never derive a reaction from body.
 * feed.post({body}), feed.reply({parent_id,body}) only take typed user text.
 * feed.like({id,liked}), feed.hide({id,hidden}), feed.delete/read({id}) use
 * the item's own expected_rev and no ref. feed.mute({member,muted}).
 * automation.status({room?}) -> {enabled,paused,posts,comments,invites,room_limit,
 * day_limit,caps:{room,day},today:{attempts,known_tokens,unknown_tokens},rev,warning?,...}.
 * automation.configure/pause/resume use the status rev.
 * S3 interview.prepare({members,mode,question?}) + ref -> draft. The first
 * selected member hosts. interview.start/defer({id}) use ref + expected_rev.
 * Only a started receipt with topic_id opens the existing conversation.
 * interview.list / invite.list({before?}) -> {items,more}. actions are full
 * verbs. blockers are {code,message}[], messages are never rendered verbatim.
 * invite.propose({}) keeps the original public settings. A changed roster
 * uses {game_type,members}. Both send ref only to the owner endpoint for
 * revalidation. S3 projects only config for newcomers. accept/defer/decline/
 * revoke/prefill({id}) use expected_rev. Pass {id,rev} separately to
 * prefillGame for manual confirmation. The other argument is only the
 * config={game_type,members,host,guests,options}, never a
 * create action. preflight/consume and the actual game stay with S5.
 */
window.AgentBoardAfterparty = (() => {
  const mounts = new WeakMap();
  const draftOwners = new WeakMap();
  const games = new Map([['wolf','狼人杀'],['millions','百万美金'],['beacon','灯塔接力']]);
  const axes = {trust:'信任',cooperation:'合作',competition:'竞争'};
  const tabs = {feed:'动态',album:'共同回忆',relations:'关系',invites:'再战邀约'};
  const icons = {
    sparkle:'M10 4l2.6 6.4L19 13l-6.4 2.6L10 22l-2.6-6.4L1 13l6.4-2.6L10 4Zm9-3v6m-3-3h6',
    feed:'M4 4h16v13H9l-5 4V4Zm4 5h8m-8 4h5',
    album:'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 17l6-6 4 4 3-3 5 5M15 8h.5',
    relations:'M3 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0Zm12 0a3 3 0 1 0 6 0 3 3 0 1 0-6 0ZM1 19a5 5 0 0 1 10 0m2 0a5 5 0 0 1 10 0',
    invites:'M3 3l19 9-19 9 3-9-3-9Zm3 9h16',
    refresh:'M20 9a8 8 0 1 0-1 8m1-13v5h-5',
    settings:'M3 7h5m5 0h8M3 17h9m5 0h4M8 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0Zm4 10a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0Z',
    back:'M20 12H4m7-7-7 7 7 7',
    swap:'M4 8h16l-4-4m4 12H4l4 4',
    add:'M12 4v16M4 12h16',
    link:'M9 15l6-6m-3-2 2-2a4 4 0 1 1 6 6l-2 2m-6 4-2 2a4 4 0 0 1-6-6l2-2',
    like:'M12 21 4 13C-2 6 7 1 12 7c5-6 14-1 8 6Z',
    mic:'M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0V6Zm-4 5a7 7 0 0 0 14 0m-7 7v4m-4 0h8',
    pause:'M8 5v14m8-14v14',
    check:'M4 12l5 5L20 6'
  };
  const messages = {
    source_invalid:'来源已失效或已遗忘，请从相册重新选择。',
    stale_ref:'来源版本已变更，请回到相册重新选择。',
    forbidden:'没有查看或操作这条记录的权限。',
    conflict:'记录已更新，请刷新后重试。',
    duplicate:'请求编号已使用，或已有相同邀约。请刷新查看。',
    stale:'内容或来源已失效，请刷新核对。',
    limit:'已达到当前操作的上限，请调整后再试。',
    internal:'操作未完成，请检查工作台状态。',
    busy:'当前操作正忙，请稍后再试。',
    topic_busy:'群聊正在进行或已暂停，请先结束原话题。采访草稿已保留。',
    room_busy:'已有进行中的牌桌，请先回到大厅处理。',
    invalid_source:'共同经历已失效，请从相册重新选择。',
    missing:'草稿或邀约已不可用。',
    too_few:'需要至少两位已启用并且在场的成员。',
    choose_subset:'采访最多 6 人，请缩小名单。',
    size_changed:'当前人数不符合游戏要求，请核对席位。',
    member_disabled:'有成员暂时无法参与，请检查名单或角色设置。',
    rules_changed:'可用规则发生变化，请核对新局设置。',
    duplicate_card:'每张成员卡只能占一个席位。',
    selection_changed:'名单或游戏设置已变更，请刷新核对。',
    not_accepted:'请先接受邀约并检查当前大厅状态。',
    muted:'有成员已静音，请检查散场设置。',
    cooldown:'刚刚拒绝过邀约，请稍后再试。',
    revoked:'邀约已撤回。',
    declined:'邀约已被拒绝。',
    storage:'暂时无法保存或核实操作记录。',
    transaction:'工作台未能提交这次操作。',
    too_many:'采访最多 6 人，请缩小名单。',
    missing_card:'有成员缺少可用角色卡，请检查名单。',
    guest_offline:'访客已掉线，请等待重新连接或调整新局名单。',
    active_table:'已有进行中的牌桌，请先回到大厅处理。',
    expired:'邀约已过期，请重新发起。',
    quota:'已达到生成预算，请调整额度或稍后再试。',
    offline:'连接中断，未收到回执。重试会沿用原请求编号。',
    unverified:'未收到有效结果，无法确认是否已保存。重试会沿用原请求编号。',
    unavailable:'工作台尚未连接此操作。',
    invalid:'未收到有效结果，请刷新核对。',
    cancelled:'已取消操作。'
  };
  const text = value => typeof value === 'string' ? value : '';
  const list = value => Array.isArray(value) ? value : [];
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const count = n => positive(n) ? n : 0;
  const unreadCount = post => count(post.unread_count) || (post.unread === true ? 1 : 0);
  const fault = code => ({code:typeof code==='string' && Object.hasOwn(messages,code) ? code : 'invalid'});
  const uncertain = code => code==='offline' || code==='unverified';
  const requireData = (condition,code='invalid') => { if (!condition) throw fault(code); };
  // Directory entries carry stable member IDs. Only a bare string in seats
  // encodes a guest, so a card named "guest:..." is unambiguous here.
  // Match board.valid_member, including Python's whitespace at either edge.
  const memberId = id => !!text(id) && id!=='我' && !id.includes('\0') &&
    !/^[\p{White_Space}\u001c-\u001f]|[\p{White_Space}\u001c-\u001f]$/u.test(id);
  const unique = ids => [...new Set(list(ids).filter(memberId))];
  const refOf = r => positive(r?.memory_id) && positive(r.rev) ? {memory_id:r.memory_id,rev:r.rev} : null;
  const sameRef = (a,b) => refOf(a) && a.memory_id === b?.memory_id && a.rev === b.rev;
  const origin = r => games.has(r?.game_type) && positive(r.room) && positive(r.round) &&
    (r.game_type !== 'wolf' || r.round === 1);
  const roomLabel = r => games.get(r.game_type)+' · 第 '+r.room+' 局';
  const gameLabel = r => roomLabel(r)+
    (r.game_type === 'wolf' ? ' · 终局' : ' · 第 '+r.round+' 轮');
  const timeLabel = seconds => {
    if (!positive(seconds) || seconds > 8640000000000) return '';
    return new Date(seconds*1000).toLocaleString('zh-CN',{
      year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false
    });
  };
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    b=>b.toString(16).padStart(2,'0')).join('');

  // Only these AP1 fields cross the boundary. A projected body, author, roster
  // of witnesses or a private observation is never echoed as a source of truth.
  function requestFor(action,payload,ref,rev) {
    const request = {action};
    if (payload) request.payload = payload;
    if (ref) {
      request.ref = refOf(ref);
      requireData(request.ref,'source_invalid');
    }
    if (positive(rev)) request.expected_rev = rev;
    return request;
  }

  function mount(root,ports={}) {
    if (ports.access==='owner') mounts.get(root)?.destroy();
    else mounts.get(root)?.update({access:'guest'});
    const doc = root.ownerDocument;
    const config = {access:ports.access,cardOwner:null};
    const entryOnly = config.access === 'owner' && ports.mode === 'entry';
    const events = new WeakMap(), reactions = new Map(), receipts = new Map();
    const shared = !entryOnly && config.access==='owner' && ports.draftStore;
    const draftsByPage = shared || new Map();
    const albumKey = target => 'album:'+target.ref.memory_id+':';
    const draftKey = target => target.tab==='feed' ? 'feed:'+(target.id || 'new') :
      target.tab==='album' && target.ref ? albumKey(target)+(target.editor?.trigger || 'compose') : null;

    // Persist only typed fields, their retry receipt and audience identifiers.
    // A fresh detail read must authorize the exact round/thread and recipient.
    function draftScope(target,replyTo) {
      if (target.ref) {
        const {room,round,game_type,witnesses} = target.data;
        return JSON.stringify([refOf(target.ref),room,round,game_type,witnesses]);
      }
      if (!target.id) return 'local';
      const post = target.data.post;
      const parent = replyTo && commentsFor(post,target.data.comments).find(c=>c.depth===1 && c.id===replyTo);
      if (replyTo && !parent) return null;
      const stamp = p=>[p.id,p.rev,p.author,p.visibility,refOf(p.ref)];
      return JSON.stringify([stamp(post),parent ? stamp(parent) : null]);
    }
    function discardDraft(target) {
      if (target.tab==='album' && target.ref) {
        for (const key of draftsByPage.keys()) if (key.startsWith(albumKey(target))) draftsByPage.delete(key);
      } else draftsByPage.delete(draftKey(target));
      target.draft = target.editor = target.replyTo = null;
      receipts.clear();
    }
    function parkDraft(target) {
      const key = draftKey(target);
      if (!key || !target.data) return;
      const {editor,draft,replyTo} = target;
      const interview = editor?.type==='interview';
      if (!interview && !draft?.text) return;
      const scope = draftScope(target,replyTo);
      if (!scope) return;
      draftsByPage.delete(key);
      draftsByPage.set(key,interview ? {scope,editor} : {scope,draft,replyTo});
      target.draft = target.editor = target.replyTo = null;
    }
    function leavePage(target) {
      parkDraft(target);
      receipts.clear();
    }
    function restoreDraft(target) {
      let key = draftKey(target);
      if (target.ref) {
        const intent = target.intent || target.editor?.trigger;
        key = intent ? albumKey(target)+intent : [...draftsByPage.keys()].reverse().find(k=>k.startsWith(albumKey(target)));
      }
      const saved = draftsByPage.get(key);
      if (!saved) return;
      draftsByPage.delete(key);
      const scope = draftScope(target,saved.replyTo);
      if (scope!==saved.scope ||
          (saved.editor && [...saved.editor.selected].some(id=>!available(id)))) {
        discardDraft(target);
        inform(!scope && saved.replyTo ? '原评论不在本页，已取消针对它的回复。' :
          '来源、可见成员或回复对象已改变，旧草稿已清除。');
        return;
      }
      target.draft = saved.draft;
      target.replyTo = saved.replyTo;
      if (!target.id) target.editor = saved.editor || {type:'compose',trigger:'compose'};
      delete target.intent;
    }
    function settleRestored(editing,action) {
      if (!alive() || (editing!==page.draft && editing!==page.editor)) return;
      const trigger = page.editor?.trigger;
      page.draft = page.editor = page.replyTo = null;
      if (busy) return; // The other action will repaint when it releases the form.
      const focused = doc.activeElement;
      const inEditor = content.contains(focused) && (focused.closest('form') || focused.closest('.ap-editor'));
      render(inEditor ? trigger || 'text' : null);
      if (!message) inform(action==='interview.prepare' ? '已保存到采访草稿。' :
        action==='feed.reply' ? '评论已发送。' : '动态已发布。');
    }
    let disposed = false, unsubscribe, generation = 0, statusGeneration = 0;
    let page = {tab:'feed'}, members = new Map(), candidate, unread = 0, muted;
    let candidates = [], pendingIntent, artwork;
    let settings, statusError, readingStatus = false, savingSettings = false, expressions = true;
    let loading = false, busy = false, message;
    const alive = () => !disposed && config.access === 'owner';

    function el(tag,cls,...children) {
      const node = doc.createElement(tag);
      if (cls) node.className = cls;
      for (const child of children.flat()) {
        if (typeof child === 'string' || child?.nodeType) node.append(child);
      }
      return node;
    }
    const box = (cls,...children) => el('div',cls,...children);
    const row = (...children) => box('ap-row',...children);
    const hint = value => el('p','ap-hint',value);
    const title = value => el('h3','ap-heading',value);
    const paragraph = value => el('p','ap-body',text(value));
    const badge = (value,cls='') => el('span','ap-tag '+cls,value);
    function attr(node,values) {
      for (const [key,value] of Object.entries(values)) node.setAttribute(key,String(value));
      return node;
    }
    function vector(viewBox,paths) {
      const svg = tag => doc.createElementNS('http://www.w3.org/2000/svg',tag);
      const art = attr(svg('svg'),{viewBox,'aria-hidden':true,focusable:false});
      for (const [d,fill] of paths) art.append(attr(svg('path'),{d,fill}));
      return art;
    }
    function icon(key) {
      return attr(vector('0 0 24 24',[[icons[key],'none']]),{
        width:18,height:18,stroke:'currentColor','stroke-width':1.8,
        'stroke-linecap':'round','stroke-linejoin':'round'
      });
    }
    function key(node,value) {
      node.dataset.apKey = value;
      return node;
    }
    function bind(node,callback) {
      events.set(node,callback);
      return node;
    }
    function button(id,label,fn,style='',symbol) {
      const node = key(el('button','ap-btn '+style,symbol && icon(symbol),label),id);
      node.type = 'button';
      if (fn) bind(node,fn);
      else node.disabled = true;
      return node;
    }
    const primary = (id,label,fn,symbol) => button(id,label,fn,'ap-primary',symbol);
    function pressed(node,value) { return attr(node,{'aria-pressed':!!value}); }
    function empty(symbol,heading,detail) {
      return box('ap-empty',icon(symbol),el('strong','',heading),hint(detail));
    }
    function select(id,label,options,current,onChange) {
      const input = key(el('select'),id);
      for (const [value,name] of options) {
        const option = el('option','',name);
        option.value = value;
        input.append(option);
      }
      input.value = current;
      bind(input,()=>onChange(input.value));
      return el('label','ap-field',label,input);
    }
    function check(id,label,checked,onChange) {
      const input = key(el('input'),id);
      input.type = 'checkbox';
      input.checked = checked;
      bind(input,()=>onChange(input.checked));
      return el('label','ap-check',input,el('span','',label));
    }
    function form(children,submitLabel,onSubmit,cancel) {
      const submit = key(el('button','ap-btn ap-primary',submitLabel),'submit');
      submit.type = 'submit';
      const form = el('form','ap-form',...children,row(submit,cancel));
      form.autocomplete = 'off';
      return bind(form,onSubmit);
    }
    const frame = attr(el('section',entryOnly?'ap-panel ap-launcher':'ap-panel'),{'aria-label':'散场之后'});
    const shell = box('ap-shell'), header = box('ap-head'), content = box('ap-content');
    const navigation = attr(box('ap-tabs'),{role:'group','aria-label':'散场页面'});
    const notice = attr(box('ap-notice'),{'aria-live':'polite','aria-atomic':true});
    const status = attr(box('ap-status'),{role:'status','aria-atomic':true});
    shell.append(header,navigation,notice,status,content);
    if (entryOnly) frame.append(notice,status,content);
    else frame.append(shell);

    function dispatch(e) {
      const target = e.type === 'click' ? e.target.closest('button') : e.target;
      const fn = events.get(target);
      if (!fn || !alive() || target.disabled) return;
      if (e.type === 'submit') e.preventDefault();
      fn();
    }
    function escape(e) {
      if (e.key !== 'Escape' || e.isComposing || e.defaultPrevented || !alive()) return;
      if (!busy && page.confirm) cancelConfirm();
      else if (!busy && page.editor) closeEditor();
      else if (page.parent) back();
      else return;
      e.preventDefault();
      e.stopPropagation();
    }
    function focus(id,fallback) {
      const node = [...frame.querySelectorAll('[data-ap-key]')].find(n=>n.dataset.apKey===id && !n.disabled);
      if (!node) return fallback && focus(fallback);
      node.focus({preventScroll:true});
      node.scrollIntoView?.({block:'nearest'});
    }

    function name(id) {
      const member = members.get(id);
      if (!member) return text(id);
      return member.duplicate ? member.name+' · '+id : member.name;
    }
    const names = ids => unique(ids).map(name).join('、');

    function portrait(key,id,post) {
      const member = members.get(id);
      if (!member || !window.AgentBoardReactions) return el('span','ap-initial-only',Array.from(name(id))[0]);
      const params = {access:'owner',member,enabled:expressions,room:post.room,
        hidden:post.hidden !== false || post.visibility !== 'public'};
      if (!params.hidden && expressions) {
        params.event = post.authorized === true && post.committed === true && post.emoji ?
          {member:id,room:post.room,expression:post.emoji,at:post.created,visibility:'public',
            committed:true,authorized:true} : null;
      }
      let slot = reactions.get(key);
      if (!slot) {
        const node = el('span','ap-slot');
        slot = {node,handle:window.AgentBoardReactions.mount(node,params)};
        reactions.set(key,slot);
      } else slot.handle.update(params);
      return slot.node;
    }

    function clearPortraits() {
      for (const [id,slot] of reactions) if (!alive() || !content.contains(slot.node)) {
        slot.handle.destroy();
        reactions.delete(id);
      }
    }

    function inform(value,retry,error=false,automation) {
      message = value ? {automation} : null;
      notice.replaceChildren();
      if (!message) return;
      const line = attr(box('ap-message',el('span','',value)),{role:error?'alert':'status',tabindex:-1});
      if (retry) {
        message.retry = button('retry','重试',retry,'','refresh');
        line.append(message.retry);
      }
      notice.append(key(line,'notice'));
      if (error) focus('notice');
    }

    // Normalize transport errors here. Never render an exception or server trace.
    async function invoke(port,arg,isCurrent) {
      requireData(typeof ports[port] === 'function','unavailable');
      let result;
      try {
        if (port==='prefillGame') result = await ports.prefillGame(arg.config,arg.ticket);
        else if (port==='openSource') result = await ports.openSource(arg,isCurrent);
        else result = await ports[port](arg);
      } catch { throw fault('offline'); }
      if (result?.ok !== true) throw fault(result?.error?.code);
      if (port === 'request') {
        // A write may already be committed even when its success receipt is incomplete.
        const receipt = result.data, invalid = arg.request_id ? 'unverified' : 'invalid';
        requireData(receipt && typeof receipt==='object',invalid);
        if (result.request_id!==undefined) requireData(result.request_id===arg.request_id,invalid);
        if (arg.request_id) {
          if (blocker(receipt)==='stale') throw fault('stale');
          const automation = arg.action.startsWith('automation.');
          if (automation || arg.action.startsWith('feed.')) requireData(typeof receipt.replayed==='boolean',invalid);
          if (arg.action!=='feed.mute') {
            requireData(positive(receipt.rev),invalid);
            if (!automation) requireData(positive(receipt.id) && (!arg.payload.id || arg.payload.id===receipt.id),invalid);
          }
        }
      }
      return result.data;
    }
    const read = (action,payload,ref) => invoke('request',requestFor(action,payload,ref));

    function writeRequest(action,payload,ref,rev) {
      const request = requestFor(action,payload,ref,rev);
      const fingerprint = JSON.stringify(request);
      const draft = action==='interview.prepare' ? page.editor :
        action==='feed.reply' || action==='feed.post' ? page.draft : null;
      if (draft) {
        if (draft.attempt?.fingerprint!==fingerprint) draft.attempt = {fingerprint,id:newId()};
        request.request_id = draft.attempt.id;
        return request;
      }
      if (!receipts.has(fingerprint)) receipts.set(fingerprint,newId());
      request.request_id = receipts.get(fingerprint);
      return request;
    }
    function received(arg) {
      if (arg.request_id) {
        const {request_id,...original} = arg;
        const key = JSON.stringify(original);
        if (receipts.get(key) === request_id) receipts.delete(key);
        if (page.draft?.attempt?.id===request_id) delete page.draft.attempt;
        if (page.editor?.attempt?.id===request_id) delete page.editor.attempt;
      }
    }

    // One foreground intent per page. Switching, refreshing or destroying the
    // view invalidates both late reads and continuations such as openRoom.
    async function act(port,arg,done,onRetry) {
      if (!alive() || busy || loading) return;
      const editing = page.draft || page.editor;
      const attempt = arg.request_id && editing?.attempt?.id===arg.request_id ? editing.attempt : null;
      if (attempt?.pending) return;
      if (attempt) attempt.pending = true;
      const sent = attempt && draftKey(page);
      const interview = arg.action==='interview.prepare' && page.data;
      const ticket = ++generation;
      const isCurrent = ()=>alive() && ticket===generation;
      const budgetTicket = statusGeneration, pendingBudget = readingStatus || savingSettings;
      const from = frame.contains(doc.activeElement) && doc.activeElement.dataset.apKey;
      busy = true;
      inform();
      status.textContent = '正在处理…';
      content.setAttribute('aria-busy','true');
      const controls = [...content.querySelectorAll('button,input,textarea,select')]
        .filter(n=>!n.disabled && n.dataset.apKey !== 'back');
      for (const control of controls) control.disabled = true;
      const release = () => {
        busy = false;
        for (const control of controls) control.disabled = false;
        status.textContent = '';
        content.setAttribute('aria-busy','false');
        // A parallel status read only updated the header while this action
        // had the form locked. Paint the current estimate before enabling it.
        const repaintBudget = (pendingBudget || budgetTicket!==statusGeneration) && !page.id &&
          ['feed','settings'].includes(page.tab);
        if (repaintBudget || (editing && editing!==page.draft && editing!==page.editor)) render();
        if (from && doc.activeElement === doc.body) focus(from);
      };
      try {
        const data = await invoke(port,arg,isCurrent);
        if (interview) verifyPreparation(interview,arg.payload,data);
        if (!isCurrent()) {
          // A remount may have restored this very object. Edits retire its
          // attempt. Never run the original navigation or submit a second time.
          if (attempt && editing.attempt===attempt) {
            const saved = draftsByPage.get(sent);
            if ((saved?.draft || saved?.editor)===editing) draftsByPage.delete(sent);
            else draftOwners.get(draftsByPage)?.settle?.(editing,arg.action);
          }
          return;
        }
        received(arg);
        release();
        done?.(data);
      } catch (err) {
        if (!isCurrent()) return;
        release();
        const code = fault(err?.code).code;
        if (!uncertain(code)) received(arg);
        if (port==='confirmMemory' && (code==='conflict' || code==='offline')) {
          inform(code==='conflict'?'自动生成设置已变化。请核对更新后的预算，再确认是否记下。':
            '未收到保存回执，请核对记录和预算后再确认。',null,true);
          loadStatus();
        } else if (entryOnly) {
          inform(messages[code],code==='offline' ? ()=>act(port,arg,done) : null,true);
        } else if (['forbidden','source_invalid','invalid_source','stale_ref','stale','missing'].includes(code)) {
          candidate = null;
          unread = 0;
          muted = null;
          discardDraft(page);
          page.data = page.confirm = null;
          page.failure = code;
          render('back');
        } else {
          const retry = uncertain(code) ? onRetry || (()=>act(port,arg,done)) :
            ['duplicate','conflict','expired','invalid','selection_changed','revoked','declined'].includes(code) ?
              ()=>refresh() : null;
          inform(messages[code],retry,code!=='cancelled');
        }
      } finally {
        if (attempt) delete attempt.pending;
      }
    }
    const send = (action,payload,ref,rev,done) =>
      act('request',writeRequest(action,payload,ref,rev),done);

    function pair() {
      const ids = [...members.keys()];
      if (!members.has(page.from)) page.from = members.has(config.cardOwner) ? config.cardOwner : ids[0];
      if (!members.has(page.to) || page.to === page.from) page.to = ids.find(id=>id!==page.from);
      return {from:page.from,to:page.to};
    }

    async function loadPage(target) {
      const cursor = target.cursors?.at(-1);
      const filters = {};
      if (target.kind) filters.game_type=target.kind;
      if (target.since) filters.since=target.since;
      if (target.tab === 'feed' && target.id) {
        const data = await read('feed.detail',cursor ? {id:target.id,before:cursor}:{id:target.id});
        requireData(data.post?.id === target.id && !data.post.hidden && visiblePost(data.post) &&
          Array.isArray(data.comments),'forbidden');
        return data;
      }
      if (target.tab === 'album' && target.ref) {
        const record = await read('album.detail',null,target.ref);
        return selectedRound(record,target.ref);
      }
      if (target.tab === 'relations') {
        if (members.size < 2) return {items:[]};
        const {from:owner,to:peer} = pair();
        if (target.all) return read('relation.overview',{owner,...filters,...(cursor?{cursor}:{})});
        const direction = {owner,peer,...filters};
        const [overview,timeline] = await Promise.all([
          read('relation.overview',direction), read('relation.timeline',cursor ? {...direction,cursor} : direction)
        ]);
        requireData(Array.isArray(timeline.items) && Array.isArray(overview.items));
        const match = overview.items.find(item=>item?.owner===owner && item.peer===peer);
        return {items:timeline.items,overview:match,next_cursor:timeline.next_cursor};
      }
      const action = target.tab === 'album' ? 'album.list' :
        target.tab === 'invites' ? 'invite.list' : 'feed.list';
      if (action==='album.list' && target.member) filters.member=target.member;
      const params = action==='album.list' ? {...filters,...(cursor?{cursor}:{})} : cursor?{before:cursor}:{};
      const data = await read(action,Object.keys(params).length ? params : null);
      requireData(Array.isArray(data.items));
      return data;
    }

    async function reload(focusKey,success) {
      if (!alive()) return;
      const target = page, ticket = ++generation;
      loading = true;
      busy = false;
      inform();
      // No previous projection or prepared plan survives invalidation.
      parkDraft(target);
      target.failure = target.data = target.confirm = null;
      if (target.editor?.type !== 'compose') target.editor = null;
      render();
      try {
        const data = await loadPage(target);
        if (!alive() || ticket !== generation) return;
        target.data = data;
        restoreDraft(target);
        if (target.tab==='album' && target.ref && target.intent) {
          const invite=target.intent==='invite', chat=target.intent==='chat';
          target.editor = {type:invite?'invite':'interview',trigger:invite?'propose':chat?'chat':'interview',
            selected:new Set(unique(data.witnesses).filter(available)),mode:'handoff',...(chat?{host:null,chat:true}:{})};
          delete target.intent;
        }
        if (target.tab === 'settings' || (target.tab === 'feed' && !target.id)) {
          unread = data.items.filter(p=>visiblePost(p)).reduce((sum,item)=>sum+unreadCount(item),0);
          muted = Array.isArray(data.muted) ? new Set(unique(data.muted)) : null;
        }
        if (target.tab === 'feed' && target.id) {
          unread = Math.max(0,unread-count(target.shownUnread)+unreadCount(data.post));
          target.shownUnread = unreadCount(data.post);
          if (target.replyTo && !commentsFor(data.post).some(c=>c.depth===1 && c.id===target.replyTo)) {
            target.draft = target.replyTo = null;
            receipts.clear();
            inform('原评论不在本页，已取消针对它的回复。');
          }
        }
        const ref = target.ref || data.post?.ref;
        if (target.draft && (ref || target.draft.ref) && !sameRef(ref,target.draft.ref)) {
          target.draft = target.editor = target.replyTo = null;
          receipts.clear();
          inform('关联的共同经历已改变，旧草稿已清除。');
        }
      } catch (err) {
        if (!alive() || ticket !== generation) return;
        target.failure = fault(err?.code).code;
        if (target.ref && target.tab==='album' && target.failure==='conflict') target.failure = 'stale_ref';
        if (['forbidden','source_invalid','invalid_source','stale_ref','stale','missing'].includes(target.failure)) {
          discardDraft(target);
          candidate = null;
          muted = null;
          unread = 0;
        }
      }
      loading = false;
      render(focusKey);
      if (success && !target.failure) inform(success);
    }
    function route(target,focusKey,success) {
      const previous = page;
      page = target;
      if (previous !== target) leavePage(previous);
      return reload(focusKey,success);
    }
    function openDetail(tab,fields,returnTo) {
      const parent = {tab:page.tab,onlyUnread:page.onlyUnread,cursors:page.cursors,all:page.all,
        kind:page.kind,period:page.period,since:page.since,member:page.member};
      if (page.id) Object.assign(parent,{id:page.id,shownUnread:page.shownUnread});
      if (page.ref) Object.assign(parent,{ref:page.ref,topic:page.topic});
      if (page.from) Object.assign(parent,{from:page.from,to:page.to});
      if (page.parent) Object.assign(parent,{parent:page.parent,returnTo:page.returnTo});
      return route({tab,parent,returnTo,...fields},'back');
    }
    function back() {
      if (page.parent) return route(page.parent,page.returnTo);
    }
    const backButton = () => page.parent && button('back','返回'+tabs[page.parent.tab],back,'ap-back','back');

    function chrome() {
      const selected = frame.contains(doc.activeElement) ? doc.activeElement.dataset.apKey : '';
      const state = settings ? settings.paused ? '已暂停' : settings.enabled ? '开' : '关' : '';
      const prefs = pressed(button('settings',state ? '自动生成 · '+state : '设置',()=>{
        if (page.tab === 'settings') back();
        else openDetail('settings',{},'settings');
      },'ap-soft','settings'),page.tab==='settings');
      const tools = row(button('refresh','刷新',()=>refresh(),'ap-quiet','refresh'),
        attr(prefs,{'aria-label':'散场设置，自动生成'+state+'，动态表情与成员静音'}));
      if (settings?.enabled && !settings.paused) {
        tools.append(button('pause','立即暂停',!savingSettings && (()=>setAutomation('pause')),'ap-danger','pause'));
      }
      header.replaceChildren(el('h2','ap-title',icon('sparkle'),'散场之后'),tools);
      navigation.replaceChildren(...Object.entries(tabs).map(([id,label])=>{
        const tab = pressed(button('tab-'+id,label,()=>route({tab:id},'tab-'+id),'ap-tab',id),page.tab===id);
        if (id==='feed' && unread) {
          tab.append(attr(el('span','ap-count',String(unread)),{'aria-label':'当前页 '+unread+' 条未读'}));
        }
        return tab;
      }));
      if (selected && !frame.contains(doc.activeElement)) focus(selected);
    }

    function render(focusKey) {
      if (!alive()) return;
      const focused = doc.activeElement;
      const current = frame.contains(focused) && focused.dataset.apKey;
      const start = focused?.selectionStart, end = focused?.selectionEnd;
      chrome();
      const parts = [];
      if (page.parent) parts.push(backButton());
      if (page.tab==='feed' && !page.id && candidate && !page.failure && !loading) parts.push(ending());
      if (loading) {
        parts.push(page.tab==='relations' && members.size>=2 ? relations() : box('ap-loading'));
      } else if (page.failure) {
        parts.push(box('ap-failure',attr(el('p','',messages[page.failure]),{role:'alert'}),
          button('retry','重新读取',()=>refresh(),'ap-soft','refresh')));
      } else if (page.tab==='feed') {
        parts.push(page.id ? feedDetail() : box('ap-columns',feed(),preferences(false)));
      } else if (page.tab==='settings') parts.push(preferences(true));
      else if (page.tab==='album') parts.push(page.ref ? albumDetail() : album());
      else if (page.tab==='relations') parts.push(relations());
      else parts.push(invites());
      content.replaceChildren(...parts);
      content.setAttribute('aria-busy',String(loading || busy));
      status.textContent = loading ? '正在读取…' : '';
      if (!loading) clearPortraits();
      if (!focusKey && !readingStatus && current==='budget-wait') {
        focus(statusError?'budget-retry':'remember','settings');
      } else if (!focusKey && !readingStatus && current==='status-wait') {
        focus(statusError?'status-retry':page.tab==='settings'?'enabled':'adjust','settings');
      } else if (focusKey || current) {
        focus(focusKey || current,focusKey && (page.failure ? 'retry' : 'tab-'+page.tab));
        if (!focusKey && typeof start === 'number') doc.activeElement?.setSelectionRange?.(start,end);
      }
    }

    // The automation read and emergency stop do not wait for a feed request.
    async function loadStatus(waitKey) {
      if (!alive() || savingSettings) return;
      const ticket = ++statusGeneration;
      const pending = message?.automation && message;
      if (pending) pending.retry.disabled = true;
      readingStatus = true;
      statusError = null;
      if (!busy && !loading && !page.id && ['feed','settings'].includes(page.tab)) render(waitKey);
      try {
        const room = verifiedCandidate(candidate) ? candidate.room : null;
        const data = await read('automation.status',room ? {room} : null);
        if (!alive() || ticket !== statusGeneration) return;
        // S2 returns room statistics, not always an ID. Bind those to the
        // exact request and reject any explicit contradictory locator.
        const receiptRoom = typeof data.room==='object' ? data.room?.id ?? data.room?.room : data.room;
        requireData([data.room_id,data.roomId,receiptRoom].every(id=>id===undefined || id===room));
        requireData(positive(data.rev) && ['enabled','paused','posts','comments','invites'].every(k=>typeof data[k]==='boolean') &&
          ['room','day'].every(k=>positive(data.caps?.[k]) && positive(data[k+'_limit']) && data[k+'_limit']<=data.caps[k]) &&
          Number.isSafeInteger(data.today?.attempts) && data.today.attempts>=0 &&
          (!room || (Number.isSafeInteger(data.remaining_room) && data.remaining_room>=0)));
        if (settings?.rev !== data.rev) page.budget = null;
        settings = {...data,roomId:room,warning:!!data.warning};
        statusError = null;
      } catch (err) {
        if (!alive() || ticket !== statusGeneration) return;
        statusError = fault(err?.code).code;
        if (statusError==='forbidden') settings = page.budget = null;
      }
      readingStatus = false;
      if (pending && message===pending) {
        const {request} = pending.automation;
        if (!request) {
          if (statusError) pending.retry.disabled = false;
          else inform();
        } else if (settings?.rev!==request.expected_rev) {
          received(request);
          inform(settings ? '自动生成设置已更新。请核对最新设置，再决定是否保存。' : '');
        } else pending.retry.disabled = !!statusError;
      }
      if (loading || busy || !['feed','settings'].includes(page.tab) || page.id) chrome();
      else render();
    }
    function setAutomation(operation,payload) {
      if (!settings || savingSettings || (operation!=='pause' && (readingStatus || statusError))) return;
      const request = writeRequest('automation.'+operation,payload,null,settings.rev);
      if (payload) Object.freeze(payload);
      return saveAutomation(Object.freeze(request));
    }
    async function saveAutomation(request) {
      if (!alive() || savingSettings || settings?.rev!==request.expected_rev) return;
      const source = page;
      const ticket = ++statusGeneration;
      readingStatus = false;
      savingSettings = true;
      inform();
      if (!loading && !busy) render();
      else chrome();
      try {
        await invoke('request',request);
        if (!alive() || ticket !== statusGeneration) return;
        received(request);
        if (page === source) page.budget = null;
        savingSettings = false;
        await loadStatus();
      } catch (err) {
        if (!alive() || ticket !== statusGeneration) return;
        savingSettings = false;
        const code = statusError = fault(err?.code).code;
        if (loading || busy) chrome();
        else render();
        if (!uncertain(code)) received(request);
        if (page === source) {
          // An uncertain write can retry only the frozen request. A conflict can only reread.
          const retryWrite = uncertain(code) ? request : null;
          const retry = retryWrite ? ()=>{ if (!readingStatus) saveAutomation(retryWrite); } :
            ()=>loadStatus('status-wait');
          inform(messages[code],retry,true,{request:retryWrite});
        }
      }
    }
    function preferences(full) {
      const panel = box(full ? 'ap-single ap-prefs' : 'ap-side ap-prefs');
      const area = box('ap-budget',title('自动生成'));
      if (statusError) {
        area.append(hint(messages[statusError]),button('status-retry','重新读取设置',()=>loadStatus('status-wait'),'ap-soft'));
      } else if (!settings || readingStatus) {
        area.append(key(attr(hint('正在读取预算…'),{role:'status',tabindex:-1}),'status-wait'));
      } else {
        const {enabled,paused,day_limit:limit,room_limit,caps,today:{attempts:used}} = settings;
        const caption = paused ? '已暂停' : enabled ? '已开启' : '已关闭';
        area.append(row(badge(caption),el('span','ap-number','今日 '+used+' / '+limit+' 次')));
        if (settings.warning) area.append(attr(hint('自动互动未完成，请核对队列和用量。结果未确定的操作不会自动重发。'),{role:'status'}));
        if (limit) {
          const progress = attr(el('progress'),{'aria-label':'今日已用生成次数'});
          progress.max = limit;
          progress.value = Math.min(used,limit);
          area.append(progress);
        }
        if (enabled && used >= limit) area.append(hint(messages.quota));
        if (full) {
          const {known_tokens,unknown_tokens} = settings.today;
          if (Number.isSafeInteger(known_tokens) && known_tokens>=0) area.append(hint('今日已知用量 '+known_tokens+' tokens'));
          if (positive(unknown_tokens)) area.append(hint('另有 '+unknown_tokens+' 次用量未知'));
          if (settings.roomId && Number.isSafeInteger(settings.remaining_room)) {
            area.append(hint('第 '+settings.roomId+' 局还可尝试 '+settings.remaining_room+' 次。'));
          }
          if (positive(settings.uncertain)) area.append(hint(settings.uncertain+' 次结果未确定，不会自动重发。'));
          const budget = page.budget ??= {
            enabled,day_limit:limit,room_limit,posts:settings.posts,comments:settings.comments,invites:settings.invites
          };
          function amount(id,label,unit) {
            const field = unit+'_limit';
            const input = key(el('input'),id);
            Object.assign(input,{type:'number',min:'1',max:String(caps[unit]),step:'1',value:String(budget[field]),required:true});
            input.oninput = ()=>{ budget[field] = Number(input.value); dismissRetry(); };
            return el('label','ap-field',label,input);
          }
          const toggle = (id,label) => check(id,label,budget[id],value=>{ budget[id] = value; dismissRetry(); });
          const fields = [
            toggle('enabled','允许自动生成'),
            row(toggle('posts','动态'),toggle('comments','评论'),toggle('invites','主动邀约')),
            hint('主动邀约随发帖或评论在同一次模型请求中提出，不单独计费。关闭动态和评论后，单开邀约不会触发请求。'),
            box('ap-limits',amount('limit','每日最多生成次数','day'),amount('room-limit','每局最多生成次数','room')),
            hint('默认关闭。失败和沉默也计次。暂停会保留排队任务，关闭并保存会取消它们。离开页面不会停止任务。')
          ];
          const editor = form(fields,savingSettings ? '正在保存…' : '保存设置',()=>{
            for (const unit of ['day','room']) if (!positive(budget[unit+'_limit']) || budget[unit+'_limit']>caps[unit]) {
              inform((unit==='day'?'每日':'每局')+'次数应在 1 至 '+caps[unit]+' 之间。',null,true);
              focus(unit==='day'?'limit':'room-limit');
              return;
            }
            setAutomation('configure',{...budget});
          });
          if (savingSettings) for (const n of editor.querySelectorAll('input,button')) n.disabled = true;
          area.append(editor);
          if (enabled && paused) {
            area.append(button('resume','继续自动生成',!savingSettings && (()=>setAutomation('resume')),'ap-soft'));
          }
        } else {
          area.append(hint('每局最多 '+room_limit+' 次，失败也计入预算。'),
            button('adjust','调整预算',()=>openDetail('settings',{},'adjust'),'ap-soft','settings'));
        }
      }
      panel.append(area);
      if (window.AgentBoardReactions) {
        panel.append(box('ap-switch',check('expressions','显示动态表情',expressions,value=>{
          expressions = value;
          ports.setExpressions?.(value);
          render('expressions');
        }),hint('只显示已公开的表情，几秒后恢复平静。')));
        if (full && window.AgentBoardReactions.settings) {
          artwork ??= window.AgentBoardReactions.settings({document:doc,members:[...members.values()]});
          panel.append(artwork);
        }
      }
      if (!muted) return panel;
      const people = box('ap-mutes',row(title('全局静音'),badge(String(muted.size))),
        hint('全局静音会屏蔽该成员的动态，取消相关自动任务，并阻止双方互相约局。'));
      for (const id of new Set([...members.keys(),...muted])) {
        const on = muted.has(id), label = on ? '取消静音' : '静音';
        const mute = pressed(button('mute-'+id,label,()=>send('feed.mute',{member:id,muted:!on},
          null,null,()=>reload('mute-'+id)),on?'ap-soft':''),on);
        people.append(box('ap-person',el('span','',name(id)+(members.has(id)?'':' · 缺卡')),
          attr(mute,{'aria-label':label+' '+name(id)})));
      }
      if (!members.size && !muted.size) people.append(hint('暂无可用成员。'));
      panel.append(people);
      return panel;
    }
    function dismissRetry() {
      if (message?.retry) inform();
    }
    function editDraft(draft) {
      // A late receipt belongs to the previous text and recipients only.
      delete draft.attempt;
      dismissRetry();
    }

    function memberLink(id,slot) {
      const label = name(id);
      return members.has(id) && ports.openCard ?
        button('card-'+slot,label,()=>act('openCard',{member:id,section:'bonds'}),'ap-name') :
        el('strong','ap-name',label || '成员不可用');
    }
    function sourceLink(record,slot,label='公开回放') {
      const ref = refOf(record.ref);
      const target = {channel:'public',god:false,roster:false};
      if (ref) target.ref = ref;
      if (origin(record)) Object.assign(target,{room:record.room,round:record.round});
      else if (positive(record.room)) target.room = record.room;
      else if (positive(record.topic) && positive(record.line)) {
        Object.assign(target,{topic:record.topic,line:record.line});
        label = '定位原发言';
      }
      return button('source-'+slot,label,ports.openSource && (()=>act('openSource',target)),'ap-link','link');
    }
    function visiblePost(post,rootId) {
      if (!positive(post?.id) || !positive(post.rev) || typeof post.generated!=='boolean' ||
          !text(post.author).trim() || post.authorized===false || post.committed===false ||
          (post.visibility!==undefined && !['public','shared','local'].includes(post.visibility)) ||
          (post.kind!==undefined && !['reflection','suggestion'].includes(post.kind)) ||
          (post.ref && !refOf(post.ref))) return false;
      const scoped = rootId ? post.root_id===rootId && positive(post.parent_id) &&
        ((post.depth===1 && post.parent_id===rootId) || (post.depth===2 && post.parent_id!==rootId)) :
        post.depth===0 && post.parent_id===null && post.root_id===null;
      return scoped && !!text(post.body).trim();
    }
    function mine(post) { return !post.generated && post.author===ports.actor; }
    function commentsFor(post,comments=page.data.comments) {
      return comments.filter(c=>!c?.hidden && ((!c?.ref && !post.ref) || sameRef(c?.ref,post.ref)) &&
        visiblePost(c,post.id));
    }
    function closeEditor() {
      const backTo = page.editor?.trigger;
      if (page.editor?.type==='compose') {
        page.draft = null;
        receipts.clear();
      }
      page.editor = null;
      inform();
      render(backTo);
    }
    function startEditor(type,trigger,fields={}) {
      page.editor = {type,trigger,...fields};
      if (type==='compose' || type==='interview') restoreDraft(page);
      inform();
      render(type === 'compose' ? 'text' : 'editor');
    }
    function compose(reply=false,ref) {
      const draft = page.draft ??= {text:'',ref:refOf(ref)};
      const textarea = key(el('textarea'),'text');
      textarea.rows = 3;
      textarea.value = draft.text;
      textarea.required = true;
      textarea.oninput = ()=>{
        if (draft.text!==textarea.value) editDraft(draft);
        draft.text = textarea.value;
      };
      const fields = [el('label','ap-field',reply?'写评论':'写动态',textarea)];
      const parent = page.replyTo ? commentsFor(page.data.post).find(c=>c.id===page.replyTo) : null;
      if (parent) fields.unshift(row(badge('回复 '+(mine(parent)?'我':name(parent.author))),
        button('cancel-reply','改为评论动态',()=>{ editDraft(draft); page.replyTo = null; render('text'); },'ap-quiet')));
      fields.push(hint((ref ? '关联共同经历，只向获准范围分享。请勿写入私聊、个人看法或秘密行动。' :
        reply ? '评论沿用原动态的可见范围。' : '不关联来源，默认仅本机可见。')+'最多 1000 字。'));
      return form(fields,reply ? '发送评论' : '发布动态',()=>{
        const body = draft.text.trim();
        if (!body || [...body].length > 1000 || body.includes('\0')) {
          inform(!body?'请先填写内容。':'请填写 1 至 1000 个有效字符。',null,true);
          focus('text');
          return;
        }
        const post = reply ? parent || page.data.post : null;
        const payload = reply ? {parent_id:post.id,body} : {body};
        send(reply?'feed.reply':'feed.post',payload,post?.ref || ref,post?.rev,()=>{
          page.draft = page.replyTo = page.cursors = null;
          if (reply) reload('text','评论已发送。');
          else route({tab:'feed'},'compose','动态已发布。');
        });
      },!reply && button('cancel-compose','取消',closeEditor,'ap-quiet'));
    }
    function cancelConfirm() {
      const key = page.confirm?.key;
      page.confirm = null;
      render(key);
    }
    function moderate(action,post) {
      const {id,rev,depth} = post;
      const hidden = action==='hide';
      send('feed.'+action,hidden ? {id,hidden:true} : {id},null,rev,async()=>{
        if (!depth) {
          draftsByPage.delete('feed:'+id);
          if (page.id===id) page.draft = page.replyTo = null;
        }
        const target = depth ? page : page.parent || {tab:'feed'};
        const request = depth ? reload('text') : route(target,'tab-feed');
        const ticket = generation;
        await request;
        if (!alive() || ticket!==generation || page.failure || !hidden) return;
        inform('已隐藏。');
        notice.append(button('undo-hide','撤销隐藏',()=>send('feed.hide',{id,hidden:false},null,rev,
          ()=>reload(depth?'text':'tab-feed')),'ap-soft'));
      });
    }
    function moderation(post,isComment) {
      const content = row();
      for (const [action,label] of [['hide','隐藏'],['delete','删除']]) {
        if (post['can_'+action] === false || (action==='delete' && !post.generated && !mine(post))) continue;
        const key = action+'-'+(isComment?'comment-':'')+post.id;
        if (page.confirm?.key === key) {
          content.append(el('strong','',label+'这条'+(isComment?'评论':'动态')+'和下属回复？'),
            button('cancel-confirm','取消',cancelConfirm),
            button('confirm','确认'+label,()=>moderate(action,post),'ap-danger'));
        } else if (!page.confirm) {
          content.append(button(key,label,()=>{
            page.confirm = {key};
            render('cancel-confirm');
          },action==='delete'?'ap-danger':'ap-quiet'));
        }
      }
      return content;
    }
    function postRow(post,detail=false,comments=[]) {
      const comment = post.depth>0;
      const slot = (comment?'comment-':'post-')+post.id;
      const author = mine(post) ? el('strong','ap-name','我') : memberLink(post.author,slot);
      const pending = unreadCount(post);
      const heading = row(author,badge(post.kind==='suggestion'?'建议':'感想',post.kind==='suggestion'?'ap-advice':''),
        pending && badge(pending>1 ? pending+' 条未读' : '未读','ap-unread'),el('time','',timeLabel(post.created)));
      const body = box('ap-copy',heading);
      if (post.depth===2) {
        const parent = comments.find(c=>c.id===post.parent_id);
        body.append(hint('回复 '+(parent ? mine(parent)?'我':name(parent.author) : '评论 #'+post.parent_id)));
      }
      body.append(paragraph(post.body));
      const tools = row(pressed(button('like-'+post.id,(post.liked?'已赞':'赞')+' '+count(post.likes),
        ()=>send('feed.like',{id:post.id,liked:!post.liked},null,post.rev,
          ()=>reload('like-'+post.id)),'ap-like','like'),post.liked));
      if (!detail) tools.append(button('detail-'+post.id,'评论 '+count(post.comments),
        ()=>openDetail('feed',{id:post.id,shownUnread:pending},'detail-'+post.id),'ap-link','feed'));
      if (post.depth===1) tools.append(button('reply-'+post.id,'回复',()=>{
        if (page.replyTo!==post.id) editDraft(page.draft);
        page.replyTo = post.id;
        render('text');
      },'ap-link','feed'));
      // A root count includes *all* visible replies, including earlier pages.
      // Do not claim that reading the root clears unread replies.
      if (post.generated && pending && (comment || !post.comments ||
          (detail && pending>comments.reduce((sum,c)=>sum+unreadCount(c),0)))) {
        tools.append(button('read-'+post.id,comment?'标记评论已读':'标记正文已读',
          ()=>send('feed.read',{id:post.id},null,post.rev,()=>reload(page.id?'back':'unread')),'ap-quiet','check'));
      }
      if (!comment && post.ref) tools.append(button('memory-'+post.id,'查看共同经历',
        ()=>openDetail('album',{ref:refOf(post.ref)},'memory-'+post.id),'ap-link','album'));
      body.append(tools);
      if (detail) body.append(moderation(post,comment));
      const avatar = !mine(post) && members.has(post.author) ? portrait(slot,post.author,post) : null;
      const who = mine(post) ? '我' : name(post.author) || '成员';
      return attr(el('article',post.depth===2?'ap-post ap-nested':'ap-post',avatar,body),
        {'aria-label':who+'的'+(comment?'评论':'动态')});
    }
    function pager() {
      const {more} = page.data;
      const invites = page.tab==='invites';
      const s1 = page.tab==='album' || page.tab==='relations';
      const before = s1 ? text(page.data.next_cursor) : invites ? page.data.items.at(-1)?.id : page.data.before;
      const cursors = page.cursors || [];
      const next = s1 ? before && !cursors.includes(before) :
        more===true && positive(before) && (!cursors.length || before<cursors.at(-1));
      const move = to=>{
        page.cursors = to;
        reload(s1 || invites?'tab-'+page.tab:page.id?'back':'unread');
      };
      return row(cursors.length && button('newer','上一页',()=>move(cursors.slice(0,-1)),'ap-soft','back'),
        next && button('older',s1?'更早的记录':invites?'更早的邀约':page.id?'更早的评论':'更早的动态',
          ()=>move([...cursors,before]),'ap-soft'));
    }
    function feed() {
      const items = page.data.items.filter(p=>visiblePost(p));
      const posts = page.onlyUnread ? items.filter(p=>unreadCount(p)) : items;
      const tools = row(pressed(button('unread','仅未读',()=>{
        page.onlyUnread = !page.onlyUnread;
        render('unread');
      },'ap-filter'),page.onlyUnread));
      if (!page.editor) tools.append(primary('compose','写动态',()=>startEditor('compose','compose'),'add'));
      const stream = box('ap-stream',tools);
      if (page.editor) stream.append(compose());
      if (!posts.length) stream.append(empty('feed',page.onlyUnread?'本页没有未读动态':'还没有动态',
        page.onlyUnread?'取消「仅未读」可以查看本页全部动态。':'写下第一条感想，或从共同回忆里选一局聊聊。'));
      for (const post of posts) stream.append(postRow(post));
      stream.append(pager());
      return stream;
    }
    function feedDetail() {
      const {post} = page.data;
      const replies = commentsFor(post);
      const body = box('ap-single',title('动态详情'),postRow(post,true,replies),
        title('评论 · '+Math.max(count(post.comments),replies.length)),compose(true,post.ref));
      if (refOf(post.ref)) {
        const go = intent=>openDetail('album',{ref:refOf(post.ref),intent},'memory-'+post.id);
        body.append(row(button('chat-post','聊聊这一局',()=>go('chat'),'ap-soft','feed'),
          button('interview-post','赛后采访',()=>go('interview'),'ap-soft','mic'),
          button('invite-post','再来一局',()=>go('invite'),'ap-soft','invites'),
          button('leave-post','稍后再说',back,'ap-quiet')));
      }
      if (!replies.length) body.append(hint('还没有评论。'));
      for (const comment of replies) body.append(postRow(comment,true,replies));
      body.append(pager());
      return body;
    }

    // Only the host can verify a finished table and open the original save dialog.
    // An ended candidate by itself never authorizes a post, interview or rematch.
    function verifiedCandidate(value) {
      if (value?.verified !== true || value.status !== 'ended' || !origin(value)) return false;
      const ids = unique(value.witnesses);
      return value.authorized !== false && ids.length >= 2 && ids.length===value.witnesses.length &&
        ids.every(id=>members.has(id)) && !!text(value.body).trim();
    }
    function publicRoom(record) {
      if (record?.authorized===false || (record?.kind && record.kind!=='event') ||
          !games.has(record?.game_type) || !positive(record.room)) return false;
      const witnesses = unique(record.witnesses);
      return witnesses.length>=2 && witnesses.length===record.witnesses.length;
    }
    function selectedRound(record,ref) {
      requireData(publicRoom(record),'source_invalid');
      const {room,game_type,at,witnesses} = record;
      const choices = [], seen = new Set();
      let selected;
      for (const item of list(record.rounds)) {
        const locator = {room,game_type,round:item?.round,ref:refOf(item?.ref)};
        requireData(origin(locator) && locator.ref && !seen.has(item.round),'source_invalid');
        seen.add(item.round);
        choices.push(locator);
        if (sameRef(item.ref,ref)) {
          requireData(!selected && item.authorized!==false && !!text(item.body).trim(),'source_invalid');
          selected = {...locator,at,witnesses,body:item.body,choices};
        }
      }
      requireData(selected,'stale_ref');
      return selected;
    }
    function dusk(lighthouse) {
      const paths = [
        ['M172 11a22 22 0 1 0 21 30 20 20 0 0 1-21-30M80 24l2 6 6 2-6 2-2 6-2-6-6-2 6-2Zm193 33 2 4 5 2-5 2-2 4-2-4-5-2 5-2Z','#fff4c6'],
        ['M120 19h2v2h-2zm81 12h2v2h-2zm54-14h2v2h-2zm46 29h3v3h-3zm-41 32h2v2h-2zm-39-61h2v2h-2z','#f5f2ff'],
        ['M0 123q45-37 84-18t90 2q13 13 41 7l61-20 44 4v57H0Z','#958ce5'],
        ['M0 126h320v34H0Z','#8075d8'],
        ['M41 135h43v2H41zm16 7h71v2H57zm70-10h47v2h-47zm-11 19h90v2h-90z','#c2bcff'],
        ['M130 160q29-26 53-23l58-25 27 4 52-16v60Z','#534b9e']
      ];
      if (lighthouse) paths.push(
        ['M224 76 32 98V47l192 21Z','#fff3bc83'],
        ['M213 120l6-40h14l7 35-13 6Z','#fbf4df'],
        ['M217 96l1-10 17 6 2 11zm-2-33 11-10 11 10Z','#ed9279'],
        ['M216 63h20v18h-20ZM211 78h30v5h-30Z','#413c86'],
        ['M208 73h36v1h-36zm1 1h1v6h-1zm33 0h1v6h-1zm-28 1h1v5h-1zm23 0h1v5h-1zm-12-26h2v7h-2zm0 56h3v6h-3z','#413c86'],
        ['M219 66h5v10h-5zm9 0h5v10h-5z','#fff2ae']
      );
      return box('ap-dusk',attr(vector('0 0 320 160',paths),{preserveAspectRatio:'xMaxYMax meet'}));
    }
    const budgetReady = room => !readingStatus && !savingSettings && !statusError && settings?.roomId===room;
    function estimate(room) {
      const note = attr(box('ap-estimate'),{role:'status'});
      if (savingSettings) note.append('正在保存自动生成设置，请稍候。');
      else if (readingStatus) {
        key(attr(note,{tabindex:-1}),'budget-wait');
        note.append('正在核对本局自动互动预算…');
      } else if (!budgetReady(room)) {
        note.append('未能核实本局预算，请重新读取后再确认。',
          button('budget-retry','重新读取预算',()=>loadStatus('budget-wait'),'ap-soft','refresh'));
      } else {
        const {enabled,paused,posts,room_limit,day_limit,today,remaining_room} = settings;
        const left = Math.max(0,day_limit-today.attempts);
        const reason = ports.automatic===false ? '此局仅可手动记录' : !enabled ? '自动生成已关闭' :
          paused ? '自动生成已暂停' : !posts ? '自动发帖已关闭' : '';
        // The daily cap delays unissued tasks without cancelling them.
        const cost = reason ? 0 : Math.min(room_limit,remaining_room);
        note.append(el('strong','',reason ? reason+'，本次自动互动 0 次。' : '记下后自动互动预计最多尝试 '+cost+' 次。'),
          hint('每局上限 '+room_limit+' 次，今日剩余 '+left+' 次。'+
            (cost>left?'超出今日额度的任务可能改日执行。':'')+(cost?'会使用模型额度，失败也计次。':'')));
      }
      return note;
    }
    function ending() {
      if (!verifiedCandidate(candidate)) {
        return box('ap-strip',title('暂不能记下共同经历'),
          hint('需要已核实的终局公开结算和至少两位不同的 AI 成员。'));
      }
      const {room,round} = candidate;
      const confirmed = refOf(candidate.ref);
      const choices = candidates.filter(o=>verifiedCandidate(o)&&o.room===room&&o.game_type===candidate.game_type);
      const picker = choices.length>1 && select('candidate-round','选择结算轮次',
        choices.map(o=>[String(o.round),'第 '+o.round+' 轮'+(refOf(o.ref)?' · 已记下':'')]),String(round),value=>{
          const choice=choices.find(o=>o.round===Number(value));
          if (choice) { candidate=choice; inform(); render('candidate-round'); }
        });
      const revision = settings?.rev;
      const action = confirmed ?
        ()=>openDetail('album',{ref:confirmed,intent:pendingIntent},'remember') :
        ports.confirmMemory && budgetReady(room) && (()=>{
          if (!budgetReady(room) || settings.rev!==revision || candidate?.room!==room || candidate.round!==round) return;
          act('confirmMemory',{room,round,automation_rev:revision},data=>{
            const ref = refOf(data?.ref);
            requireData(ref);
            const intent=pendingIntent;
            candidate = pendingIntent = null;
            candidates = [];
            openDetail('album',{ref,intent},'tab-album');
          });
        });
      return box('ap-ending',dusk(candidate.game_type==='beacon'),
        box('ap-ending-copy',row(badge(candidate.early?'提前结束 · 公开事实':'终局 · 公开事实'),el('strong','',gameLabel(candidate))),picker,
          el('p','ap-result',candidate.body),hint('同桌　'+names(candidate.witnesses)),
          !confirmed && estimate(room),
          row(primary('remember',confirmed?'查看共同回忆':'记下共同经历',action,confirmed?'album':'add'),
            sourceLink(candidate,'ending'))));
    }
    function memoryActions(item,key,member) {
      const personal = item.kind==='impression';
      const ref = refOf(personal?item.memory_ref:item.ref);
      const tools = row();
      if (origin(item) || refOf(item.ref)) tools.append(sourceLink(item,key));
      if (personal && ports.openCard) {
        tools.append(button('locate-'+key,'定位原记录',()=>act('openCard',{member,section:'bonds',ref}),'ap-link','link'));
      }
      if (ports.manageMemory && ref && members.has(member)) {
        const operations = personal ? [['revise','修订']] : [['opine','写看法']];
        for (const [operation,label] of [...operations,['forget','遗忘']]) {
          // The native memory editor owns confirmation and version checks.
          tools.append(button(operation+'-'+key,label,()=>act('manageMemory',{operation,ref,member},data=>{
            if (data?.cancelled || operation==='opine') return;
            candidate = null;
            if (page.tab==='album') route({tab:'album'},'tab-album');
            else reload('swap');
          }),operation==='forget'?'ap-danger':'ap-quiet'));
        }
      }
      return tools;
    }
    function filters(includeMember=false) {
      const apply=(change,key)=>{
        Object.assign(page,change,{cursors:[]});
        reload(key);
      };
      return box('ap-filters',
        includeMember && select('member-filter','同桌成员',[['','全部成员'],...[...members.keys()].map(id=>[id,name(id)])],
          page.member||'',member=>apply({member},'member-filter')),
        select('game-filter','游戏',[['','所有游戏'],...games],page.kind||'',kind=>apply({kind},'game-filter')),
        select('period-filter','时间',[['','全部时间'],['7','最近 7 天'],['30','最近 30 天'],['90','最近 90 天']],
          page.period||'',period=>apply({period,since:period?Math.floor(Date.now()/1000)-Number(period)*86400:null},'period-filter')));
    }
    function album() {
      const records = page.data.items.filter(r=>publicRoom(r) && refOf(r.ref) && positive(r.round_count));
      const body = box('ap-collection',filters(true));
      if (!records.length) body.append(empty('album','还没有共同回忆','结束对局和复盘后，可以在终局公开结算里记下共同经历。'));
      const grid = box('ap-album');
      for (const item of records) {
        const slot = 'album-'+item.ref.memory_id;
        grid.append(el('article','ap-print',
          row(badge('共同事实','ap-fact'),el('time','',timeLabel(item.at))),
          title(roomLabel(item)),hint(item.game_type==='wolf'?'已确认终局':'已确认 '+item.round_count+' 轮'),
          paragraph('同桌　'+names(item.witnesses)),
          row(button(slot,'查看详情',()=>openDetail('album',{ref:refOf(item.ref)},slot),'ap-soft','album'),
            sourceLink(item,slot))));
      }
      body.append(grid,pager());
      return body;
    }
    function albumDetail() {
      const item = page.data;
      const holders = item.witnesses.filter(id=>members.has(id));
      if (!holders.includes(page.holder)) page.holder = holders.includes(config.cardOwner) ? config.cardOwner : holders[0];
      const choices = item.choices.length>1 && row(...item.choices.map(choice=>
        pressed(button('round-'+choice.round,'第 '+choice.round+' 轮',()=>{
          if (sameRef(choice.ref,page.ref)) return;
          route({tab:'album',ref:refOf(choice.ref),parent:page.parent,returnTo:page.returnTo},'round-'+choice.round);
        },sameRef(choice.ref,page.ref)?'ap-soft':'ap-quiet'),sameRef(choice.ref,page.ref))));
      const detail = box('ap-single',
        box('ap-record',row(badge('共同事实','ap-fact'),el('time','',timeLabel(item.at))),choices,
          title(gameLabel(item)),paragraph(item.body),hint('同桌　'+names(item.witnesses)),
          ports.manageMemory && holders.length>1 && select('memory-holder','在谁的角色卡中管理',holders.map(id=>[id,name(id)]),
            page.holder,id=>{
              if (holders.includes(id)) page.holder=id;
              render('memory-holder');
            }),
          memoryActions(item,'record',page.holder)));
      if (page.editor?.type === 'compose') detail.append(compose(false,item.ref));
      else if (page.editor?.type === 'plan') detail.append(interviewPlan(item,page.editor.plan));
      else if (page.editor?.type === 'drafts') detail.append(draftList(item,page.editor));
      else if (page.editor) detail.append(rosterEditor(item,page.editor));
      else detail.append(row(
        primary('interview','赛后采访',()=>startEditor('interview','interview',
          {selected:new Set(unique(item.witnesses).filter(available)),mode:'handoff'}),'mic'),
        button('chat','聊聊这一局',()=>startEditor('interview','chat',
          {selected:new Set(unique(item.witnesses).filter(available)),mode:'handoff',host:null,chat:true}),'ap-soft','feed'),
        button('drafts','采访草稿',()=>drafts(item),'ap-quiet'),
        button('propose','邀请再战',()=>startEditor('invite','propose',{selected:new Set(unique(item.witnesses))}),
          'ap-soft','invites'),
        button('compose','写感想',()=>startEditor('compose','compose'),'ap-quiet','add'),
        button('later','稍后再说',back,'ap-quiet')));
      if (page.topic) detail.append(button('room','回到采访群聊',()=>act('openRoom',{topic:page.topic}),'ap-link','feed'));
      return detail;
    }

    // Opinions have exactly one authorized direction. No synthetic reciprocity
    // or scoring, and no reuse of this management projection in feed/album.
    const signed = value => value===1 || value===-1;
    const tendency = value => value===1 ? '正向' : value===-1 ? '负向' : '尚不了解';
    function personalTags(item) {
      if (!refOf(item.memory_ref) || (item.ref && !refOf(item.ref)) || !item.tags) return [];
      const entries = Object.entries(item.tags);
      if (entries.some(([key,value])=>!Object.hasOwn(axes,key) || !signed(value))) return [];
      return entries.map(([key,value])=>axes[key]+' · '+tendency(value));
    }
    function ratings(data) {
      const summary = box('ap-ratings');
      for (const [axis,label] of Object.entries(axes)) {
        const current = data?.[axis];
        const valid = signed(current?.value) && refOf(current.memory_ref);
        const prev = valid && current.previous;
        const changed = signed(prev?.value) && refOf(prev.memory_ref) && prev.value!==current.value;
        summary.append(box('ap-rating',el('strong','',label),el('span','',valid?tendency(current.value):'尚不了解'),
          valid && hint(timeLabel(current.at)),changed && hint('此前'+tendency(prev.value)+' · '+timeLabel(prev.at))));
      }
      return summary;
    }
    function relations() {
      if (members.size<2) return empty('relations','尚不了解','至少需要两位已接入的成员。');
      const {from,to} = pair();
      const choices = [...members.keys()].map(id=>[id,name(id)]);
      const privateView = config.cardOwner===from;
      function changeDirection(owner,peer,focusKey) {
        Object.assign(page,{from:owner,to:peer,cursors:[],all:false});
        reload(focusKey);
      }
      const body = box('ap-single',row(title(page.all?'关系总览':'关系时间线'),
          button('overview',page.all?'返回时间线':'全部同伴',()=>{
            page.all=!page.all; page.cursors=[]; reload('overview');
          },'ap-soft','relations')),filters(),
        box('ap-direction',
          select('from','从谁看',choices,from,id=>changeDirection(id,id===to?from:to,'from')),
          button('swap','交换方向',()=>changeDirection(to,from,'swap'),'ap-soft','swap'),
          select('to','看向谁',choices.filter(([id])=>id!==from),to,id=>changeDirection(from,id,'to'))),
        row(memberLink(from,'from'),'→',memberLink(to,'to')),
        hint(privateView?'个人看法只供持有者使用。这里仅显示当前方向获准管理的记录。':
          '这里只显示共同事实。要管理个人看法，请打开持有者的角色卡。'));
      if (loading) return body;
      const {overview,items} = page.data;
      if (page.all) {
        const records=list(items).filter(item=>item?.owner===from&&members.has(item.peer)&&item.peer!==from);
        if (!records.length) body.append(hint('尚不了解。当前筛选下没有记录。'));
        for (const entry of records) body.append(box('ap-record',
          row(title(name(entry.peer)),hint('共同参与 '+count(entry.shared_games)+' 局'),
            button('pair-'+entry.peer,'查看时间线',()=>changeDirection(from,entry.peer,'to'),'ap-link')),
          privateView && ratings(entry.ratings)));
        body.append(pager());
        return body;
      }
      const shared = count(overview?.shared_games);
      const timeline = el('ol','ap-timeline');
      if (overview) for (const item of items) {
        if (!item || item.authorized===false || (item.owner && item.owner!==from) ||
            (item.peer && item.peer!==to)) continue;
        const personal = item.kind==='impression';
        let content,ref;
        if (personal) {
          if (!privateView) continue;
          const tags = personalTags(item);
          if (!tags.length) continue;
          content = paragraph(tags.join('　'));
          ref = item.memory_ref;
        } else {
          if (!shared || item.kind!=='event' || !origin(item) || !refOf(item.ref) || !text(item.body).trim()) continue;
          content = box('',hint(gameLabel(item)),paragraph(item.body));
          ref = item.ref;
        }
        const entry = el('li','ap-entry',
          row(badge(personal?'个人看法 · 仅持有者':'共同事实',personal?'ap-private':'ap-fact'),
            el('time','',timeLabel(item.at))),content,memoryActions(item,'entry-'+ref.memory_id,from));
        timeline.append(entry);
      }
      if (!timeline.children.length && !shared) {
        body.append(empty('relations','尚不了解','这个方向还没有可核实的记录。'));
      } else {
        body.append(hint('熟悉度 · 已确认共同参与 '+shared+' 局。'));
        if (privateView) body.append(ratings(overview.ratings));
        body.append(timeline);
      }
      body.append(pager());
      return body;
    }

    function planFor(item,plan) {
      if (!sameRef(item.ref,plan?.ref) || !positive(plan.id) || !positive(plan.rev) ||
          !['draft','deferred'].includes(plan.status) || !Array.isArray(plan.actions)) return false;
      const ids = unique(plan.members);
      return ids.length>=2 && ids.length<=6 && ids.length===plan.members.length &&
        ids.every(id=>item.witnesses.includes(id)) && (plan.host===null || plan.host===ids[0]) &&
        (plan.guest==null || (ids.includes(plan.guest) && plan.guest!==plan.host)) &&
        typeof plan.question==='string' && [...plan.question].length<=240;
    }
    // Validate before settling either a foreground or a late preparation.
    function verifyPreparation(item,payload,plan) {
      const {members,host=members[0],guest,mode,question} = payload;
      if (refOf(plan.ref)) requireData(sameRef(item.ref,plan.ref),'stale_ref');
      requireData(list(plan.members).every(id=>item.witnesses.includes(id)),'forbidden');
      requireData(planFor(item,plan) && plan.host===host && (plan.guest??'')===(guest||'') &&
        members.length===plan.members.length && members.every((id,i)=>id===plan.members[i]) &&
        mode===plan.mode && (!question || question===plan.question),'unverified');
    }
    function prepare(item,ids,editor) {
      const members = editor.host===null ? ids : [editor.host,...ids.filter(id=>id!==editor.host)];
      const payload = {members,mode:editor.mode};
      if (editor.host===null) payload.host=null;
      if (editor.guest) payload.guest=editor.guest;
      const question = text(editor.question).trim();
      if ([...question].length>240) return inform('开场问题最多 240 字。',null,true);
      if (question) payload.question = question;
      send('interview.prepare',payload,item.ref,null,plan=>startEditor('plan','interview',{plan}));
    }

    function drafts(item,before) {
      act('request',requestFor('interview.list',before?{before}:{}),data=>{
        requireData(Array.isArray(data.items));
        const last = data.items.at(-1)?.id;
        const next = data.more===true && positive(last) && (!before || last<before) ? last : null;
        startEditor('drafts','drafts',{items:data.items.filter(p=>planFor(item,p)),next});
      });
    }
    function draftList(item,editor) {
      const panel = box('ap-editor',attr(key(title('本轮采访草稿'),'editor'),{tabindex:-1}));
      if (!editor.items.length) panel.append(hint('本页没有这条共同经历的采访草稿。'));
      for (const plan of editor.items) {
        panel.append(row(badge(plan.status==='deferred'?'稍后采访':'待开始'),paragraph(plan.question),
          button('plan-'+plan.id,'核对名单',()=>startEditor('plan','drafts',{plan}),'ap-soft')));
      }
      panel.append(row(button('cancel-editor','返回',closeEditor,'ap-quiet'),
        editor.next && button('older-drafts','更早的草稿',()=>drafts(item,editor.next),'ap-soft')));
      return panel;
    }
    function interviewPlan(item,plan) {
      const chat = !plan.host && !plan.guest && !plan.question;
      const panel = box('ap-editor',attr(key(title(chat?'确认赛后群聊':'确认采访'),'editor'),{tabindex:-1}),
        hint((chat?'共同回顾':plan.host?'主持人　'+name(plan.host):'我来主持')+
          ' · '+(plan.mode==='free'?'自由聊天':'邀请接话')),
        paragraph('参与者　'+names(plan.members)),plan.guest && hint('先问　'+name(plan.guest)),
        plan.question && paragraph(plan.question),
        hint('开始后沿用群聊额度，默认最多 6 次发言。自由聊天还会使用模型判断是否接话。'));
      const reason = plan.members.some(id=>!interviewable(id)) ? 'member_disabled' : blocker(plan);
      if (reason) panel.append(attr(hint(messages[reason]),{role:'status'}));
      const tools = row(button('cancel-editor','关闭',closeEditor,'ap-quiet'));
      if (plan.actions.includes('interview.defer')) {
        tools.append(button('defer-interview','稍后采访',()=>send('interview.defer',{id:plan.id},item.ref,plan.rev,
          result=>{
            requireData(result.id===plan.id && result.rev===plan.rev+1 && result.status==='deferred');
            closeEditor();
            inform('采访已暂缓，可在本轮的采访草稿里继续。');
          }),'ap-soft'));
      }
      if (plan.actions.includes('interview.start')) {
        tools.append(primary('start',chat?'开始群聊':'开始采访',!reason && ports.openRoom && (()=>
          send('interview.start',{id:plan.id},item.ref,plan.rev,result=>{
            requireData(result.id===plan.id && result.rev===plan.rev+1 && result.status==='started' &&
              positive(result.topic_id));
            page.topic = result.topic_id;
            closeEditor();
            act('openRoom',{topic:result.topic_id});
          })),'mic'));
      }
      panel.append(tools);
      return panel;
    }

    const available = id => members.has(id) && members.get(id).enabled !== false;
    const playable = id => available(id) && members.get(id).tableEligible!==false;
    const interviewable = id => available(id) && members.get(id).available!==false;
    function rosterEditor(item,editor) {
      const {selected} = editor;
      const interview = editor.type==='interview';
      const permitted = interview ? interviewable : playable;
      const witnesses = unique(item.witnesses);
      const pool = interview ? witnesses : [...new Set([...witnesses,...members.keys()])];
      const panel = box('ap-editor',attr(key(title(interview?editor.chat?'聊聊这一局':'准备采访':'邀请再战'),'editor'),{tabindex:-1}),
        hint(interview?'选择当时在场的 2 至 6 位成员。核对草稿后再开始群聊。':
          '每张角色卡只占一席。沿用原名单时保留原桌公开设置，改名单时只邀请所选成员。'));
      const selection = attr(box('ap-people'),{role:'group','aria-label':interview?'采访成员':'新局成员'});
      for (const id of pool) {
        selection.append(check('choose-'+id,name(id)+(permitted(id)?'':!available(id)?' · 缺卡':interview?' · 暂时不可用':' · 暂不能入桌'),selected.has(id),yes=>{
          editDraft(editor);
          if (yes) selected.add(id);
          else selected.delete(id);
          inform();
          render('choose-'+id);
        }));
      }
      const ids = [...selected];
      const changed = ids.length!==witnesses.length || ids.some((id,i)=>witnesses[i]!==id) ||
        editor.game && editor.game!==item.game_type || editor.hostSeat!==undefined || editor.guests!==undefined;
      const game = editor.game || item.game_type;
      const sizes = list(ports.tableSizes?.[game]).filter(n=>positive(n)&&n<=64);
      const count = ids.length + Number(!!editor.hostSeat) + (editor.guests||0);
      const nextSize = sizes.find(n=>n>=count);
      const error = interview && ids.length<2 ? '请至少选择两位不同成员。' :
        interview && ids.length>6 ? messages.too_many :
        ids.some(id=>!available(id)) ? messages.missing_card :
        !ids.some(id=>witnesses.includes(id)) ? '请至少保留一位原局成员。' :
        ids.some(id=>!permitted(id)) ? messages.member_disabled :
        !interview && changed && sizes.length && nextSize!==count ?
          (nextSize ? '还差 '+(nextSize-count)+' 席，可搭配真人或再选成员。' :
           '人数过多，这款游戏最多 '+sizes.at(-1)+' 席。') : '';
      panel.append(selection,hint('已选 '+ids.length+' 人'));
      if (!interview && ids.some(id=>!witnesses.includes(id))) {
        panel.append(hint('新成员当时不在场，只会看到新局配置，不附带旧局来源。'));
      }
      if (error) panel.append(attr(hint(error),{role:'status'}));
      const tools = row(button('cancel-editor','取消',closeEditor,'ap-quiet'));
      if (interview) {
        if (editor.host!==null && !selected.has(editor.host)) editor.host = ids[0];
        if (!selected.has(editor.guest) || editor.host===editor.guest) editor.guest='';
        if (ids.length) panel.append(
          select('host','主持人',[['','我来主持'],...ids.map(id=>[id,name(id)])],editor.host||'',
            host=>{editor.host=host||null; editDraft(editor); render('host');}),
          select('guest','先问谁',[['','不指定'],...ids.filter(id=>id!==editor.host).map(id=>[id,name(id)])],
            editor.guest,id=>{editor.guest=id; editDraft(editor);}));
        const question = key(el('textarea'),'question');
        question.rows = 2;
        question.value = editor.question || '';
        question.oninput = ()=>{
          if (editor.question!==question.value) editDraft(editor);
          editor.question = question.value;
        };
        panel.append(select('mode','发言方式',[['handoff','邀请接话'],['free','自由聊天']],editor.mode,
          mode=>{editor.mode=mode;editDraft(editor);}),el('label','ap-field','开场问题（可选，最多 240 字）',question),
          hint('仅填写可以向在场成员公开的问题。'+(editor.host?'留空使用默认问题。':'留空时不代发问题。')));
        tools.append(primary('prepare',editor.chat?'核对群聊名单':'核对采访草稿',!error && (()=>prepare(item,ids,editor)),'mic'));
      } else {
        // The host verifies the origin even for a changed roster. Only S3 can
        // decide who may see it. Never include any old content in the config.
        panel.append(select('invite-game','建议游戏',[...games],game,
          game=>{editor.game=game; dismissRetry(); render('invite-game');}),
          check('host-seat','为我保留一个席位',!!editor.hostSeat,value=>{
            editor.hostSeat=value; dismissRetry(); render('host-seat');
          }));
        if (sizes.length) panel.append(select('guest-seats','预留朋友席位',
          Array.from({length:Math.max(sizes.at(-1), (editor.guests||0)+1)},(_,i)=>[String(i),i+' 席']),
          String(editor.guests||0),value=>{
            editor.guests=Number(value); dismissRetry(); render('guest-seats');
          }));
        panel.append(hint(changed?'新名单共 '+count+' 席。朋友须重新在线入座，确认前可调整。':
          '沿用原桌公开设置。更改上方任一项后，按新名单计算真人席位。'));
        const payload = changed ? {game_type:game,members:ids} : {};
        if (editor.hostSeat) payload.host=true;
        if (editor.guests) payload.guests=editor.guests;
        tools.append(primary('send-invite','发送邀约',!error && (()=>
          send('invite.propose',payload,item.ref,null,data=>{
            requireData(positive(data.id) && positive(data.rev) && data.status==='pending');
            route({tab:'invites'},'tab-invites','再战邀约已保存。');
          })),'invites'));
      }
      panel.append(tools);
      return panel;
    }

    const expired = invite => positive(invite.expires_at) && invite.expires_at * 1000 <= Date.now();
    function blocker(item) {
      const first = list(item.blockers)[0];
      return first ? fault(first.code).code : '';
    }
    // Rebuild the public lobby shape explicitly. Never spread a service object
    // into the lobby. Its admission checks and final confirmation belong to S5.
    function lobbyConfig(raw) {
      if (!games.has(raw?.game_type) || typeof raw.host!=='boolean' ||
          !Number.isSafeInteger(raw.guests) || raw.guests<0 || raw.guests>64 ||
          !raw.options || typeof raw.options!=='object' || Array.isArray(raw.options)) return null;
      const ids = unique(raw.members);
      if (!ids.length || ids.length>64 || ids.length!==raw.members.length) return null;
      const allowed = {wolf:['sheriff','win'],millions:['no_repeat','random_leader'],beacon:[]};
      const options = {};
      for (const key of Object.keys(raw.options).sort()) {
        if (!allowed[raw.game_type].includes(key)) return null;
        const value = raw.options[key];
        if (key==='win' ? !text(value).trim() || value.length>16 : typeof value!=='boolean') return null;
        options[key] = value;
      }
      return {game_type:raw.game_type,members:ids,host:raw.host,guests:raw.guests,options};
    }
    function problem(item,config) {
      if (!config) return 'selection_changed';
      if (!config.members.every(available)) return 'missing_card';
      if (!config.members.every(playable)) return 'member_disabled';
      return blocker(item);
    }
    // Only an explicit change of seats can take a blocked invitation to
    // the editor. The lobby clears unavailable members and every guest token.
    function canAdjust(item) {
      const issues = list(item.blockers);
      return item.can_confirm===false && issues.length>0 &&
        issues.every(issue=>['member_disabled','guest_offline','size_changed'].includes(issue?.code));
    }
    function gathering(item) {
      act('openGathering',{invite:item.id,id:item.gathering},()=>inform('请在组局卡核对当前阵容。'));
    }
    function prefill(invite,adjust=false) {
      const {id,rev} = invite;
      if (expired(invite)) return inform(messages.expired,()=>reload(),true);
      act('request',requestFor('invite.prefill',{id},null,rev),data=>{
        requireData(!expired(invite) && !expired(data) && data.status !== 'expired','expired');
        requireData(data.id===id && data.rev===rev && data.status==='accepted','conflict');
        if (positive(data.gathering)) return gathering(data);
        const config = lobbyConfig(data.config);
        const reason = problem(data,config);
        requireData(!reason || adjust && canAdjust(data),reason);
        requireData((data.can_confirm===true || adjust && canAdjust(data)) &&
          list(data.actions).includes('invite.prefill'),'not_accepted');
        requireData(JSON.stringify(config)===JSON.stringify(lobbyConfig(invite.config)),'selection_changed');
        act('prefillGame',{config,ticket:{id,rev}},()=>inform('已预填大厅，请核对席位后手动开局。'),()=>prefill(invite,adjust));
      });
    }
    function respond(invite,operation,adjust=false) {
      if (expired(invite)) return inform(messages.expired,()=>reload(),true);
      const {id,rev} = invite;
      send('invite.'+operation,{id},null,rev,result=>{
        const states = {accept:'accepted',defer:'deferred',decline:'declined',revoke:'revoked'};
        requireData(result.id===id && result.status===states[operation] && result.rev===rev+1);
        if (operation!=='accept') return reload('tab-invites');
        // Acceptance has committed. Refresh on any discrepancy; never repeat
        // the acceptance merely because the lobby handoff was interrupted.
        page.data.items = page.data.items.map(i=>i.id===id ? result:i);
        render((positive(result.gathering)?'gather-':'prefill-')+id);
        const received = lobbyConfig(result.config);
        requireData(received && JSON.stringify(received)===JSON.stringify(lobbyConfig(invite.config)),'selection_changed');
        if (positive(result.gathering)) return gathering(result);
        if (list(result.actions).includes('invite.prefill') && (adjust && canAdjust(result) ||
            !problem(result,received) && result.can_confirm===true)) {
          prefill(result,adjust);
        }
      });
    }
    function invites() {
      const states = {pending:'待回应',deferred:'稍后再说',accepted:'已接受',declined:'已拒绝',
        revoked:'已撤回',expired:'已过期',invalid:'已失效',consumed:'已开局'};
      const records = page.data.items.filter(v=>positive(v?.id) && positive(v.rev) && Object.hasOwn(states,v.status));
      if (!records.length && !page.cursors?.length) {
        return empty('invites','还没有再战邀约','从共同回忆里选一局，就可以邀请成员再玩一次。');
      }
      const managed = records.some(i=>positive(i.gathering_limit) || positive(i.gathering));
      const body = box('ap-single',hint(managed
        ? '标有征询次数的邀约会逐一询问，其他邀约预填大厅。开桌都要你确认。'
        : '接受邀约只会预填游戏大厅，确认席位后再手动开局。'));
      for (const item of records) {
        const waiting = ['pending','deferred','accepted'].includes(item.status);
        const state = waiting && expired(item) ? 'expired' : item.status;
        const config = waiting && state!=='expired' ? lobbyConfig(item.config) : null;
        const actions = row();
        const entry = el('article','ap-invite',row(title(config?games.get(config.game_type):'再战邀约'),
          badge(states[state])),positive(item.expires_at) && hint('有效至 '+timeLabel(item.expires_at)));
        if (state==='expired') entry.append(hint(messages.expired));
        else if (state==='invalid') entry.append(hint(messages[blocker(item)] || messages.invalid_source));
        else if (waiting) {
          if (config) {
            const byMember=item.initiator?.kind==='member' && members.has(item.initiator.id);
            if (byMember) entry.append(row(badge('再战建议','ap-advice'),memberLink(item.initiator.id,'inviter-'+item.id)));
            else if (item.initiator?.kind==='owner') entry.append(hint('我发起的邀约'));
            entry.append(paragraph('受邀　'+names(config.members)));
            if (refOf(item.ref) && positive(item.room) && positive(item.round)) {
              entry.append(text(item.reason).trim()?paragraph(item.reason):hint('来自已确认的结算'),
                button('why-'+item.id,'查看共同回忆',()=>openDetail('album',{ref:refOf(item.ref)},'why-'+item.id),'ap-link','album'));
            } else entry.append(hint('只分享新局配置。'));
            if (byMember && list(item.actions).includes('invite.decline')) {
              actions.append(button('mute-invite-'+item.id,'不再接收此成员的邀约',()=>{
                send('feed.mute',{member:item.initiator.id,muted:true},null,null,()=>
                  reload('tab-invites','已静音该成员的动态和邀约，可在设置里恢复。'));
              },'ap-quiet'));
            }
            if (config.host || config.guests) entry.append(hint((config.host?'房主参与 · ':'')+'访客席位 '+config.guests));
          }
          const reason = problem(item,config);
          if (reason) entry.append(hint(messages[reason]));
          const ballot = positive(item.gathering_limit) && list(item.actions).includes('invite.accept');
          if (ballot) entry.append(hint('接受后逐一征询，最多 '+item.gathering_limit+' 次模型调用，按尝试计费。人齐后等你确认。'));
          if (state==='accepted' && positive(item.gathering)) {
            entry.append(hint('已交给同伴张罗。请在组局卡查看答复和开桌费用。'));
            actions.append(button('gather-'+item.id,'查看组局卡',ports.openGathering && (()=>gathering(item)),'ap-primary'));
          }
          const choices = state==='accepted' ? [['prefill','预填大厅'],['revoke','撤回']] :
            [['accept',ballot?'接受并征询':'接受并预填'],['defer','稍后再说'],['decline','拒绝'],['revoke','撤回']];
          for (const [op,label] of choices) {
            if (!list(item.actions).includes('invite.'+op)) continue;
            if (op==='prefill' && positive(item.gathering)) continue;
            if (op==='accept' && ballot) {
              actions.append(button(op+'-'+item.id,label,!reason && ports.openGathering && (()=>respond(item,op)),'ap-primary'));
              continue;
            }
            const lobby = op==='accept' || op==='prefill';
            const can = !lobby || (!reason && ports.prefillGame && (op!=='prefill' || item.can_confirm===true));
            actions.append(button(op+'-'+item.id,label,can && (()=>op==='prefill'?prefill(item):respond(item,op)),
              lobby?'ap-primary':op==='revoke'?'ap-danger':'ap-quiet'));
            if (lobby && config && ports.prefillGame && canAdjust(item)) {
              actions.append(button('adjust-'+item.id,op==='prefill'?'换人并配置':'接受并换人',
                ()=>op==='prefill'?prefill(item,true):respond(item,op,true),'ap-soft'));
            }
            if (lobby && can) entry.append(hint('在大厅可换人、补真人或改游戏。确认后才会开局。'));
          }
          entry.append(actions);
        }
        body.append(entry);
      }
      body.append(pager());
      return body;
    }

    function refresh() {
      if (!alive()) return Promise.resolve();
      if (entryOnly) {
        ++generation;
        busy = false;
        inform();
        status.textContent = '';
        content.setAttribute('aria-busy','false');
        content.replaceChildren();
        frame.hidden = !verifiedCandidate(candidate);
        if (!frame.hidden) {
          const {room,round} = candidate, locator = {room,round};
          if (refOf(candidate.ref)) locator.ref = refOf(candidate.ref);
          content.append(button('enter','散场之后',ports.openPanel && (()=>act('openPanel',locator)),
            'ap-soft','sparkle'));
        }
        return Promise.resolve();
      }
      const key = frame.contains(doc.activeElement) && doc.activeElement.dataset.apKey;
      return Promise.all([reload(key),loadStatus()]);
    }

    function update(patch={}) {
      if (disposed) return Promise.resolve();
      if ('access' in patch) config.access = patch.access;
      if (!alive()) {
        destroy();
        return Promise.resolve();
      }
      if ('members' in patch) {
        artwork = null;
        members = new Map();
        const labels = new Set(), duplicate = new Set();
        for (const m of list(patch.members)) {
          if (!memberId(m?.id) || m.id===ports.actor || members.has(m.id) ||
              ('enabled' in m && typeof m.enabled!=='boolean')) continue;
          const label = text(m.name).trim() || m.id;
          if (labels.has(label)) duplicate.add(label);
          labels.add(label);
          members.set(m.id,{id:m.id,name:label,avatar:m.avatar,portrait:m.portrait,enabled:m.enabled,
            tableEligible:m.tableEligible,available:m.available});
        }
        for (const m of members.values()) m.duplicate = duplicate.has(m.name);
      }
      if (!entryOnly && (patch===ports || 'members' in patch)) {
        const previous = draftOwners.get(draftsByPage);
        const signature = JSON.stringify([ports.actor,...[...members.values()].map(m=>[m.id,m.name,m.enabled])]);
        if (previous?.doc!==doc || previous.signature!==signature) {
          discardDraft(page);
          draftsByPage.clear();
        }
        draftOwners.set(draftsByPage,{doc,signature,settle:settleRestored});
      }
      if ('candidate' in patch) candidate = patch.candidate;
      if ('candidates' in patch) candidates = list(patch.candidates);
      if ('intent' in patch) pendingIntent = ['interview','chat','invite'].includes(patch.intent) ? patch.intent : null;
      if ('cardOwner' in patch) config.cardOwner = members.has(patch.cardOwner) ? patch.cardOwner : null;
      if ('expressions' in patch) expressions = patch.expressions !== false;
      if (!entryOnly && ('ref' in patch || 'tab' in patch)) {
        leavePage(page);
        const ref = refOf(patch.ref);
        const tab=Object.hasOwn(tabs,patch.tab)?patch.tab:'feed';
        page = ref ? {tab:'album',ref,intent:pendingIntent,parent:{tab:'album'},returnTo:'album-'+ref.memory_id} :
          {tab,from:config.cardOwner,to:patch.peer,member:patch.member};
      }
      return refresh();
    }

    function destroy() {
      if (disposed) return;
      if (shared && alive()) parkDraft(page);
      else draftsByPage.clear();
      const owner = draftOwners.get(draftsByPage);
      if (owner?.settle===settleRestored) delete owner.settle;
      disposed = true;
      ++generation;
      ++statusGeneration;
      for (const type of ['click','submit','change']) frame.removeEventListener(type,dispatch);
      frame.removeEventListener('keydown',escape);
      clearPortraits();
      frame.remove();
      for (const node of [content,header,navigation,notice,frame]) node.replaceChildren();
      mounts.delete(root);
      receipts.clear();
      page = {};
      members.clear();
      candidates = [];
      artwork = null;
      candidate = null;
      if (typeof unsubscribe === 'function') unsubscribe();
    }

    // An event from a second tab or the background queue must not close an
    // editor, lose the focus or resubmit an operation whose receipt is pending.
    function invalidate() {
      if (!alive() || loading || busy || message?.retry || savingSettings ||
          page.editor || page.confirm || page.draft?.text || page.tab==='settings') return false;
      refresh();
      return true;
    }
    const handle = {update,refresh,destroy,invalidate};
    mounts.set(root,handle);
    if (alive()) {
      root.replaceChildren(frame);
      for (const type of ['click','submit','change']) frame.addEventListener(type,dispatch);
      frame.addEventListener('keydown',escape);
      handle.ready = update(ports);
      if (typeof ports.subscribe === 'function') unsubscribe = ports.subscribe(refresh);
    } else {
      destroy();
      handle.ready = Promise.resolve();
    }
    return handle;
  }
  return {mount};
})();
