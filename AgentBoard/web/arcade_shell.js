// F owns the route, the directory and the lifetime of the page in slots.page.
(() => {
  'use strict';

  const mounts = new WeakMap();
  const destinations = [
    ['home','主页'], ['messages','消息'], ['relations','关系'], ['activity','动态'], ['games','游戏']
  ];

  function badge(entry, {size='md', selected=false}={}) {
    const node = document.createElement('span');
    node.className = 'arcade-badge';
    node.setAttribute('aria-hidden','true');
    node.setAttribute('data-arcade-size',size);
    if (selected) node.setAttribute('data-arcade-selected','true');
    if (entry.number.length > 2) node.setAttribute('data-arcade-wide','');
    node.textContent = entry.number;
    return node;
  }

  function mount(root, ports) {
    mounts.get(root)?.destroy();
    const doc = root.ownerDocument;
    const controls = new Map();
    let member = null, pending = null, generation = 0, destroyed = false;

    function element(tag, name, text) {
      const node = doc.createElement(tag);
      node.className = 'arcade-shell-' + name;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    function button(name, label, command) {
      const node = element('button',name,label);
      node.type = 'button';
      controls.set(node,command);
      return node;
    }

    const shell = element('div','header');
    const bar = element('div','bar');
    const brand = element('div','brand','AgentBoard');
    const nav = element('div','nav');
    nav.setAttribute('role','navigation');
    nav.setAttribute('aria-label','主导航');
    const tabs = new Map(destinations.map(([target,label]) => [target,button('tab',label,target)]));
    nav.append(...tabs.values());
    const tools = element('div','tools');
    const back = button('back','返回','back');
    const more = button('more','','more');
    const current = element('span','current');
    more.append(current,element('span','label','更多'));
    tools.append(back,more);
    bar.append(brand,nav,tools);

    const menu = element('div','menu');
    menu.setAttribute('role','navigation');
    menu.setAttribute('aria-label','更多入口');
    const person = element('div','person');
    const name = element('bdi','name');
    const settings = button('settings','角色设置','settings');
    settings.className += ' arcade-button arcade-button-primary';
    person.append(name,settings);

    // F0 only accepts {target:'classic'} for these tools. The choice on the
    // classic toolbar stays with the user, in particular for backup actions.
    const shortcuts = element('div','shortcuts');
    const hint = element('div','hint','回到经典工作台后，在顶栏选择以下功能。');
    shortcuts.append(hint);
    for (const label of ['留言板','任务','角色卡','备份']) {
      const link = button('link',label,'classic');
      link.title = '回到经典工作台后，从顶栏选择' + (label === '备份' ? '数据备份' : label);
      shortcuts.append(link);
    }
    const exit = button('exit','回到经典工作台','classic');
    menu.append(person,shortcuts,exit);
    const status = element('div','status');
    status.setAttribute('role','status');
    shell.append(bar,menu,status);
    const page = element('div','page');
    page.setAttribute('data-arcade-slot','page');
    root.replaceChildren(shell,page);

    function expand(open, restoreFocus = menu.contains(doc.activeElement)) {
      more.setAttribute('aria-expanded',String(open));
      menu.hidden = !open;
      if (!open && restoreFocus) more.focus();
    }

    function showMember(entry) {
      member = entry?.id ?? null;
      settings.disabled = !entry;
      current.hidden = !entry;
      current.replaceChildren();
      if (entry) current.append(badge(entry,{size:'sm',selected:true}));
      more.setAttribute('aria-description',entry ? '当前角色编号 ' + entry.number : '暂无可用角色');
      name.textContent = entry ? entry.number + ' · ' + entry.name : '暂无可用角色';
    }

    function clearPending() {
      pending?.removeAttribute('aria-busy');
      pending?.removeAttribute('aria-disabled');
      pending = null;
      status.textContent = '';
    }

    async function update(context) {
      if (destroyed) return;
      generation++;
      clearPending();
      expand(false);
      const active = tabs.get(context.page);
      for (const tab of tabs.values()) {
        if (tab === active) tab.setAttribute('aria-current','page');
        else tab.removeAttribute('aria-current');
      }
      if (!context.canBack && doc.activeElement === back) active.focus({preventScroll:true});
      back.hidden = !context.canBack;
      showMember(context.directory.find(m => m.enabled === true && m.id === context.member));
    }

    async function click(event) {
      if (!shell.contains(event.target)) {
        if (!menu.hidden) expand(false);
        return;
      }
      const trigger = event.target.closest('button');
      const command = controls.get(trigger);
      if (!command || trigger.disabled || trigger === pending) return;
      if (trigger === more) {
        expand(menu.hidden);
        return;
      }
      // A settings dialog gets the still-visible disclosure as its return focus.
      expand(false,menu.contains(trigger));
      clearPending();
      const ticket = ++generation;
      pending = trigger;
      trigger.setAttribute('aria-busy','true');
      trigger.setAttribute('aria-disabled','true');
      status.textContent = command === 'back' ? '正在返回…' : '正在打开…';
      let result;
      try {
        if (command === 'back') result = await ports.back();
        else if (command === 'settings') result = await ports.settings(member);
        else result = await ports.navigate({target:command});
      } catch {
        result = null;
      }
      if (ticket !== generation) return;
      clearPending();
      if (result?.ok === true) return;
      const code = result?.error?.code;
      if (code === 'forbidden' || code === 'stale') {
        showMember(null);
        status.textContent = '角色或访问权限已变更，请回到主页重新选择。';
      } else if (code === 'busy') status.textContent = '工作台正忙，请稍后再试。';
      else if (code !== 'cancelled') status.textContent = result ?
        '暂时无法打开，请稍后再试。' : '连接中断，请检查连接后重试。';
    }

    function keydown(event) {
      if (event.key === 'Escape' && !menu.hidden) {
        event.preventDefault();
        expand(false,true);
      }
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      generation++;
      root.removeEventListener('click',click);
      shell.removeEventListener('keydown',keydown);
      shell.remove();
      page.remove();
      mounts.delete(root);
    }

    root.addEventListener('click',click);
    shell.addEventListener('keydown',keydown);
    const handle = {slots:{page}, ready:update(ports.context), update, destroy};
    mounts.set(root,handle);
    return handle;
  }

  window.AgentBoardArcadeShell = Object.freeze({mount,badge});
})();
