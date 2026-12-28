"""Campaign commands and cancellable runs. Never acquires the chat/table workspace lock."""
from dataclasses import dataclass, field
import os
import sqlite3
import threading
import time
import uuid

from board import clean, number
from game_registry import campaign_spec
from game_usage import Attempt
from lore_context import ContextBudgetError
import classic_lore
import lore_shelf
import trpg
import trpg_lore
from trpg_store import Archive
from trpg_model import ModelTimeout, ModelUnavailable


class Signal(threading.Event):
    """Reuse the table adapter's numerical receipt rules without writing to the board."""
    attempt = None

    def begin_call(self, profile, task, prompt):
        self.attempt = Attempt(0, profile, task, False)
        self.attempt.measure(prompt)
        return self.attempt.on_usage


@dataclass
class Run:
    action: str
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancel: Signal = field(default_factory=Signal)
    worker: threading.Thread = None


class Campaigns:
    book_limit = lore_shelf.MAX_BYTES

    def __init__(self, db, config, *, standalone=False):
        self.archive = Archive(db)
        self.shelf = lore_shelf.Shelf(self.archive.folder)
        self.config = config
        self.standalone = standalone
        self.lock = threading.RLock()
        self.jobs = {}
        self.errors = {}
        self.demo_delay = .45
        self.closed = False

    def _team(self):
        try:
            team = self.config()
            if isinstance(team, dict):
                return {k: v for k, v in team.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass
        return {}

    def state(self, key="", reveal=False):
        if not key:
            recovery, incompatible = [], []
            archives, damaged = self.archive.index(recovery=recovery, incompatible=incompatible)
            try:
                import pf_world
                pf = pf_world.overview()
            except (ValueError, OSError, sqlite3.Error):
                pf = {"unavailable": True}
            with self.lock:
                running = set(self.jobs)
            for item in archives:
                item["running"] = item["id"] in running or self.archive.busy(item["id"])
            return dict(archives=archives, damaged=damaged, recovery=recovery, standalone=self.standalone,
                        game=campaign_spec("trpg").public(), agents=trpg.agents(self._team()), skills=trpg.SKILLS,
                        worldbooks=trpg_lore.catalog(), pf=pf, incompatible=len(incompatible),
                        book_shelf=dict(max_selected=lore_shelf.MAX_SELECTED, max_bytes=self.book_limit),
                        classic=dict(worldbook_version=classic_lore.EDITION,
                                     local_lore=bool(os.environ.get(classic_lore.ENV))),
                        stories=[{k: s[k] for k in ("id", "theme", "title", "premise")} for s in trpg.STORIES])
        with self.lock, self.archive.open(key) as db:
            rev, updated, campaign = self.archive.read(db)
            job = self.jobs.get(key)
            error_rev, error = self.errors.get(key, (None, ""))
            return dict(id=key, rev=rev, updated=updated, game=trpg.view(campaign, reveal),
                        usage=self.archive.usage(db),
                        checkpoints=self.archive.checkpoints(db), job=job.token if job else "",
                        running=job.action if job else "", stopping=bool(job and job.cancel.is_set()),
                        external=not job and self.archive.busy(key),
                        error=error if error_rev == rev else "")

    def upload_book(self, raw):
        if self.closed:
            raise ValueError("服务正在关闭")
        return self.shelf.upload(raw)

    def change(self, data):
        action = data.get("action")
        if isinstance(action, str) and action.startswith("book_"):
            if self.closed:
                raise ValueError("服务正在关闭")
            return self.shelf.command(data)
        if action == "preview_build":
            if self.closed or set(data) != {"action", "build"}:
                raise ValueError("无效的构筑预览请求")
            import pf_engine
            import pf_world
            return pf_engine.preview(data["build"], pf_world.rules())
        if action == "create":
            if self.closed:
                raise ValueError("服务正在关闭")
            team = self._team() if data.get("mode") == "ai" else {}
            if "worldbooks" in data:
                options = data.copy()
                binding = self.shelf.select(options.pop("worldbooks"))
                draft = trpg.create(options, team, shelf=binding)
            else:
                draft = trpg.create(data, team)
            with self.lock:
                if self.closed:
                    raise ValueError("服务正在关闭")
                return {"id": self.archive.create(draft)}
        key = data.get("id")
        self.archive.path(key)
        if action in ("lookup_rule", "lookup_lore"):
            allowed = {"action", "id", "query"}
            if action == "lookup_rule":
                allowed.update({"kind", "reference", "filters"})
            if self.closed or set(data) - allowed:
                raise ValueError("无效的规则查询")
            with self.archive.open(key) as db:
                _, _, current = self.archive.read(db)
            if current["version"] == classic_lore.VERSION and action == "lookup_lore":
                return classic_lore.browse(current, data.get("query"))
            if current.get("ruleset_id") != "pf2e" or type(data.get("reference", False)) is not bool:
                raise ValueError("此战役不支持该规则查询")
            import pf_world
            if action == "lookup_lore":
                return pf_world.browse(current, data.get("query"))
            return pf_world.lookup(current, data.get("query"), data.get("kind"),
                                   reference=data.get("reference", False), filters=data.get("filters"))
        with self.lock:
            if self.closed:
                raise ValueError("服务正在关闭")
            job = self.jobs.get(key)
            if action == "pause":
                if not job or data.get("job") != job.token:
                    raise ValueError("本次推进已停止，请刷新进度")
                job.cancel.set()
                return {"id": key}
            if job:
                raise ValueError("战役正在推进，请先暂停")
            if action not in ("run", "step", "prepare", "act", "mark", "fork", "recover"):
                raise ValueError("无效的战役操作")
            lease = self.archive.claim(key)
            try:
                if action == "recover":
                    return {"id": self.archive.recover(key, data.get("checkpoint"), data.get("rev"))}
                return self._change(key, action, data, lease)
            except sqlite3.OperationalError:
                raise ValueError("存档正被其他实例使用或暂时无法写入，请稍后再试") from None
            finally:
                if key not in self.jobs:
                    lease.close()

    def _change(self, key, action, data, lease):
        rev = number(data.get("rev"))
        with self.archive.open(key, write=True) as db:
            _, _, c = self.archive.read(db, rev)
            task, _ = trpg.stage(c)
            is_pf = c.get("ruleset_id") == "pf2e"
            if is_pf:
                allowed = {"mark": {"label"}, "fork": {"checkpoint"}, "act": {"choice", "request_id"}}
                if set(data) - {"id", "action", "rev", "job"} - allowed.get(action, set()):
                    raise ValueError("请使用当前战役提供的行动，规则与数值不能通过指令修改")
            if action == "mark":
                label = clean(data.get("label"), 36)
                label.encode("utf-8")
                if is_pf and "shelf" in c["pin"]:
                    import pf_campaign
                    pf_campaign.guard_label(c, label)
                elif "shelf" in c.get("lore", {}):
                    classic_lore.guard(c, [label])
                self.archive.bookmark(db, label)
                return {"id": key}
            if action == "fork":
                snapshot = self.archive.rewind(db, data.get("checkpoint"))
                upgrade = data.get("dynamic_lore", False)
                if type(upgrade) is not bool or upgrade and snapshot["version"] not in (1, 2):
                    raise ValueError("仅旧版经典存档点可创建动态世界书分支")
                if upgrade:
                    snapshot = classic_lore.initialize(snapshot)
                return {"id": self.archive.branch(snapshot, "分支")}
            if action == "act":
                if is_pf:
                    import pf_campaign
                    team = self._team() if c["mode"] == "ai" and "shelf" in c["pin"] else {}
                    pf_campaign.propose(c, data.get("choice"), data.get("request_id"), team=team)
                else:
                    trpg.propose(c, data.get("text"))
                self.archive.commit(db, rev, c)
                rev += 1
            elif task in ("human", "ended"):
                raise ValueError("等待你行动" if task == "human" else "战役已结局")
            elif action == "prepare" and task not in ("character", "opening"):
                raise ValueError("战役已经开场")
        job = Run(action)
        self.errors.pop(key, None)
        self.jobs[key] = job
        job.worker = threading.Thread(target=self._drive, args=(key, rev, job, lease),
                                      name="campaign-" + key[:8], daemon=True)
        try:
            job.worker.start()
        except RuntimeError:
            self.jobs.pop(key, None)
            if action == "act":
                message = "行动已保存，暂时无法启动主持人。请重试裁定，无需再次提交行动。"
                self.errors[key] = (rev, message)
                raise ValueError(message) from None
            raise ValueError("无法启动推进，请稍后重试") from None
        return {"id": key, "job": job.token}

    def _drive(self, key, rev, job, lease):
        error = ""
        try:
            while not job.cancel.is_set():
                with self.archive.open(key) as db:
                    _, _, c = self.archive.read(db, rev)
                if job.cancel.is_set() or trpg.stage(c)[0] in ("human", "ended"):
                    return
                decision = None
                try:
                    team = self._team() if c["mode"] == "ai" else {}
                    if c.get("ruleset_id") == "pf2e" and trpg.stage(c)[0] == "act":
                        import pf_campaign
                        task = "act"
                        decision = pf_campaign.choose(c, team, job.cancel)
                    elif c["version"] == classic_lore.VERSION:
                        decision = trpg.decide(c, team, job.cancel)
                        task = decision[0]
                    else:
                        task = trpg.advance(c, team, job.cancel)
                finally:
                    if job.cancel.attempt:
                        self.archive.record(key, job.cancel.attempt.result())
                        job.cancel.attempt = None
                # Pause and the commit have one ordering. A late callback can never
                # overwrite a paused campaign or reveal an interrupted GM response.
                with self.lock, self.archive.open(key, write=True) as db:
                    if job.cancel.is_set():
                        return
                    if decision is not None:
                        # The model may take minutes, but no dice are drawn until pause, the
                        # write lock and optimistic revision check are all settled.
                        _, _, c = self.archive.read(db, rev)
                        if c["version"] == classic_lore.VERSION:
                            trpg.accept(c, decision)
                        else:
                            pf_campaign.reserve_choice(c, decision, team=team)
                    done = (job.action == "prepare" and task == "opening"
                            or job.action in ("step", "act") and task != "act"
                            or trpg.stage(c)[0] in ("human", "ended"))
                    self.archive.commit(db, rev, c)
                    db.commit()
                    rev += 1
                    if done:
                        lease.close()
                        del self.jobs[key]
                        return
                if c["mode"] == "demo":
                    job.cancel.wait(self.demo_delay)
        except (sqlite3.Error, OSError):
            error = "存档被占用或读写失败，已暂停。请检查存档后重试。"
        except ModelTimeout:
            error = "模型调用超时，已暂停。已完成的步骤都已保存，可重试当前步骤。"
        except ModelUnavailable:
            error = "本次使用的模型未配置或未启用。请恢复该模型后继续，进度已保留。"
        except ContextBudgetError as exc:
            if "数量上限" in str(exc):
                error = "常驻与延续条目超过本场检索上限，已暂停并保留原进度。请减少常驻条目后另开战役。"
            else:
                error = "上下文预算不足，已暂停。请增加模型容量或精简常驻资料后另开战役，必要规则未被截断。"
        except trpg_lore.VersionConflict:
            error = "规则或世界书版本不符，已暂停。请恢复战役锁定的资料后再试。"
        except ValueError:
            error = "生成内容不符合规则或进度已更新。已保留完成的步骤，可刷新后重试。"
        except Exception:
            # Never forward provider messages, private output or local paths to the browser.
            error = "模型调用未完成，已暂停。请检查模型配置、登录和网络后重试。"
        finally:
            with self.lock:
                if self.jobs.get(key) is job:
                    lease.close()
                    del self.jobs[key]
                    if error and not job.cancel.is_set():
                        self.errors[key] = (rev, error)

    def shutdown(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
            for job in jobs:
                job.cancel.set()
        self.shelf.close()
        until = time.monotonic() + 3
        for job in jobs:
            job.worker.join(max(0, until - time.monotonic()))
