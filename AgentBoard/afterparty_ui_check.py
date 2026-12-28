"""Run T10 against disposable workspaces with Node Playwright and Edge, entirely on loopback."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from ipaddress import ip_network
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from board import encode
from game_archive import dump_table
from game_registry import GAMES
from online import Guests, PlayerHandler, token
from server import Handler, Workspace
from test_public_rounds import MARKER, play_round


class OfflineHost(Handler):
    def do_POST(self):
        if urlsplit(self.path).path not in ("/api/afterparty", "/api/game", "/api/bonds", "/api/room"):
            self.close_connection = True
            return self.respond({"error": "Disabled in the offline fixture."}, 405)
        super().do_POST()


def scoring_room(root):
    profiles = root / "profiles.json"
    members = {"Alpha": "小禾", "Beta": "海棠"}
    team = {key: dict(name=name, provider="openai", model="offline", connection="local",
                      task_tools=[], enabled=True) for key, name in members.items()}
    profiles.write_text(encode(team), "utf8")
    db = root / "test.db"
    seats = [dict(agent=None, name="我")] + [dict(agent=k, name=v) for k, v in members.items()]
    table = GAMES["beacon"].create(seats, {})
    table.minds["2"]["note"] = MARKER
    for _ in range(3):
        play_round(table)
    assert table.status == "scoring"
    with Workspace(db, profiles).conn() as c:
        c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                     VALUES(?,?,?,?,?)""", (len(seats), table.status, table.result, dump_table(table), "beacon"))
        # Simulate an unreadable avatar with a valid version. No user images are read.
        c.execute("INSERT INTO avatars VALUES(?,?,?)", ("Alpha", "test-image", b"broken"))
    return Workspace(db, profiles)


def scripted(board):
    def decide(messages, tools):
        assert len(tools) == 1 and MARKER not in encode(messages)
        data = json.loads(messages[1]["content"])
        tool = tools[0]["name"]
        if tool == "share":
            assert "校光 0/" in data["fact"]["body"]
            decide.on_usage(dict(total_tokens=30))
            if data["kind"] == "post":
                args = dict(body="校光没跟上，这次没点亮。", emoji="thinking", invite=True)
            else:
                assert "校光没跟上" in data["parent"]["body"]
                args = dict(body="下一局先一起报缺口吧。", emoji="happy")
        else:
            assert tool == "speak" and data["speaker"] == board.me
            assert "校光 0/" in data["interview"]["settlement"]["body"]
            args = dict(text={"Alpha": "下次先看校光需求。", "Beta": "我来核对两边的总量。"}[board.me], done=True)
        return dict(name=tool, arguments=args)
    return decide


@contextmanager
def serving(http):
    thread = Thread(target=http.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}"
    finally:
        http.shutdown()
        thread.join(5)


def check(root, width):
    ws = scoring_room(root)
    port = int(os.environ.get("PWG_PORT", 0))
    with ThreadingHTTPServer(("127.0.0.1", port), OfflineHost) as host, \
            Guests(("127.0.0.1", 0), PlayerHandler) as guest:
        host.workspace = ws
        guest.gateway = ws.online
        guest.network = ip_network("127.0.0.1/32")
        guest.check = "offline-check"
        with serving(host) as address, serving(guest) as public:
            ws.online.phase, ws.online.origin, ws.online.http = "ready", public, guest
            ws.online.provider, ws.online.invite = "lan", token()
            try:
                subprocess.run(["node", "-", address, public, str(width)], input=CHECK, encoding="utf8",
                               cwd=Path(__file__).resolve().parent, check=True, timeout=150)
            finally:
                for worker in (ws.afterparty.worker, ws.room.worker, ws.games.worker):
                    if worker:
                        worker.join(5)
                        assert not worker.is_alive()
    assert ws.games.id == 2 and ws.games.table.status == "playing"
    assert not ws.games.table.ledger and MARKER not in dump_table(ws.games.table)
    with ws.conn() as c:
        assert c.execute("SELECT count(*) FROM bond_memories WHERE source='game' AND kind='event'").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM bond_memories WHERE kind='impression'").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM wolf_rooms").fetchone()[0] == 2
        assert c.execute("SELECT count(*) FROM discussions WHERE interview=1").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM ap_feed_items WHERE depth=2 AND author='我'").fetchone()[0] == 1


def main():
    with patch("discussion.model_for", scripted), patch("ap_host.model_for", scripted), \
            patch("game_service.model_for", side_effect=AssertionError("The owner must act first")) as deal:
        for width in (1440, 390):
            with TemporaryDirectory(prefix="afterparty-ui-") as tmp:
                check(Path(tmp), width)
                deal.assert_not_called()


CHECK = r"""
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const [url,guest,size]=process.argv.slice(2);
const width=Number(size),mobile=width<600;
(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try {
    const context=await browser.newContext({viewport:{width,height:mobile?844:960},locale:'zh-CN',
      reducedMotion:mobile?'reduce':'no-preference',hasTouch:mobile,isMobile:mobile});
    const errors=[];
    await context.route('**/*',route=>{
      if([url,guest].includes(new URL(route.request().url()).origin)) return route.continue();
      errors.push('unexpected network');return route.abort();
    });
    const page=await context.newPage();
    context.setDefaultTimeout(10000);
    page.on('response',r=>{if(r.status()>=400)errors.push([new URL(r.url()).pathname,r.status()]);});
    page.on('pageerror',err=>errors.push(err.message));
    const $=s=>page.locator(s);
    const press=async el=>{
      if(mobile)return el.tap();
      await el.press('Enter');
    };
    const table=()=>context.request.get(url+'/api/game').then(r=>r.json());
    const game=key=>$('[data-game="'+key+'"]:visible');

    const panel=$('#afterpartyPanel');
    const ap=key=>panel.locator('[data-ap-key="'+key+'"]');
    const navigate=name=>press(page.getByRole('button',{name,exact:true}));
    // Hold only the reply. The real server still handles and commits the request.
    async function delay(path,action) {
      const target=url+'/api/'+path;
      let release;
      const gate=new Promise(resolve=>{release=resolve;});
      const matches=r=>r.url()===target && r.method()==='POST' && r.postDataJSON().action===action;
      const stalled=async route=>{
        if(!matches(route.request()))return route.fallback();
        const result=await route.fetch();
        await gate;
        await route.fulfill({response:result});
      };
      await page.route(target,stalled);
      return async()=>{
        const received=page.waitForResponse(r=>matches(r.request()));
        release();
        const response=await received;
        await response.finished();
        await page.unroute(target,stalled);
        return response.request().postDataJSON();
      };
    }
    const read=async(action,payload={})=>{
      const request=await context.request.post(url+'/api/afterparty',{headers:{Origin:url},data:{action,payload}});
      const reply=await request.json();
      assert.equal(reply.ok,true,action+': '+reply.error?.code);
      return reply.data;
    };
    async function layout(stage) {
      const issues=await page.evaluate(()=>{
        const doc=document.documentElement;
        const checks=[doc,...document.querySelectorAll(
          '#afterpartyPanel,.ap-panel,.ap-shell,.ap-head,.ap-tabs,.ap-content,.ap-row,.ap-copy,'+
          '.ap-form,.ap-editor,.ap-field,.ap-invite,.ap-post,.ap-person,.interviewNote,.gameSetup,.gameFoot,#bondDialog,.bondPair')];
        const clipped=checks.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+2)
          .map(el=>[el.id||el.className||el.tagName,el.clientWidth,el.scrollWidth]);
        if(matchMedia('(pointer:coarse)').matches){
          for(const el of document.querySelectorAll('#afterpartyPanel button')){
            if(el.offsetHeight && el.offsetHeight<44)clipped.push([el.dataset.apKey,el.offsetHeight]);
          }
        }
        return clipped;
      });
      assert.deepEqual(issues,[],stage+' at '+page.viewportSize().width+' '+JSON.stringify(issues));
    }
    async function resizeCheck(){
      const viewport=page.viewportSize();
      for(const w of [320,352,353,384,385,390,560,561,660,661,752,753,980,981,1440]){
        await page.setViewportSize({width:w,height:w<661?780:960});
        await layout('afterparty');
      }
      await page.evaluate(()=>document.documentElement.style.fontSize='200%');
      await layout('large text');
      await page.setViewportSize(viewport);
      await layout('large text');
      await page.evaluate(()=>document.documentElement.style.fontSize='');
    }
    const focused=async key=>{
      await panel.locator('[data-ap-key="'+key+'"]:focus').waitFor();
      assert(await ap(key).evaluate(el=>{
        const {x,y,width,height}=el.getBoundingClientRect();
        const hit=document.elementFromPoint(x+width/2,y+height/2);
        return el.contains(hit) && getComputedStyle(el).outlineStyle!=='none';
      }),'keyboard focus hidden: '+key);
    };

    await page.goto(url);
    await $('#status.ok').waitFor({state:'attached'});
    if(mobile)await press($('#theme'));
    await navigate('散场之后');
    await panel.getByText('还没有动态',{exact:true}).waitFor();
    await ap('settings').filter({hasText:'关'}).waitFor();
    if(!mobile){
      await press(ap('compose'));
      await focused('text');
      await page.keyboard.press('Escape');
      await focused('compose');
      await page.keyboard.press('Shift+Tab');
      await focused('unread');
    }

    const release=await delay('afterparty','album.list');
    await press(ap('tab-album'));
    await panel.locator('.ap-content[aria-busy=true]').waitFor();
    await press(ap('tab-invites'));
    await panel.getByText('还没有再战邀约',{exact:true}).waitFor();
    await release();
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    assert.equal(await ap('tab-invites').getAttribute('aria-pressed'),'true');
    assert.match(await panel.innerText(),/还没有再战邀约/);
    await press(ap('tab-album'));
    await panel.getByText('还没有共同回忆',{exact:true}).waitFor();

    await press(ap('settings'));
    await ap('enabled').waitFor();
    assert(!await ap('enabled').isChecked());
    assert.equal(await ap('limit').inputValue(),'20');
    assert.equal(await ap('room-limit').inputValue(),'4');
    for(const key of ['enabled','invites']){
      if(mobile)await ap(key).tap();
      else await ap(key).press('Space');
      assert(await ap(key).isChecked());
    }
    await ap('room-limit').fill('2');
    await layout('automation');
    await press(ap('submit'));
    await ap('pause').waitFor();
    assert.equal((await read('automation.status')).today.attempts,0);
    await navigate('游戏');
    await panel.waitFor({state:'hidden'});
    await $('.beaconRoom .gameTop').waitFor();
    if(mobile)await press(game('seats'));
    await press(game('skip_review'));
    await press($('#confirmFinish'));
    await game('album').waitFor();
    const ended=await table();
    assert.equal(ended.game.status,'ended');
    assert.equal(ended.game.ledger.length,3);

    await layout('game end');
    const candidates=(await read('candidate.list',{room:ended.room})).options;
    assert.equal(candidates.length,3);
    assert(candidates.every(r=>!r.ref));
    const result=candidates.at(-1).body;
    assert.match(result,/校光 0\/\d+ 点，未点亮/);
    await press(game('album'));
    await ap('remember').waitFor();
    await panel.getByText(result,{exact:true}).first().waitFor();
    await layout('candidate');
    await press(ap('remember'));
    await ap('interview').waitFor();
    await panel.getByText(result,{exact:true}).first().waitFor();
    assert.doesNotMatch(await panel.innerText(),/不得转存/);
    await page.waitForFunction(async()=>{
      const response=await fetch('/api/afterparty',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({action:'automation.status'})});
      return (await response.json()).data?.states.done===2;
    });
    await press(ap('tab-feed'));
    await panel.getByText('校光没跟上，这次没点亮。',{exact:true}).waitFor();
    const root=panel.locator('.ap-post');
    assert.equal(await root.count(),1);
    await press(root.locator('[data-ap-key^="detail-"]'));
    await panel.getByText('下一局先一起报缺口吧。',{exact:true}).waitFor();
    assert.equal(await root.count(),2);
    const labels=await root.evaluateAll(nodes=>nodes.map(n=>n.getAttribute('aria-label')));
    assert.deepEqual(labels.map(s=>s.split('的')[0]).sort(),['小禾','海棠'].sort());
    const reaction=panel.locator('.ap-reaction[data-ap-expression=happy]');
    await reaction.waitFor();
    assert.match(await reaction.getAttribute('aria-label'),/开心/);
    const motion=await reaction.locator('svg').evaluate(node=>{
      const css=getComputedStyle(node);
      return [css.transform,css.transitionDuration];
    });
    if(mobile)assert.deepEqual(motion,['none','0s']);
    else assert.notEqual(motion[1],'0s');
    const broken=panel.locator('.ap-portrait img[src*="agent=Alpha"][hidden]');
    await broken.waitFor({state:'attached'});
    assert(await broken.evaluate(img=>img.complete && !img.naturalWidth && img.hidden));
    await panel.locator('.ap-initial').filter({hasText:/^小$/}).waitFor();
    await layout('comments');
    await page.evaluate(()=>{
      window.reactionTransitions=[];
      document.addEventListener('transitionend',event=>{
        if(event.target.matches('.ap-portrait svg'))window.reactionTransitions.push(event.propertyName);
      });
    });
    await page.waitForFunction(()=>{
      const faces=[...document.querySelectorAll('.ap-post .ap-reaction')];
      return faces.length===2 && faces.every(face=>face.dataset.apExpression==='neutral');
    },null,{timeout:13000});
    if(mobile)assert.deepEqual(await page.evaluate(()=>window.reactionTransitions),[]);
    else{
      await page.waitForFunction(()=>window.reactionTransitions.includes('transform'));
      await press(ap('settings'));
      await ap('expressions').press('Space');
      assert(!await ap('expressions').isChecked());
      await press(ap('back'));
      await root.nth(1).waitFor();
      assert.equal(await panel.locator('.ap-caption:visible').count(),0);
      assert.match(await panel.innerText(),/下一局先一起报缺口/);
    }
    if(mobile)await resizeCheck();
    // A reply belongs to one authorized comment, even after visiting settings or another tab.
    await press(panel.locator('[data-ap-key^="reply-"]'));
    const draft='先核对目标，再各自确认。';
    await ap('text').fill(draft);
    async function reply(){
      // A status refresh can replace the editor between resolving a locator
      // and evaluating it. Read the live editor and its thread in one turn.
      const state=await page.waitForFunction(()=>{
        const view=document.querySelector('#afterpartyPanel .ap-content[aria-busy="false"]');
        const node=view?.querySelector('[data-ap-key="text"]');
        if(!node || !node.getClientRects().length)return false;
        return [node.value,!!view.querySelector('[data-ap-key="cancel-reply"]'),view.querySelectorAll('.ap-post').length];
      },null,{timeout:10000});
      try{return await state.jsonValue();}
      finally{await state.dispose();}
    }
    const reopen=async()=>{
      await press(ap('tab-invites'));
      await panel.locator('.ap-invite').waitFor();
      await press(ap('tab-feed'));
      await press(root.locator('[data-ap-key^="detail-"]'));
    };
    await press(ap('settings'));
    await ap('enabled').waitFor();
    await press(ap('back'));
    assert.deepEqual(await reply(),[draft,true,2]);
    await reopen();
    assert.deepEqual(await reply(),[draft,true,2]);
    await press(ap('submit'));
    await panel.getByText(draft,{exact:true}).waitFor();
    await reopen();
    assert.deepEqual(await reply(),['',false,3]);
    await panel.getByText(draft,{exact:true}).waitFor();
    await press(panel.locator('[data-ap-key^="memory-"]'));
    await ap('interview').waitFor();
    assert.equal(new URL(ended.online.url).origin,guest);
    const visitor=await context.newPage();
    visitor.on('pageerror',err=>errors.push(err.message));
    await visitor.goto(ended.online.url);
    await visitor.locator('#join [name=nick]').fill('访客');
    await press(visitor.locator('#join button'));
    await visitor.getByText('已进入等候区',{exact:true}).waitFor();
    assert.doesNotMatch(await visitor.locator('body').innerText(),/散场之后|自动生成|再战邀约|准备采访|校光没跟上/);
    assert.equal(await visitor.locator('#afterpartyPanel,.ap-panel').count(),0);
    for(const path of ['/ap_panel.js','/ap_reactions.js']){
      assert.equal((await context.request.get(guest+path)).status(),404);
    }
    const denied=await context.request.post(guest+'/api/afterparty',{
      headers:{Origin:guest},data:{action:'feed.list'}});
    assert.equal(denied.status(),404);
    await visitor.close();

    await press(ap('interview'));
    if(mobile){
      await ap('host').selectOption('');
      await ap('guest').selectOption('Beta');
    }else await ap('host').selectOption('Alpha');
    await ap('question').fill('下局怎么分工？');
    assert.equal(await ap('mode').inputValue(),'handoff');
    await press(ap('prepare'));
    await ap('start').waitFor();
    assert.match(await panel.innerText(),/下局怎么分工/);
    await layout('interview');
    await press(ap('start'));
    await $('.interviewNote').waitFor();
    assert((await $('.interviewNote').innerText()).includes(result));
    for(const text of ['下次先看校光需求。','我来核对两边的总量。']){
      await $('#stream').getByText(text,{exact:true}).waitFor();
    }
    const first=await $('#stream .message:not(.me) .bubble').first().innerText();
    if(mobile){
      assert.match(await $('.interviewNote').innerText(),/房主主持/);
      assert.equal(await $('#stream .message.me .bubble').innerText(),'下局怎么分工？');
      assert.equal(first,'我来核对两边的总量。');
    }else{
      assert.match(await $('.interviewNote').innerText(),/主持提示/);
      assert.equal(await $('#stream .message.me').count(),0);
      assert.equal(first,'下次先看校光需求。');
    }
    const speaker=$('#stream .message').filter({hasText:'小禾'}).locator('.avatar');
    const portraits=mobile?[speaker]:[speaker,$('#left [data-agent=Alpha] .avatar'),$('#who .avatar')];
    for(const avatar of portraits)await avatar.locator('svg.mascot').waitFor();
    await layout('room');
    await press($('[data-interview-topic]'));
    await ap('interview').waitFor();
    await panel.getByText(result,{exact:true}).first().waitFor();
    await press(ap('tab-invites'));
    const invite=panel.locator('.ap-invite');
    await invite.waitFor();
    assert.equal(await invite.count(),1);
    assert.match(await invite.innerText(),/待回应/);
    assert((await invite.innerText()).includes(result));
    await layout('invitation');
    await press(invite.locator('[data-ap-key^="accept-"]'));
    await $('#inviteGame').waitFor();
    assert.equal(await $('#inviteGame').inputValue(),'beacon');
    assert.deepEqual((await $('select[data-seat]').evaluateAll(seats=>seats.map(s=>s.value))).sort(),
                     ['','member:Alpha','member:Beta']);
    assert.equal((await table()).rooms.length,1);
    assert.equal((await read('invite.list')).items[0].status,'accepted');
    await layout('prefill');

    const confirm=await delay('game','new');
    const submissions=[];
    page.on('request',r=>{
      if(r.url()===url+'/api/game' && r.method()==='POST' && r.postDataJSON().action==='new'){
        submissions.push(r.postDataJSON().request_id);
      }
    });
    await press(game('create'));
    await $('#gameView[inert]').waitFor();
    await page.keyboard.press('Enter');
    const request=await confirm();
    assert(request.invite.id && request.invite.rev && request.request_id);
    assert.equal(request.current,ended.room);
    assert(!JSON.stringify(request).includes(result));
    await $('.beaconRoom .gameTop').waitFor();
    const fresh=await table();
    assert.equal(fresh.rooms.length,2);
    assert.equal(fresh.game.round,1);
    assert.deepEqual(fresh.game.ledger,[]);
    assert.deepEqual(fresh.game.players.map(p=>p.agent).filter(Boolean).sort(),['Alpha','Beta']);
    assert.equal((await read('invite.list')).items[0].status,'consumed');
    await page.reload();
    await $('.beaconRoom .gameTop').waitFor();
    await navigate('散场之后');
    await panel.getByText('校光没跟上，这次没点亮。',{exact:true}).waitFor();
    assert.equal((await table()).rooms.length,2);
    assert.equal(await root.count(),1);
    assert.deepEqual(submissions,[request.request_id]);
    const status=await read('automation.status');
    assert.equal(status.today.attempts,2);
    assert.equal(status.today.known_tokens,60);

    // Return via the exact author's existing card, then replay the saved public round.
    const owner=await root.locator('.ap-name').innerText();
    await press(root.locator('[data-ap-key^="card-"]'));
    await $('.bondRow').waitFor();
    assert((await $('.bondBook .memoryHead').innerText()).includes(owner));
    assert.equal(await $('.bondRow').count(),1);
    assert.equal(await $('.bondRow p').innerText(),result);
    await press($('[data-bond-album]'));
    await ap('source-record').waitFor();
    await panel.getByText(result,{exact:true}).first().waitFor();
    const holder=owner==='小禾'?'Beta':'Alpha';
    await ap('memory-holder').selectOption(holder);
    await press(ap('opine-record'));
    const dialog=$('#bondDialog[open]');
    await dialog.waitFor();
    assert.equal(await dialog.locator('blockquote').innerText(),result);
    assert.equal(await $('#bondKind').inputValue(),'impression');
    assert.equal(await $('#bondOwner').inputValue(),holder);
    assert(await $('#bondOwner').isDisabled());
    assert.equal(await $('#bondAbout').inputValue(),holder==='Beta'?'Alpha':'Beta');
    assert.equal(await $('.bondRow[aria-current=true] p').innerText(),result);
    await layout('opinion');
    await press(dialog.getByRole('button',{name:'取消'}));
    await dialog.waitFor({state:'hidden'});
    await press($('[data-bond-album]'));
    await press(ap('source-record'));
    await $('[data-voyage="3"]:focus').waitFor();
    assert(await $('[data-channel=ledger][aria-pressed=true]').isVisible());
    assert.equal(await $('#godView:checked,#godMobile:checked').count(),0);
    assert.doesNotMatch(await $('#wolfChat').innerText(),/不得转存/);
    await layout('replay');
    assert.deepEqual(errors,[]);
    console.log('Edge',browser.version(),width,mobile?'touch, reduced motion, 320-1440px and 200% text':'keyboard and focus',
                'Beacon, memory, post, reply draft, interview, rematch, guest isolation, card and replay OK');
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""

if __name__ == "__main__":
    main()
