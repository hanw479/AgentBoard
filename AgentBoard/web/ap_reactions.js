'use strict';

// mount(root,{access:'owner',member,room,hidden,enabled,event}) -> {update(patch),destroy()}.
// member = the workbench {id,name,avatar?,portrait?}. An event is a separately
// projected {member,room,at,expression,committed:true,authorized:true,visibility:'public'}.
// at is the commit time in UTC seconds. No game snapshot, private action or model state.
window.AgentBoardReactions = (() => {
  const mounts = new WeakMap();
  const ttl = 8000;
  const faces = new Map([
    ['neutral',    ['平静','M8 10v1m8-1v1M9 15q3 1 6 0']],
    ['happy',      ['开心','M5 11q2.5-5 5 0m4 0q2.5-5 5 0M8 14q4 7 8 0']],
    ['thinking',   ['思考','M6 9l4-1m-2 3h.2M16 10h.2M9 16q2-2 4-1m3 2 2-3']],
    ['proud',      ['得意','M5 10l5-2m4 0 5 2M7 11h2m6 0h2M8 15q5 3 9-2']],
    ['surprised',  ['惊讶','M7 8v2m10-2v2M10 16a2 2 0 1 0 4 0 2 2 0 1 0-4 0']],
    ['awkward',    ['尴尬','M5 10h3m4 0h2M7 15q2-2 4 0t4 0M18 5q-4 6 0 6t0-6']],
    ['speechless', ['无语','M5 10h5m4 0h5M8 16h.1m3.9 0h.1m3.9 0h.1']],
    ['sad',        ['沮丧','M5 10q3 0 4-2m6 0q1 2 4 2M8 17q4-5 8 0']]
  ]);

  // Only the member key, expression key and a fresh canvas encoding survive the editor.
  const keyFor = (id, expression) => 'AgentBoard:face:v1:'+JSON.stringify([id,expression]);
  const prefix = 'data:image/png;base64,';
  const maxSide = 96;

  function pngHeader(bytes, limit) {
    if (bytes.byteLength < 24) return false;
    const view = new DataView(bytes);
    if (view.getUint32(0) !== 0x89504e47 || view.getUint32(4) !== 0x0d0a1a0a ||
        view.getUint32(8) !== 13 || view.getUint32(12) !== 0x49484452) return false;
    const w = view.getUint32(16), h = view.getUint32(20);
    return w > 0 && h > 0 && w <= limit && h <= limit;
  }

  function checkedPNG(value) {
    if (typeof value !== 'string' || value.length > 60000 || !value.startsWith(prefix)) return null;
    const body = value.slice(prefix.length);
    if (body.length < 32 || body.length % 4 || !/^[a-zA-Z0-9+/]+={0,2}$/.test(body)) return null;
    const header = Uint8Array.from(atob(body.slice(0,32)), c=>c.charCodeAt(0));
    return pngHeader(header.buffer,maxSide) ? value : null;
  }

  function readPNG(key) {
    try {
      return checkedPNG(window.localStorage.getItem(key));
    } catch {
      // Browsers can block site storage. Keep the original badge available.
      return null;
    }
  }

  async function normalize(doc, file) {
    if (file.type !== 'image/png' || file.size > 1024 * 1024 ||
        !pngHeader(await file.slice(0,24).arrayBuffer(),1024)) return null;
    const bitmap = await window.createImageBitmap(file);
    try {
      const scale = Math.min(1,maxSide / Math.max(bitmap.width,bitmap.height));
      const canvas = doc.createElement('canvas');
      canvas.width = Math.max(1,Math.round(bitmap.width * scale));
      canvas.height = Math.max(1,Math.round(bitmap.height * scale));
      const ctx = canvas.getContext('2d');
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
      return checkedPNG(canvas.toDataURL('image/png'));
    } finally {
      bitmap.close();
    }
  }

  // Keep the badge mounted. Only the contents change, so interrupted movement retargets.
  function symbol(doc) {
    const svg = tag => doc.createElementNS('http://www.w3.org/2000/svg',tag);
    const badge = svg('svg'), features = svg('path');
    badge.setAttribute('viewBox','0 0 24 24');
    badge.setAttribute('aria-hidden','true');
    function paint(expression, png, failed) {
      features.setAttribute('d',faces.get(expression)[1]);
      // Inherit the badge's visibility when expressions are disabled.
      features.removeAttribute('visibility');
      badge.replaceChildren(features);
      if (!png) return;
      const image = svg('image');
      image.setAttribute('width','24');
      image.setAttribute('height','24');
      image.onload = () => {
        if (badge.children[1] === image) features.setAttribute('visibility','hidden');
      };
      image.onerror = () => {
        if (badge.children[1] !== image) return;
        image.remove();
        failed?.();
      };
      badge.append(image);
      image.setAttribute('href',png);
    }
    return {badge,paint};
  }

  // Appended only by the owner settings page. No post, turn, or image URL is accepted.
  function settings({document:doc, members}) {
    function node(tag, cls, text) {
      const el = doc.createElement(tag);
      el.className = 'ap-face-'+cls;
      if (text) el.textContent = text;
      return el;
    }
    const section = node('section','settings');
    section.className += ' ap-local-faces';
    section.append(node('h3','title ap-heading','本地表情图片'));
    const people = members.filter(m=>m?.enabled !== false && typeof m.id === 'string' && m.id);
    if (!people.length) {
      section.append(node('p','hint','启用成员后，可以为不同表情选择本地图片。'));
      return section;
    }
    section.append(node('p','hint','仅在此浏览器、当前地址和端口生效。图片不会上传，也不随工作台备份。'));
    const fields = node('div','fields ap-limits');
    function select(field, title, options) {
      const label = node('label','field ap-field',title);
      const input = node('select',field);
      for (const [value,text] of options) {
        const option = node('option','option',text);
        option.value = value;
        input.append(option);
      }
      input.value = options[0][0];
      label.append(input);
      fields.append(label);
      return input;
    }
    const names = people.map(p=>p.name || '未命名成员');
    const member = select('member','成员',names.map((name,i)=>[
      String(i),names.indexOf(name) === names.lastIndexOf(name) ? name : name+' · '+(i+1)
    ]));
    const mood = select('expression','表情',Array.from(faces,([id,[label]])=>[id,label]));
    const preview = node('div','preview'), {badge,paint} = symbol(doc);
    const sample = node('span','sample');
    sample.setAttribute('role','img');
    sample.append(badge);
    const detail = node('div','details');
    const caption = node('strong','caption');
    detail.append(caption,node('p','hint','PNG 图片，限 1 MB、1024 × 1024 像素以内。最长边缩至 96 像素。'));
    preview.append(sample,detail);
    const file = node('input','file');
    file.type = 'file';
    file.accept = 'image/png';
    file.hidden = true;
    const actions = node('div','actions ap-row');
    function button(id, text) {
      const el = node('button',id,text);
      el.className += ' ap-btn';
      el.type = 'button';
      actions.append(el);
      return el;
    }
    const pick = button('pick','选择图片'), save = button('save','保存表情');
    pick.className += ' ap-soft';
    save.className += ' ap-primary';
    const cancel = button('cancel','取消预览'), reset = button('reset','恢复内置'), undo = button('undo','撤销');
    const status = node('p','status');
    status.setAttribute('role','status');
    section.append(fields,preview,file,actions,status);

    let key, saved, draft, previous, revision = 0;
    function render(message = '') {
      const source = draft ? '待保存' : saved ? '本地图片' : '内置表情';
      caption.textContent = faces.get(mood.value)[0]+' · '+source;
      sample.setAttribute('aria-label',caption.textContent);
      paint(mood.value,draft || saved,()=>{ status.textContent = '图片无法显示，请重新选择。'; });
      pick.textContent = saved ? '更换图片' : '选择图片';
      save.hidden = cancel.hidden = !draft;
      reset.hidden = !saved || !!draft;
      undo.hidden = previous === undefined || !!draft;
      status.textContent = message;
    }
    function load(message) {
      revision++;
      key = keyFor(people[member.value].id,mood.value);
      saved = readPNG(key);
      previous = draft = undefined;
      render(message);
    }
    function commit(value, message, undoing = false) {
      if (readPNG(key) !== saved) {
        load('其他页面修改了这张图片。已更新预览，请重新确认。');
        pick.focus({preventScroll:true});
        return;
      }
      try {
        if (value) window.localStorage.setItem(key,value);
        else window.localStorage.removeItem(key);
      } catch {
        status.textContent = '保存失败，请检查浏览器的存储权限和剩余空间。';
        return;
      }
      revision++;
      previous = undoing ? undefined : saved;
      saved = value;
      draft = undefined;
      render(message);
      pick.focus({preventScroll:true});
    }
    member.onchange = mood.onchange = () => load();
    pick.onclick = () => file.click();
    file.onchange = async () => {
      const chosen = file.files[0];
      if (!chosen) return;
      file.value = '';
      const request = ++revision;
      draft = undefined;
      render('正在读取图片…');
      let png;
      try {
        png = await normalize(doc,chosen);
      } catch {
        png = null;
      }
      if (request !== revision) return;
      draft = png;
      render(png ? '预览已就绪，保存后生效。' : '读取失败，请选择符合大小要求的有效 PNG 图片。');
    };
    cancel.onclick = () => {
      draft = undefined;
      render('已取消预览。');
      pick.focus({preventScroll:true});
    };
    save.onclick = () => { if (draft) commit(draft,'已保存本地表情。'); };
    reset.onclick = () => commit(null,'已恢复内置表情。');
    undo.onclick = () => { if (previous !== undefined) commit(previous,'已撤销上次修改。',true); };
    load();
    return section;
  }

  // Match app.js robot(). Expressions never change the avatar request.
  function avatarURL(member) {
    if (typeof member.avatar === 'string' && member.avatar) {
      return '/api/avatar?agent='+encodeURIComponent(member.id)+'&v='+encodeURIComponent(member.avatar);
    }
    const path = member.portrait;
    return typeof path === 'string' && /^\/(?:crew\/)?[\w-]+\.(?:png|jpe?g|webp)$/i.test(path) ? path : '';
  }

  function mount(root, options) {
    mounts.get(root)?.destroy();
    const doc = root.ownerDocument;
    const span = cls => {
      const el = doc.createElement('span');
      el.className = cls;
      return el;
    };
    const face = span('ap-reaction'), portrait = span('ap-portrait');
    const fallback = span('ap-initial'), photo = doc.createElement('img'), caption = span('ap-caption');
    const {badge,paint} = symbol(doc);
    face.setAttribute('role','img');
    photo.alt = '';
    photo.hidden = true;
    portrait.append(fallback,photo,badge);
    face.append(portrait,caption);

    let room, memberId, name, timer, url = '', lastAt = -1;
    let hidden = true, enabled = true, owner = false, destroyed = false;

    function show(expression, png) {
      clearTimeout(timer);
      const [label] = faces.get(expression);
      face.dataset.apExpression = expression;
      face.setAttribute('aria-label',enabled ? name+'，'+label : name);
      caption.textContent = label;
      caption.hidden = !enabled;
      badge.setAttribute('visibility',enabled ? 'visible' : 'hidden');
      paint(expression,png);
    }

    function update(patch = {}) {
      if (destroyed) return;
      if ('access' in patch) owner = patch.access === 'owner';
      if (!owner) {
        destroy();
        return;
      }
      const member = patch.member;
      const newRoom = 'room' in patch ? patch.room : room;
      const newId = 'member' in patch ? member?.id : memberId;
      const reset = newRoom !== room || newId !== memberId;
      if (typeof newId !== 'string' || !newId) {
        destroy();
        return;
      }
      if (reset) {
        lastAt = -1;
        hidden = true;
      }
      room = newRoom;
      memberId = newId;
      if ('hidden' in patch) hidden = patch.hidden !== false;
      if ('enabled' in patch) enabled = patch.enabled !== false;
      if (member) {
        name = typeof member.name === 'string' && member.name.trim() || memberId;
        fallback.textContent = Array.from(name)[0];
        const next = avatarURL(member);
        if (url !== next) {
          url = next;
          photo.hidden = !url;
          photo.onerror = () => { photo.hidden = true; };
          if (url) photo.src = url;
        }
      }
      if (reset || !enabled || hidden) show('neutral');
      else if (member || 'enabled' in patch) {
        const label = faces.get(face.dataset.apExpression)[0];
        face.setAttribute('aria-label',name+'，'+label);
        caption.hidden = false;
        badge.setAttribute('visibility','visible');
      }
      if (hidden || !enabled || !('event' in patch)) return;
      const event = patch.event;
      if (event && (event.room !== room || event.member !== memberId)) return;
      if (!event || event.authorized !== true || event.committed !== true ||
          event.visibility !== 'public' || !Number.isSafeInteger(room) || room < 1 ||
          !faces.has(event.expression) || !Number.isSafeInteger(event.at)) return show('neutral');

      // Absolute UTC seconds, so polling cannot prolong a reaction.
      const age = Date.now() - event.at * 1000;
      if (age < 0 || event.at < lastAt) return;
      if (age < ttl && event.at === lastAt && event.expression === face.dataset.apExpression) return;
      lastAt = event.at;
      if (age >= ttl) return show('neutral');
      const png = readPNG(keyFor(memberId,event.expression));
      show(event.expression,png);
      if (png || event.expression !== 'neutral') timer = setTimeout(() => show('neutral'),ttl - age);
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      clearTimeout(timer);
      photo.onerror = null;
      badge.replaceChildren();
      if (root.children[0] === face) root.replaceChildren();
      mounts.delete(root);
    }

    const handle = {update,destroy};
    mounts.set(root,handle);
    update(options);
    if (!destroyed) root.replaceChildren(face);
    return handle;
  }

  return {mount,settings};
})();
