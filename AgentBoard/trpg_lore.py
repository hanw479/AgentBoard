"""Trusted local TRPG content. Never derive a path or a visibility level from a client."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import unicodedata

_ROOT = Path(__file__).with_name("trpg_library")
_SUGGEST = {"flood": ("shan",), "night": ("shan",), "dream": ("xuan",)}
_GM = {"opening", "judge", "ending"}
# NFKC normalizes the fullwidth marks. A period inside a decimal is not a boundary.
_SENTENCE_END = re.compile(r"[。!?;\r\n]+|(?<!\d)\.|\.(?!\d)")


def _read(path, visibility):
    value = json.loads((_ROOT / path).read_text(encoding="utf-8"))
    if value.get("visibility") != visibility:
        raise ValueError("世界书的可见范围不正确")
    return value


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


_INDEX = json.loads((_ROOT / "catalog.json").read_text(encoding="utf-8"))
STORIES = [{k: s[k] for k in ("id", "title", "theme", "premise")} for s in _INDEX]
_ROUNDS = {s["id"]: s["rounds"] for s in _INDEX}
if len(_ROUNDS) != len(_INDEX) or not all(re.fullmatch("[a-z]{1,24}", key) for key in _ROUNDS):
    raise ValueError("世界书编号无效")


def _load_public():
    books = {}
    for key in (*_ROUNDS, "shan", "xuan"):
        doc = _read(f"public/{key}.json", "public")
        if doc["id"] != key:
            raise ValueError("世界书与剧本不一致")
        books[key] = doc
    return books


_PUBLIC = _load_public()


class VersionConflict(ValueError):
    """Keep an unavailable ruleset distinct from a corrupted campaign."""


@lru_cache(maxsize=128)
def classic_fingerprint(story, books, reference):
    """Only newly created classic campaigns pin their selected reference material."""
    keys = ([story] if story in _ROUNDS else []) + list(books)
    source = (story, [_PUBLIC[k] for k in keys], private(story), references() if reference else None)
    return hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def catalog():
    """Only public book names and setup defaults go to the browser."""
    return [dict(id=k, title=v["title"], count=len(v["entries"]) + int(k in _ROUNDS),
                 suggested=list(_SUGGEST.get(k, ())), rounds=_ROUNDS.get(k))
            for k, v in _PUBLIC.items()]


def options(data):
    # The story's own book is implicit. Only public supplements are selectable.
    story = data["story"]
    books = data.get("books", list(_SUGGEST.get(story, ())))
    reference = data.get("reference", False)
    if (not isinstance(books, list) or len(books) > 2
            or any(not isinstance(k, str) or k not in _PUBLIC or k == story for k in books)
            or len(set(books)) != len(books) or type(reference) is not bool):
        raise ValueError("请选择至多两本不同的公开世界书，主剧本已自动携带")
    return dict(books=list(books), reference=reference)


def _keys(c):
    return ([c["story"]] if c["story"] in _ROUNDS else []) + c.get("books", [])


def bound_files(c):
    """Server-selected builtin sources. Never take a filename from a book or a request."""
    for key in _keys(c):
        yield _ROOT / "public" / (key + ".json"), _PUBLIC[key]
    if c["story"] in _ROUNDS:
        yield _ROOT / "private" / (c["story"] + ".json"), private(c["story"])
    if c.get("reference"):
        yield _ROOT / "private" / "references.json", references()


def titles(c):
    return [_PUBLIC[k]["title"] for k in _keys(c)]


def active(c):
    return bool(_keys(c) or c.get("reference"))


@lru_cache(maxsize=8)
def private(story):
    if story not in _ROUNDS:
        return None
    doc = _read(f"private/{story}.json", "gm_only")
    if doc["id"] != story:
        raise ValueError("主持资料与剧本不一致")
    return doc


@lru_cache(maxsize=1)
def references():
    source = _read("private/references.json", "gm_reference")
    return tuple(dict(row, volume=book["title"]) for book in source["books"] for row in book["entries"])


def _texts(c):
    # Only committed public events. Never scan a goal, a secret, a prior match or a model ID.
    if c["history"]:
        return [_normalize(e["text"]) for e in reversed(c["history"][-4:])]
    return [
        _normalize(" ".join(card[k] for k in ("name", "job", "trait", "bond")))
        for card in reversed(c["cards"])] + [_normalize(c["premise"])]


def _rank(texts, entries):
    """Prefer the newest mention, then the longest specific term. Stable ties follow book order."""
    hits = []
    for book, row in entries:
        for age, text in enumerate(texts):
            word = max((k for k in row["keywords"] if _normalize(k) in text), key=len, default="")
            if word:
                hits.append((age, -len(word), book, word, row))
                break
    return sorted(hits, key=lambda h: h[:2])


def public(c):
    if c.get("version") == 4:
        import classic_lore
        return classic_lore.preview(c)["worldbook"]
    entries = ((k, item) for k in _keys(c) for item in _PUBLIC[k]["entries"])
    result, words, seen = [], set(), set()
    budget = 320
    for _, _, key, word, row in _rank(_texts(c), entries):
        text = row["text"]
        if word in words or text in seen or len(text) > budget:
            continue
        result.append(dict(book=_PUBLIC[key]["title"], keyword=word, text=text))
        budget -= len(text)
        words.add(word)
        seen.add(text)
        if len(result) == 3:
            break
    return result


@lru_cache(maxsize=9)
def _gm_index(story):
    """Index pointers only. The authority to project a GM field stays in narrator()."""
    from lore_context import LoreContextBuilder
    rows = private(story)["checks"] if story else references()
    return LoreContextBuilder((dict(id=f"{i:04}", text=str(i), scope="gm", visibility="gm",
                                    keywords=row["keywords"], whole_words=False, scan_depth=1)
                               for i, row in enumerate(rows)), max_depth=0)


def _gm_match(c, story=None):
    rows = private(story)["checks"] if story else references()
    texts = _texts(c)
    if story:
        texts = texts[:1]  # A check may only refer to this action.
    if c.get("version") != 4:
        hits = _rank(texts, ((row.get("volume"), row) for row in rows))
        if not hits:
            return None
        age, _, _, word, first = hits[0]
        return next((row for n, _, volume, term, row in hits
                     if n == age and term == word and volume and volume in texts[age]), first)
    index = _gm_index(story)
    for text in texts:
        found = index.build([text], gm=True, include_events=False, max_hits=32)["hits"]
        if found:
            first = rows[int(found[0]["id"])]
            # A named source only breaks ties for the same word in the same event.
            for hit in found:
                row = rows[int(hit["id"])]
                if hit["keyword"] == found[0]["keyword"] and row.get("volume") and row["volume"] in text:
                    return row
            return first
    return None


def narrator(c, task, won=None):
    # The same provider can act as narrator, character creator and every player.
    if task not in _GM:
        return {}
    result = {}
    script = private(c["story"])
    if script:
        if task == "opening":
            opening = script["opening_example_six_seats"]
            result.update(scene=opening["scene"], truth=opening["truth"])
        elif task == "judge":
            row = _gm_match(c, c["story"])
            if row:
                # Never give the example's placeholder achievement to the judge.
                result["check"] = {k: row["judge"][k] for k in
                                   ("skill", "difficulty", "reason", "success", "failure")}
        elif task == "ending":
            result["ending"] = script["ending_notes"]["if_won" if won else "otherwise"]
    if c.get("reference") and c["mode"] == "ai":
        chosen = _gm_match(c)
        if chosen:
            result["reference"] = chosen["text"]
    return result


def prepare(c, task, data):
    """One non-recursive public pass, then a separate narrator-only pass."""
    hits = public(c)
    if hits:
        data["worldbook"] = hits
    hints = narrator(c, task, data.get("won"))
    if hints:
        data["narrator"] = hints


def _compact(text):
    return "".join(ch for ch in _normalize(text) if ch.isalnum())


def overlaps(secrets, texts):
    """Compute each comparison string once per validation. Don't cache campaign content."""
    needles = {_compact(s) for s in secrets if s}
    needles.discard("")
    if not needles:
        return False
    return any(any(needle in text for needle in needles) for text in map(_compact, texts))


def protected(c, secrets, *, archived=False):
    """Keep full-value protection, adding only complete, non-public sentences for fresh play."""
    if archived:
        return secrets
    sentences = set()
    for value in secrets:
        parts = [s for s in map(_compact, _SENTENCE_END.split(_normalize(value))) if s]
        if len(parts) > 1:
            # Seven characters is the shortest standalone fact in the bundled mysteries.
            # Matching arbitrary fragments would also reject ordinary actions and clues.
            sentences.update(s for s in parts if len(s) >= 7)
    if not sentences:
        return secrets
    # Exempt facts known before the GM speaks. Never exempt a proposed scene or later dialogue.
    visible = [c.get("premise", ""), c.get("title", "")]
    visible.extend(card[k] for card in c.get("cards", ()) for k in ("name", "job", "trait", "bond"))
    visible.extend(row["text"] for key in _keys(c) for row in _PUBLIC[key]["entries"])
    known = list(map(_compact, visible))
    return [*secrets, *(s for s in sentences if all(s not in text for text in known))]


class PrivateBookFilter:
    """Compile fixed local book facts once. Never cache a campaign or model output."""

    def __init__(self, story, premise, phrases, *, preserve_symbols=False):
        self.by_length = {}
        self.symbols = set()
        for text in protected({"story": story, "premise": premise}, phrases):
            value = _compact(text)
            if value:
                self.by_length.setdefault(len(value), set()).add(value)
            elif preserve_symbols:
                # Keep legacy book matching unchanged unless the edition opts in.
                # A code may be all punctuation or symbols. Preserve it under
                # NFKC normalization even though the word comparison drops it.
                literal = "".join(_normalize(text).split())
                if literal:
                    self.symbols.add(literal)

    def overlaps(self, text):
        if self.symbols:
            literal = "".join(_normalize(text).split())
            if any(code in literal for code in self.symbols):
                return True
        value = _compact(text)
        for length, phrases in self.by_length.items():
            windows = len(value) - length + 1
            if windows <= 0:
                continue
            # A long public entry and sparse private lengths favor native
            # substring search. Bound work for short replies against a large index.
            if len(phrases) <= windows:
                if any(phrase in value for phrase in phrases):
                    return True
            elif any(value[pos:pos + length] in phrases for pos in range(windows)):
                return True
        return False


def verify_opening(c, truth, goals, *, archived=False):
    """A secret cannot be a sentence that retrieval may later give to every player."""
    visible = titles(c) + [x for k in _keys(c) for row in _PUBLIC[k]["entries"]
                           for x in (row["text"], *row["keywords"])]
    if visible and overlaps([truth, *goals], visible):
        raise ValueError("私人设定与公开世界书重合，请重新生成")
    script = private(c["story"])
    if script and overlaps(protected(c, [script["opening_example_six_seats"]["truth"]], archived=archived), goals):
        raise ValueError("私人任务包含主持资料，请重新生成")


def verify_response(payload, reply):
    """Don't commit an echoed reference, even to a private goal or the post-game reveal."""
    hints = payload.get("narrator", {})
    reference = hints.get("reference")
    values = [v for v in reply.values() if isinstance(v, str)]
    if "reason" in reply:
        values.extend(reply["reason"] + reply[key] for key in ("success", "failure"))
    restricted = [*hints.get("lore", ()), *payload.get("personal_lore", ())]
    if restricted:
        # Bound memory by the response, never by the whole local collection.
        chunks = {value[i:i+18] for value in map(_compact, values) for i in range(len(value)-17)}
        if chunks and any(text[i:i+18] in chunks for text in (_compact(r["text"]) for r in restricted)
                          for i in range(len(text)-17)):
            raise ValueError("回复直接引用了私密资料，请重试")
    if reference:
        # Also detect a copied body without its collection label.
        parts = [s.partition("〕")[2] or s for s in reference.splitlines()]
        parts.extend((reference, reference.partition("备查")[2]))
        source = _compact(reference)
        # Long verbatim passages also count when the rest of a note wasn't echoed.
        chunks = {source[i:i+18] for i in range(len(source)-17)}
        if overlaps(parts, values) or any(chunk in text for text in map(_compact, values) for chunk in chunks):
            raise ValueError("回复直接引用了主持资料，请重试")


def guard_public(c, texts, *, archived=False):
    # Legacy adventures already allowed punctuation variants in submitted lines.
    # Restore those records with the original exact checks; always protect fresh replies.
    if archived and not active(c):
        return
    secrets = [c["truth"], *c["goals"]]
    if c.get("story") in _ROUNDS:
        opening = private(c["story"])["opening_example_six_seats"]
        secrets.extend(v for k, v in opening.items() if k != "scene")
    if overlaps(protected(c, secrets, archived=archived), texts):
        raise ValueError("公开叙述包含隐藏信息")


def example_cards(story):
    return _PUBLIC[story]["optional_character_examples"]
