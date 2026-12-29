"""Durable request identities and atomic write receipts for private conversations."""
from dataclasses import dataclass
import hashlib
import json
import model_access
import re
import sqlite3
import threading
import uuid

from board import Board, clean, encode, number, rows
from db_writes import require_one
from openai_model import checked_call
from runtime import run_turn


SCHEMA = """
CREATE TABLE IF NOT EXISTS private_turns(
 message INTEGER PRIMARY KEY REFERENCES messages(id),
 agent TEXT NOT NULL, chat INTEGER NOT NULL REFERENCES conversations(id),
 request_id TEXT NOT NULL, new_chat INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL CHECK(status IN ('running','completed','interrupted','failed')),
 attempt INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 0,
 UNIQUE(agent,request_id)
);
CREATE INDEX IF NOT EXISTS private_changes ON private_turns(agent,chat,version);
CREATE UNIQUE INDEX IF NOT EXISTS private_running ON private_turns(agent) WHERE status='running';
CREATE TABLE IF NOT EXISTS private_operations(
 message INTEGER NOT NULL REFERENCES private_turns(message),
 op_id INTEGER NOT NULL, step INTEGER NOT NULL, name TEXT NOT NULL,
 object_id INTEGER NOT NULL, signature TEXT NOT NULL, result TEXT NOT NULL,
 PRIMARY KEY(message,op_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS private_note_ids(
 id INTEGER PRIMARY KEY, agent TEXT NOT NULL, key TEXT NOT NULL,
 UNIQUE(agent,key), FOREIGN KEY(agent,key) REFERENCES notes(agent,key)
);
"""


def initialize(c):
    c.executescript(SCHEMA)
    if "reply_to" not in {r[1] for r in c.execute("PRAGMA table_info(messages)")}:
        c.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER REFERENCES messages(id)")
    # A visible change may affect an older user message even when no new reply exists.
    for suffix, event in (("insert", "INSERT"), ("update", "UPDATE OF status")):
        c.execute(f"""CREATE TRIGGER IF NOT EXISTS private_version_{suffix}
                      AFTER {event} ON private_turns BEGIN
                        UPDATE private_turns SET version=(
                            SELECT max(version)+1 FROM private_turns
                            WHERE agent=NEW.agent AND chat=NEW.chat
                        ) WHERE message=NEW.message;
                      END""")
    c.execute("UPDATE private_turns SET status='interrupted' WHERE status='running'")


_OP_COLUMNS = """o.op_id,o.step,CAST(o.name AS BLOB) AS name,o.object_id,
                  CAST(o.signature AS BLOB) AS signature,CAST(o.result AS BLOB) AS result"""


def annotate(c, agent, chat, items):
    """Attach only public receipt fields to authorized, visible user messages."""
    visible = {}
    for item in items:
        item.pop("turn", None)
        if item.get("reply_to") is None:
            item.pop("reply_to", None)
        if item.get("role") == "user" and item.get("chat", chat) == chat:
            visible[item["id"]] = item
    ids = list(visible)
    for start in range(0, len(ids), 500):
        batch = ids[start:start+500]
        marks = ",".join("?" for _ in batch)
        # The INTEGER PRIMARY KEY is still usable with NOT INDEXED. Otherwise SQLite
        # can choose private_changes and scan every turn in this chat for each page.
        for row in c.execute(f"""SELECT t.message,t.request_id,t.status,t.attempt,
                                   {_OP_COLUMNS}
            FROM private_turns AS t NOT INDEXED
            JOIN conversations a ON a.id=t.chat AND a.agent=t.agent
            JOIN messages m ON m.id=t.message AND m.chat=t.chat AND m.role='user'
            LEFT JOIN private_operations o ON o.message=t.message
            WHERE t.agent=? AND t.chat=? AND t.message IN ({marks})
            ORDER BY t.message,o.op_id""", (agent, chat, *batch)):
            turn = visible[row["message"]].setdefault("turn", {
                "id": row["request_id"], "status": row["status"], "attempt": row["attempt"], "operations": []})
            if row["op_id"] is not None and turn["status"] != "damaged":
                prior = turn["operations"]
                try:
                    name, _, result = _decode_op(row, len(prior)+1, prior[-1]["step"] if prior else 0)
                    if ((name == "finish" and turn["status"] != "completed")
                            or (prior and prior[-1]["name"] == "finish")):
                        raise ValueError
                except ValueError:
                    turn.update(status="damaged", operations=[])
                    continue
                op = {"id": row["op_id"], "step": row["step"], "name": name,
                      "object_id": row["object_id"], "status": "committed"}
                if op["name"] != "post" and "post" in result:
                    op["post_id"] = result["post"]
                if "rev" in result:
                    op["rev"] = result["rev"]
                if op["name"] == "finish":
                    op["message_id"] = result.get("message")
                turn["operations"].append(op)


def valid_request_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", value))


_RECEIPT_FIELDS = {
    "create": {"task", "post"}, "claim": {"task", "post"}, "resolve": {"post", "status"},
    "post": {"post"}, "ack": {"ack"}, "remember": {"rev"}, "write_card": {"rev"},
    "forget": {"deleted", "rev"}, "checkpoint": {"rev"}, "finish": {"message", "rev"},
}


def valid_receipt(name, signature, result):
    if not isinstance(result, dict) or _RECEIPT_FIELDS.get(name) != result.keys():
        return False
    if name == "finish":
        if signature != "":
            return False
    elif not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        return False
    for key, value in result.items():
        if key == "deleted":
            if value is not True:
                return False
        elif key == "status":
            if value not in ("open", "done"):
                return False
        elif type(value) is not int or not 0 < value < 2**63:
            return False
    return True


def _decode_op(row, expected, last_step):
    try:
        name = row["name"].decode("utf8")
        signature = row["signature"].decode("utf8")
        result = json.loads(row["result"].decode("utf8"))
        target = row["object_id"]
        field = {"create": "task", "claim": "task", "post": "post", "ack": "ack",
                 "finish": "rev", "checkpoint": "rev"}.get(name)
        if (type(row["op_id"]) is not int or row["op_id"] != expected
                or type(row["step"]) is not int or row["step"] <= last_step
                or type(target) is not int or target <= 0
                or not valid_receipt(name, signature, result)
                or (field and result[field] != target)):
            raise ValueError
        return name, signature, result
    except (AttributeError, RecursionError, TypeError, ValueError):
        raise ValueError("历史回执不完整，停止继续请求") from None


def _ongoing(c, message):
    step = 0
    query = f"SELECT {_OP_COLUMNS} FROM private_operations o WHERE message=? ORDER BY op_id"
    for index, row in enumerate(c.execute(query, (message,)), 1):
        name, signature, result = _decode_op(row, index, step)
        if name == "finish":
            raise ValueError("历史回执不完整，停止继续请求")
        step = row["step"]
        yield dict(id=index, step=step, name=name, object_id=row["object_id"], result=result), signature


def _request_id(value, resume):
    if value is None and not resume:
        return uuid.uuid4().hex
    if not valid_request_id(value):
        raise ValueError("请求编号无效")
    return value


def _insert(c, sql, params):
    cursor = c.execute(sql, params)
    if cursor.rowcount != 1:
        raise sqlite3.IntegrityError("私聊写入未生效")
    return cursor.lastrowid


@dataclass(frozen=True)
class _Attempt:
    """Original identity from the send transaction, kept off the public running state."""
    message: int
    agent: str
    chat: int
    request_id: str
    attempt: int
    text: str

    def matches(self, c, status="running"):
        return c.execute("""SELECT 1 FROM private_turns t
            JOIN conversations a ON a.id=t.chat AND a.agent=t.agent
            JOIN messages m ON m.id=t.message AND m.chat=t.chat AND m.role='user'
            WHERE t.message=? AND t.agent=? AND t.chat=? AND t.request_id=?
                  AND t.attempt=? AND m.body=? AND t.status=?""",
            (self.message, self.agent, self.chat, self.request_id, self.attempt, self.text,
             status)).fetchone() is not None

    def claim(self, c, status):
        # Both callers hold BEGIN IMMEDIATE through the check and all side effects.
        return self.matches(c) and c.execute(
            "UPDATE private_turns SET status=? WHERE message=?", (status, self.message)
        ).rowcount == 1


def _start(c, agent, chat, text, request_id, resume, busy, expected_attempt=None):
    c.execute("BEGIN IMMEDIATE")
    prior = c.execute("""SELECT t.*,m.body FROM private_turns t
        JOIN conversations a ON a.id=t.chat AND a.agent=t.agent
        JOIN messages m ON m.id=t.message AND m.chat=t.chat AND m.role='user'
        WHERE t.agent=? AND t.request_id=?""", (agent, request_id)).fetchone()
    if prior:
        matches = chat == prior["chat"] or (chat == 0 and prior["new_chat"] and not resume)
        if not matches or (text is not None and text != prior["body"]):
            raise ValueError("请求编号与原会话或消息不符")
        if resume and expected_attempt is not None:
            if expected_attempt > prior["attempt"]:
                raise ValueError("继续请求的次数无效，请重新读取会话")
            if expected_attempt < prior["attempt"]:
                return prior["chat"], None
        if not resume or prior["status"] in ("running", "completed"):
            return prior["chat"], None
    elif resume:
        raise ValueError("未找到可继续的原请求")
    if busy or c.execute("SELECT 1 FROM private_turns WHERE agent=? AND status='running'",
                         (agent,)).fetchone():
        raise ValueError("该成员正在回复，请稍后再发")
    new_chat = not chat
    if new_chat:
        chat = _insert(c, "INSERT INTO conversations(agent,title) VALUES(?,?)",
                       (agent, text.splitlines()[0][:40]))
    elif not c.execute("UPDATE conversations SET updated=CURRENT_TIMESTAMP "
                       "WHERE id=? AND agent=?", (chat, agent)).rowcount:
        raise ValueError("会话不属于此成员")
    if prior:
        message, text, attempt = prior["message"], prior["body"], prior["attempt"]+1
        # Reject corrupt history before incrementing the attempt or launching a worker.
        for _ in _ongoing(c, message):
            pass
        require_one(c.execute("UPDATE private_turns SET status='running',attempt=? WHERE message=?",
                              (attempt, message)))
    else:
        message = _insert(c, "INSERT INTO messages(chat,role,body) VALUES(?,'user',?)",
                          (chat, text))
        attempt = 1
        _insert(c, """INSERT INTO private_turns(message,agent,chat,request_id,new_chat,status)
                      VALUES(?,?,?,?,?,'running')""", (message, agent, chat, request_id, new_chat))
    history = rows(c.execute("""SELECT id,role,reply_to,substr(body,1,600) AS content FROM messages
        WHERE chat=? AND id<? AND role IN ('user','assistant') ORDER BY id DESC LIMIT 6""",
                             (chat, message)))[::-1]
    return chat, (_Attempt(message, agent, chat, request_id, attempt, text), history)


def send(ws, agent, chat, text, request_id=None, *, resume=False, expected_attempt=None):
    if type(resume) is not bool or not isinstance(agent, str):
        raise ValueError("无效的私聊请求")
    if expected_attempt is not None:
        if not resume:
            raise ValueError("仅继续原请求时可指定尝试次数")
        number(expected_attempt)
    number(chat, 1 if resume else 0)
    request_id = _request_id(request_id, resume)
    text = None if resume and text in (None, "") else clean(text, 4000)
    with ws.lock:
        flush_failure(ws, agent)
        board = Board(ws.db, agent, ws.profiles)
        if model_access.unavailable(board.team[agent]):
            raise ValueError("该角色暂时不可用，请检查角色设置")
        with ws.conn() as c:
            chat, work = _start(c, agent, chat, text, request_id, resume, agent in ws.running,
                                expected_attempt)
        response = {"chat": chat, "request_id": request_id}
        if work is None:
            return response
        turn, history = work
        board._private_attempt = turn
        ws.running[agent] = {"chat": chat, "step": 0, "attempt": turn.attempt}
        try:
            threading.Thread(target=ws.reply, args=(board, chat, turn.text, history, request_id),
                             daemon=True).start()
        except (RuntimeError, OSError):
            ws.running.pop(agent, None)
            _fail(ws, board, turn)
        return response


def flush_failure(ws, agent):
    """Retry only our exact interrupted attempt, never another process's live turn."""
    turn = ws.pending_failures.get(agent)
    if not turn:
        return
    try:
        with ws.conn() as c:
            # The UI holds ws.lock here. Do not hold every guest for a busy writer.
            c.execute("PRAGMA busy_timeout=0")
            c.execute("BEGIN IMMEDIATE")
            changed = turn.claim(c, "failed")
            if not changed and turn.matches(c):
                return  # An ignored UPDATE must be retried, too.
    except sqlite3.Error:
        return
    ws.pending_failures.pop(agent, None)
    if not changed:
        return
    # Failure to append a historical notice must not roll back the failed state.
    try:
        with ws.conn() as c:
            c.execute("PRAGMA busy_timeout=0")
            c.execute("BEGIN IMMEDIATE")
            if turn.matches(c, "failed"):
                notice = (f"第 {turn.attempt} 次尝试中断，已提交的操作会保留。"
                          "最新状态见原提问下方的回执。")
                _insert(c, "INSERT INTO messages(chat,role,body,reply_to) VALUES(?,'error',?,?)",
                        (turn.chat, notice, turn.message))
    except sqlite3.Error:
        pass


def _fail(ws, board, turn):
    if board.me == turn.agent:
        ws.pending_failures[turn.agent] = turn
        flush_failure(ws, turn.agent)


def _object_id(c, agent, name, args, result):
    if name in ("create", "claim"):
        return result["task"]
    if name == "resolve":
        return args["task"]
    if name in ("post", "ack"):
        return result[name]
    if name in ("remember", "write_card", "forget"):
        # Replacing a note changes its rowid. The stable identity survives edits and
        # tombstones, and its mapping is committed together with the first receipt.
        identity = (agent, args["key"].strip())
        row = c.execute("SELECT id FROM private_note_ids WHERE agent=? AND key=?", identity).fetchone()
        return row[0] if row else _insert(c, "INSERT INTO private_note_ids(agent,key) VALUES(?,?)",
                                           identity)
    return result["rev"]  # explicit checkpoint or finish


class _Journal:
    """Only the host selects the turn. Model-visible operation IDs are local to it."""
    def __init__(self, ws, board, turn):
        self.ws, self.board, self.turn = ws, board, turn
        self.memory = ()
        self.operations, self.signatures = [], []
        with board.db() as c:
            if not turn.matches(c):
                raise RuntimeError("私聊轮次已变更")
            for op, signature in _ongoing(c, turn.message):
                self.operations.append(op)
                self.signatures.append(signature)
        self.prior = len(self.operations)

    def _check_card(self):
        if not model_access.same_member(self.board.team[self.turn.agent], self.ws.config().get(self.turn.agent)):
            raise RuntimeError("角色卡或权限已变更，请继续本轮对话")

    def before_dispatch(self):
        with self.ws.lock, self.board.db() as c:
            self._check_card()
            if not self.turn.matches(c):
                raise RuntimeError("私聊轮次已变更")
            self.board.check_decision_memory(c, self.memory)

    def _claim(self, c, status, memory):
        # Fence off old workers after restart/resume, before touching any board data.
        self._check_card()
        if self.board.me != self.turn.agent or not self.turn.claim(c, status):
            raise RuntimeError("私聊轮次已变更")
        self.board.check_decision_memory(c, memory)

    def _record(self, c, name, step, args, signature, result):
        op_id = len(self.operations)+1
        object_id = _object_id(c, self.board.me, name, args, result)
        # Note titles are user text. Keep only stable object numbers and revisions here.
        safe = {k: v for k, v in result.items() if k != "key"}
        _insert(c, """INSERT INTO private_operations(message,op_id,step,name,object_id,signature,result)
                      VALUES(?,?,?,?,?,?,?)""",
                (self.turn.message, op_id, step, name, object_id, signature, encode(safe)))
        return {"id": op_id, "step": step, "name": name, "object_id": object_id, "result": safe}

    def write(self, name, args, step, memory):
        args = dict(args)
        op_id = args.pop("operation_id", None)
        signature = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
        next_id = len(self.operations)+1
        if op_id is None:
            # Older adapters don't send IDs. Only replay writes committed before this
            # attempt; two intentional identical calls in a fresh turn remain distinct.
            matches = [i+1 for i, old in enumerate(self.signatures[:self.prior]) if old == signature]
            if len(matches) > 1:
                raise ValueError("已有多条相同操作，请指定要核对的原操作编号")
            if matches:
                op_id = matches[0]
            elif any(op["name"] == name for op in self.operations[:self.prior]):
                raise ValueError("继续本轮时，请用原操作编号核对回执；新操作请传 next_operation_id")
            else:
                op_id = next_id
        if number(op_id) > next_id:
            raise ValueError("操作编号无效，请核对本轮回执")
        if op_id != next_id:
            if signature != self.signatures[op_id-1]:
                raise ValueError("操作编号与已提交的操作不符")
            result = self.operations[op_id-1]["result"].copy()
            if name in ("remember", "write_card"):
                result["key"] = args["key"].strip()
            return result
        with self.ws.lock, self.board.atomic() as c:
            self._claim(c, "running", memory)
            result = getattr(self.board, name)(**args)
            op = self._record(c, name, step, args, signature, result)
        self.operations.append(op)
        self.signatures.append(signature)
        return result

    def finish(self, answer, args, rev, step, memory):
        with self.ws.lock, self.board.atomic() as c:
            self._claim(c, "completed", memory)
            result = self.board.checkpoint(args["progress"], args["next_step"], rev)
            result["message"] = _insert(c, """INSERT INTO messages(chat,role,body,reply_to)
                VALUES(?,'assistant',?,?)""", (self.turn.chat, answer, self.turn.message))
            self._record(c, "finish", step, args, "", result)


def reply(ws, board, chat, text, history, request_id, model_factory):
    agent = board.me
    key = ("chat", chat, agent)
    with ws.lock:
        running = ws.running[agent]
        turn = board._private_attempt
    try:
        if (agent, chat, request_id, text, running["attempt"]) != (
                turn.agent, turn.chat, turn.request_id, turn.text, turn.attempt):
            return
        journal = _Journal(ws, board, turn)
        model = model_factory(board)

        def decide(messages, tools):
            nonlocal running
            records = json.loads(messages[1]["content"])["snapshot"].get("shared_history", ())
            with ws.lock:
                ws.preview(key, None)
                running = {**running, "step": running["step"]+1}
                ws.running[agent] = running
            current = running

            def publish(fragment):
                with ws.lock:
                    if ws.running.get(agent) is current:
                        ws.preview(key, {"author": agent, "id": current["step"], "text": fragment}, records)

            model.on_text = publish
            return checked_call(model, messages, tools, journal.before_dispatch)

        run_turn(board, text, decide, board.team[agent].get("steps", 8),
                 history=history, journal=journal)
    except Exception:
        with ws.lock:
            _fail(ws, board, turn)
    finally:
        with ws.lock:
            if ws.running.get(agent) is running:
                ws.running.pop(agent, None)
                ws.preview(key, None)
