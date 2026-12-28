"""Offline browser regression for host upgrades. Run after setup_worktree.py.

Use the real three-table fixture and the current static files. Only the legacy
asset list, old cast catalog and a failed script response are simulated.
"""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from ipaddress import ip_network
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from afterparty_ui_check import serving
from online import Guests, PlayerHandler, token
from server import CampaignHost, Handler, _HOST_ASSETS, _HOST_TAG
from setup_worktree import APP, setup
from social_ui_check import fixture


class UpgradeHost(Handler):
    def do_GET(self):
        if self.path in ("/?classic", "/?legacy"):
            page = (APP / "web/index.html").read_bytes()
            if self.path == "/?legacy":
                extensions = b"\n".join(line for line in _HOST_ASSETS.splitlines() if b"/ap_" not in line)
                page = page.replace(_HOST_TAG, extensions, 1)
            return self.respond(page, mime="text/html")
        super().do_GET()

    def do_POST(self):
        if urlsplit(self.path).path not in ("/api/afterparty", "/api/cast"):
            self.close_connection = True
            return self.respond({"error": "Disabled in this fixture."}, 405)
        super().do_POST()


def main():
    setup()
    with TemporaryDirectory(prefix="ap-upgrade-") as tmp, ExitStack() as stack:
        for module in ("ap_host", "game_service", "discussion"):
            adapter = stack.enter_context(patch(module + ".model_for", side_effect=AssertionError("unexpected model")))
            stack.callback(adapter.assert_not_called)
        root = Path(tmp)
        ws = fixture(root)
        host = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PWG_PORT", 0))), UpgradeHost))
        guest = stack.enter_context(Guests(("127.0.0.1", 0), PlayerHandler))
        campaign = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        host.workspace = ws
        guest.gateway, guest.network, guest.check = ws.online, ip_network("127.0.0.1/32"), "offline-upgrade"
        campaign.workspace = CampaignHost(root / "separate.db", ws.profiles)
        owner, visitor, standalone = (stack.enter_context(serving(http)) for http in (host, guest, campaign))
        ws.online.phase, ws.online.origin, ws.online.http = "ready", visitor, guest
        ws.online.provider, ws.online.invite = "lan", token()
        subprocess.run(["node", "-", owner, visitor, standalone], input=CHECK, encoding="utf8",
                       cwd=APP, check=True, timeout=150)
        with ws.conn() as c:
            for table in ("bond_memories", "ap_job_tasks", "ap_feed_items", "ap_host_requests"):
                assert not c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone(), table
            assert c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0] == 3


CHECK = r"""
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const [owner, visitor, standalone] = process.argv.slice(2);
const assets = ['/ap_host.js','/ap_panel.js','/ap_panel.css','/ap_reactions.js','/ap_reactions.css'];

async function boundaries(context) {
  const api = context.request;
  for (const path of assets) {
    const response = await api.get(owner + path);
    assert.equal(response.status(),200,path);
    assert.equal(response.headers()['cache-control'],'no-store');
  }
  const {online} = await (await api.get(owner+'/api/game')).json();
  assert.equal(new URL(online.url).origin,visitor);
  for (const [origin,url] of [[visitor,online.url],[standalone,standalone+'/trpg']]) {
    const page = await context.newPage();
    assert.equal((await page.goto(url)).status(),200);
    await page.locator(origin===standalone?'#shelf':'#join').waitFor({state:'attached'});
    assert.equal(await page.locator('#afterpartyPanel,#afterpartyNav,script[src^="/ap_"]').count(),0);
    await page.close();
    for (const route of [...assets,'/api/state?view=afterparty','/api/bonds','/api/avatar?agent=Alpha','/api/cast']) {
      assert.equal((await api.get(origin + route)).status(),404,route);
    }
    const result = await api.post(origin + '/api/afterparty',{headers:{Origin:origin},data:{action:'automation.status'}});
    assert.equal(result.status(),404);
  }
}

async function upgrade(context, width) {
  const page = await context.newPage();
  const errors = [], requests = [];
  page.on('pageerror', e=>errors.push(e.message));
  let mode = 'classic';
  await page.route('**/*',async route=>{
    const url = new URL(route.request().url());
    requests.push(url.pathname);
    if (mode==='legacy' && url.pathname==='/api/game-catalog') {
      const response = await route.fetch();
      const catalog = await response.json();
      for (const g of catalog.games) g.players = [{id:'retired-seat', agent:'Alpha'}];
      return route.fulfill({response,json:catalog});
    }
    if (mode==='missing' && url.pathname==='/ap_host.js') {
      return route.fulfill({status:404,body:''});
    }
    return route.fallback();
  });
  const $ = selector=>page.locator(selector);
  const room = id=>$('.pastRooms [data-game="open"][data-id="'+id+'"]');
  const foot = $('.gameFoot');
  const social = foot.locator('[data-game="chat"],[data-game="album"],[data-game="invite"],[data-game="interview"]');
  const enter = async button=>{await button.press('Enter');};
  for (mode of ['classic','legacy']) {
    requests.length = 0;
    await page.goto(owner+'/?'+mode+'#games');
    await $('.gamesHome .archiveWarning').waitFor();
    assert.equal(await $('[data-game="setup"]:enabled').count(),0);
    assert.equal(await $('#afterpartyNav').isVisible(),false);
    assert.equal(requests.includes('/api/game-catalog'),mode==='legacy');
    if (mode==='legacy') {
      assert.match(await room(1).innerText(),/灯塔接力/);
      await $('.campaignTile').first().waitFor();
    }
    await enter(room(mode==='classic'?3:1));
    await foot.waitFor();
    assert.match(await foot.innerText(),/重启本机服务/);
    assert.equal(await social.count(),0);
    if (mode==='legacy') {
      const remember = foot.locator('[data-bond-game]');
      await enter(remember);
      await $('#bondDialog[open] blockquote').waitFor();
      await page.keyboard.press('Escape');
      await $('#bondDialog[open]').waitFor({state:'detached'});
      await foot.locator('[data-bond-game]:focus').waitFor();
    }
    assert.deepEqual(requests.filter(p=>assets.includes(p)||p==='/api/afterparty'||p==='/api/cast'),[]);
    assert.deepEqual(errors,[]);
  }
  mode = 'missing';
  requests.length = 0;
  await page.goto(owner+'/#games');
  await room(1).waitFor();
  assert.ok(requests.includes('/ap_host.js'));
  await enter(room(1));
  await foot.waitFor();
  if (await social.count()) await enter(social.first());
  assert.deepEqual(errors,[],'a missing host script must not break the replay');
  assert.equal(await social.count(),0);
  assert.equal(await foot.locator('[data-bond-game]').count(),0);
  assert.match(await foot.innerText(),/刷新/);
  assert.ok(!requests.includes('/api/afterparty'));
  await enter(foot.locator('[data-game="lobby"]'));
  await room(1).waitFor();

  // An already open tab may still issue the old read or write. Both must
  // return a refresh instruction, and a reload must restore the new controls.
  const replies = await page.evaluate(async()=>{
    const results = [];
    for (const method of ['GET','POST']) {
      const res = await fetch('/api/cast?game_type=wolf',{method,headers:{'Content-Type':'application/json'},
        body:method==='GET'?undefined:JSON.stringify({agent:'Alpha',instance:'old',action:'add',body:'不可保存'})});
      results.push([res.status,res.headers.get('cache-control'),(await res.json()).error]);
    }
    return results;
  });
  for (const [status,cache,message] of replies) {
    assert.equal(status,410);
    assert.equal(cache,'no-store');
    assert.match(message,/刷新/);
  }
  mode = 'current';
  await page.reload();
  await $('#afterpartyNav').waitFor();
  await enter(room(1));
  await enter(foot.locator('[data-game="album"]'));
  await $('#afterpartyPanel [data-ap-key="remember"]:enabled').waitFor();
  assert.match(await $('#afterpartyPanel').innerText(),/供能/);
  assert.doesNotMatch(await $('#afterpartyPanel').innerText(),/不得转存|retired-seat/);
  await page.keyboard.press('Tab');
  assert.ok(await $('#afterpartyPanel').evaluate(p=>p.contains(document.activeElement)));
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await enter($('header [data-view="games"]'));
  await $('#gameView .gameFoot, #gameView .gamesHome').first().waitFor();
  await $('#afterpartyPanel').waitFor({state:'hidden'});
  assert.equal(await $('#afterpartyPanel > *').count(),0);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(width,'classic + legacy, script loss, 410 and reload, keyboard, panel teardown OK');
}

(async()=>{
  const executablePath = process.env.AGENTBOARD_TEST_BROWSER;
  const browser = await chromium.launch(executablePath?{executablePath}:{channel:'msedge'});
  try {
    for (const width of [1440,390]) {
      const mobile = width===390;
      const context = await browser.newContext({viewport:{width,height:mobile?844:960},locale:'zh-CN',
        isMobile:mobile,hasTouch:mobile,reducedMotion:mobile?'reduce':'no-preference'});
      context.setDefaultTimeout(8000);
      const blocked = [];
      await context.route('**/*',route=>{
        const origin = new URL(route.request().url()).origin;
        if ([owner,visitor,standalone].includes(origin)) return route.continue();
        blocked.push(origin);
        return route.abort();
      });
      if (!mobile) await boundaries(context);
      await upgrade(context,width);
      assert.deepEqual(blocked,[]);
      await context.close();
    }
    console.log('Browser',browser.version(),'owner, guest and standalone campaign boundaries OK');
  } finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
"""


if __name__ == "__main__":
    main()
