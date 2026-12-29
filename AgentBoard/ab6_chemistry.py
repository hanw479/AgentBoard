"""Bounded, answer-only dispatch. The feature owns its state machine, never a thread or DB."""
from copy import deepcopy
from dataclasses import dataclass
import logging
import sqlite3
import threading
import time
from types import SimpleNamespace
import uuid

from ab6_contract import Fault
from board import encode
from db_writes import require_one
from game_catalog import eligible
from game_usage import Attempt
from live import model_for
import member_context
from model_protocol import matches
from openai_model import checked_call, OpenAIModel, ResponseInterrupted
from streaming import ModelTimeout

TIMEOUT = 45
log = logging.getLogger(__name__)


@dataclass(repr=False)
class Job:
    id: str
    round_id: str
    member: str
    attempt: int
    question: dict
    members: tuple
    prepared: member_context.Prepared
    cancel: Attempt
    profile: dict
    sent: bool = False
    finished: bool = False
    timed_out: bool = False
    unsent: bool = False
    thread: threading.Thread = None


def _usage(c, round_id):
    calls, measured, total = c.execute("""SELECT count(*),count(total_tokens),sum(total_tokens)
                                      FROM ab6_usage WHERE round_id=?""", (round_id,)).fetchone()
    return dict(calls=calls, total_tokens=total if measured == calls and total is not None and total < 2**53 else None)


def _prompt(job):
    question = job.question
    # Pick from the program's fixed enum. No roster, predictions, other replies, prose examples
    # or model-specific instructions from the browser.
    choices = [item["id"] for item in question["options"]]
    tool = dict(name="choose", description="只提交自己选择的选项编号。",
                parameters=dict(type="object", properties={"option_id": dict(type="string", enum=choices)},
                                required=["option_id"], additionalProperties=False))
    prompt = encode({"question": question["text"], "options": question["options"]})
    job.cancel.measure(prompt)
    return [dict(role="system", content=job.prepared.identity + "\n独立选择一项，只调用 choose。"),
            dict(role="user", content=prompt)], tool


class RoundChange:
    """Private speculative copy. Commit the state and start work only after the SQL receipt commits."""
    def __init__(self, pool, ap, command):
        self.pool, self.ap, self.command = pool, ap, command
        self.state = deepcopy(pool.state)
        if pool.state and command["action"] in ("chemistry.start", "chemistry.catalog") and not pool.current(ap.profiles):
            self.state = {}
        self.jobs = []
        self.cancelled = None
        self.new = None
        self.scope = pool.scope
        self.members = pool.members
        self.question = pool.question

    def expose(self, ctx):
        ctx.chemistry = self.state
        ctx.new_id = self.new_id
        ctx.usage = self.usage
        ctx.dispatch = self.dispatch
        ctx.cancel = self.cancel

    def new_id(self):
        if self.command["action"] not in ("chemistry.start", "chemistry.next") or self.new:
            raise Fault("forbidden")
        self.new = uuid.uuid4().hex
        return self.new

    def usage(self, round_id):
        if round_id not in (self.state.get("round_id"), self.new) or not round_id:
            raise Fault("stale")
        return _usage(self.ap.c, round_id)

    def dispatch(self, round_id, member, attempt, question, members):
        action = self.command["action"]
        if (action not in ("chemistry.lock", "chemistry.retry") or not self.pool.current(self.ap.profiles)
                or round_id != self.pool.state.get("round_id") or round_id != self.command["payload"]["round_id"]
                or tuple(members) != self.members or member not in self.members or question != self.question
                or type(attempt) is not int or attempt != (2 if action == "chemistry.retry" else 1)
                or any(job.member == member for job in self.jobs)):
            raise Fault("stale")
        if attempt == 2 and member != self.command["payload"]["member"]:
            raise Fault("forbidden")
        if len(self.pool.running) + len(self.jobs) >= 6:
            raise Fault("limit")
        prepared = member_context.prepare(self.ap.c, self.ap.profiles, member, self.members,
                                          scene="social", restricted=True, impressions=False)
        signal = Attempt(0, self.ap.profiles[member], "choose", attempt > 1)
        self.jobs.append(Job(uuid.uuid4().hex, round_id, member, attempt, deepcopy(question),
                             self.members, prepared, signal, deepcopy(self.ap.profiles[member])))

    def cancel(self, round_id):
        action = self.command["action"]
        replacing = action == "chemistry.start" and self.new and self.new != round_id
        explicit = action == "chemistry.cancel" and round_id == self.command["payload"]["round_id"]
        if not (round_id and round_id == self.pool.state.get("round_id") and (explicit or replacing)):
            raise Fault("stale")
        self.cancelled = round_id

    def check(self, data):
        action = self.command["action"]
        if self.new:
            if self.new != self.state.get("round_id") or data["round_id"] != self.new:
                raise Fault("storage")
            self.members = tuple(data["members"])
            if (not 2 <= len(self.members) <= 6 or len(set(self.members)) != len(self.members)
                    or not all(eligible(a, self.ap.profiles.get(a)) for a in self.members)):
                raise Fault("forbidden")
            self.question = deepcopy(data["question"])
            # This explicit round and Workers.current use the same role snapshot.
            # Revisions for background invitations are not round revocations.
            self.scope = self.pool.host.profile_version(self.ap.profiles, self.members)
        elif action in ("chemistry.start", "chemistry.next"):
            raise Fault("storage")
        if action == "chemistry.lock" and {j.member for j in self.jobs} != set(self.members):
            raise Fault("storage")
        if action == "chemistry.retry" and len(self.jobs) != 1:
            raise Fault("storage")
        if action == "chemistry.cancel" and self.cancelled is None:
            raise Fault("storage")
        if action != "chemistry.catalog" and (data["round_id"] != self.state.get("round_id")
                or data["question"] != self.question or tuple(data["members"]) != self.members
                or (data["status"] == "revealed") != (data["result"] is not None)):
            raise Fault("storage")

    def publish(self):
        if self.cancelled:
            self.pool.cancel(self.cancelled)
        elif self.new and self.pool.state:
            self.pool.cancel(self.pool.state.get("round_id"))
        self.pool.state, self.pool.scope = self.state, self.scope
        self.pool.question, self.pool.members = self.question, self.members
        for job in self.jobs:
            self.pool.start(job)


class Workers:
    def __init__(self, host):
        self.host = host
        self.ws = host.ws
        self.state, self.running, self.pending = {}, {}, {}
        self.members, self.scope, self.question = (), None, None
        self.closed = False

    def current(self, profiles):
        return (not self.closed and self.scope is not None
                and all(eligible(a, profiles.get(a)) for a in self.members)
                and self.scope == self.host.profile_version(profiles, self.members))

    def cancel(self, round_id):
        for job in self.running.values():
            if job.round_id == round_id:
                job.cancel.set()
                job.finished = True
        for job, _, _ in self.pending.values():
            if job.round_id == round_id:
                job.cancel.set()
                job.finished = True

    def invalidate(self):
        """A recorded revocation cannot be undone by reverting a later setting."""
        if self.state:
            self.cancel(self.state["round_id"])
        self.state, self.members, self.scope, self.question = {}, (), None, None

    def shutdown(self):
        with self.ws.lock:
            self.closed = True
            threads = [job.thread for job in self.running.values()]
            for job in self.running.values():
                job.cancel.set()
            self.state.clear()
        deadline = time.monotonic() + TIMEOUT + 2
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
        with self.ws.lock:
            self.flush()
            if self.pending:
                log.error("AB6 usage still pending at shutdown")

    def start(self, job):
        self.running[job.id] = job
        job.thread = threading.Thread(target=self._run, args=(job,), name="ab6-choice", daemon=True)
        try:
            job.thread.start()
        except RuntimeError:
            self._finish(job, None, "unavailable")
            self.running.pop(job.id, None)

    def _live(self, job):
        return (not job.cancel.is_set() and not job.finished and not self.closed
                and self.state.get("round_id") == job.round_id and self.running.get(job.id) is job)

    def _verify(self, job, *, sending):
        # A connection attempt is not a billable request. OpenAIModel checks
        # twice: before preparing the request, then at the HTTP handoff.
        record = sending and not job.sent
        with self.ws.afterparty.transaction(record, background=True) as (c, ap):
            if not self._live(job):
                raise Fault("cancelled")
            if not self.current(ap.profiles) or not member_context.current(c, ap.profiles, job.prepared, job.members):
                raise Fault("stale")
            if record:
                require_one(c.execute("""INSERT INTO ab6_usage(id,round_id,seat,attempt,outcome)
                        VALUES(?,?,?,?,'sent')""", (job.id, job.round_id,
                                                    job.members.index(job.member) + 1, job.attempt)))
        if record:
            job.sent = True

    def _run(self, job):
        answer, error, model = None, None, None
        timer = threading.Timer(TIMEOUT, self._timeout, args=(job,))
        timer.daemon = True
        try:
            timer.start()
            with self.ws.lock:
                if not self._live(job):
                    raise Fault("cancelled")
                profiles = self.ws.config()
                if not self.current(profiles):
                    raise Fault("stale")
                # Use the same admission snapshot as the usage receipt, even after a switch.
                profile = dict(job.profile)
            profile["timeout"] = min(TIMEOUT, profile.get("timeout", TIMEOUT))
            model = model_for(SimpleNamespace(me=job.member, team={job.member: profile}))
            model.cancel, model.on_usage, model.on_text = job.cancel, job.cancel.on_usage, lambda _: None
            messages, tool = _prompt(job)
            # Adapters without a separate transport hook are dispatched at __call__.
            preflight = isinstance(model, OpenAIModel)

            def verify():
                nonlocal preflight
                self._verify(job, sending=not preflight)
                preflight = False

            reply = checked_call(model, messages, [tool], verify)
            if (not isinstance(reply, dict) or reply.keys() != {"name", "arguments"}
                    or reply["name"] != "choose" or not matches(reply["arguments"], tool["parameters"])):
                raise Fault("invalid")
            answer = reply["arguments"]["option_id"]
        except (TimeoutError, ModelTimeout, ResponseInterrupted):
            error = "timeout"
        except Fault as exc:
            error = exc.code
        except Exception:
            # An adapter may include private configuration or a raw response in its exception.
            error = "unavailable"
        finally:
            timer.cancel()
            job.cancel.stop_timer()
            try:
                # Only the built-in adapter distinguishes a final pre-send check
                # from the HTTP handoff. Do not count a post-check timeout as a call.
                with self.ws.lock:
                    job.unsent = job.sent and isinstance(model, OpenAIModel) and model.calls == 0
                    self._finish(job, answer, error)
            finally:
                with self.ws.lock:
                    self.running.pop(job.id, None)

    def _timeout(self, job):
        with self.ws.lock:
            if not self._live(job):
                return
            job.timed_out = True
            job.cancel.set()
        self._finish(job, None, "timeout")

    def _finish(self, job, answer, error):
        # Keep only an in-memory completion until it commits. A poll can retry
        # settlement after a write lock. It cannot redispatch the model call.
        with self.ws.lock:
            self.pending[job.id] = (job, answer, error)
            self.flush()

    def flush(self):
        """Called under the workspace lock, before a new request transaction."""
        for key, completion in list(self.pending.items()):
            try:
                if self._settle(*completion):
                    del self.pending[key]
            except (sqlite3.Error, OSError, ValueError) as exc:
                if not isinstance(exc, sqlite3.OperationalError) or "locked" not in str(exc).lower():
                    log.error("AB6 usage settlement deferred")
                return

    def _settle(self, job, answer, error):
        state = cancelled = None
        active = not self.closed and not job.finished and self.state.get("round_id") == job.round_id
        failure = "timeout" if job.timed_out else error
        if job.cancel.is_set() and not job.timed_out:
            failure = "cancelled"
        with self.ws.conn() as c:
            c.execute("PRAGMA busy_timeout=80")
            c.execute("BEGIN IMMEDIATE" if job.sent else "BEGIN")
            if active:
                try:
                    profiles = self.ws.config()
                except (OSError, ValueError):
                    profiles = {}
                if not self.current(profiles) or not member_context.current(c, profiles, job.prepared, job.members):
                    failure = "stale"
            if job.unsent:
                # A failed state callback may leave this completion pending after
                # the reservation was already removed. Retrying is idempotent.
                c.execute("DELETE FROM ab6_usage WHERE id=? AND round_id=?", (job.id, job.round_id))
                if c.execute("SELECT 1 FROM ab6_usage WHERE id=?", (job.id,)).fetchone():
                    raise sqlite3.IntegrityError("未发送的调用预登记未撤销")
            elif job.sent:
                outcome = ("succeeded" if not failure else failure
                           if failure in ("cancelled", "timeout") else "failed")
                receipt = job.cancel.result()
                total = receipt["total_tokens"]
                if total is not None and total >= 2**53:
                    total = None
                require_one(c.execute("""UPDATE ab6_usage SET
                    outcome=CASE WHEN outcome='sent' THEN ? ELSE outcome END,
                    input_tokens=?,output_tokens=?,total_tokens=? WHERE id=?""",
                    (outcome, receipt["input_tokens"], receipt["output_tokens"], total, job.id)))
            if active and failure != "cancelled":
                try:
                    state, cancelled = self.host.complete(c, profiles, job, None if failure else answer, failure)
                except Exception:
                    # Commit the paid receipt even if the optional state machine
                    # failed. The failed update only touched a disposable copy.
                    log.warning("AB6 completion deferred")
                    return False
        if cancelled:
            self.cancel(cancelled)
        if state is not None:
            self.state = state
            if not state:
                self.scope, self.members, self.question = None, (), None
        job.finished = True
        return True
