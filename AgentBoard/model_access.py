"""Local transport directory. The roster is still keyed exclusively by stable member IDs."""
from contextlib import closing, contextmanager
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import uuid

from board import read_raw_profiles
from extensions import local
from model_protocol import parse_json
import openai_model


_BINDING = {"provider", "connection", "model", "model_ref", "effort", "steps", "timeout", "_model_scope"}
_ENTRY = {"name", "provider", "connection", "model", "enabled", "defaults"}
_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "auto")
_DEFAULTS = dict(steps=8, timeout=120)
_BAD_FILE = "接入目录损坏，已保留原文件。请先从本机备份恢复。"
_UNAVAILABLE = "接入暂时不可用，请检查本机连接、扩展和模型参数。"
_STALE = "设置已在别处更新，请重新载入后再保存。"


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def binding_version(profile):
    """Group usage by admission snapshot, never by role, secret or current configuration."""
    if not isinstance(profile, dict) or not _ref(profile.get("model_ref")):
        return None
    return _hash({k: profile.get(k) for k in _BINDING})[:16]


def _role(profile):
    return {k: v for k, v in profile.items() if k not in _BINDING}


def identity(profile):
    """Exclude only transport and presentation. Keep permissions and authored fields fenced."""
    role = _role(profile)
    role.pop("_legacy_art", None)
    return role


def image_url(path):
    prefix = "/crew/" if path.startswith("/crew/") else "/"
    return prefix + "art-" + _hash(path)[:24] + ".png"


def artwork(member, role, extension):
    """Resolve registered role art only. No extension labels, paths or diagnostics."""
    if not extension:
        return {}
    try:
        if "model_ref" in role:
            info = role.get("_legacy_art", {})
            source = info.get("portrait")
        else:
            provider = role.get("provider")
            if not provider or provider == "openai":
                return {}
            info = extension.presentation(member, provider, False)
            image = info.get("portrait")
            source = image_url(image) if image in extension.portraits else None
        result = {}
        if _text(source, r"/(?:crew/)?art-[a-f0-9]{24}\.png"):
            result["portrait"] = source
        if info.get("accent") in ("orange", "purple"):
            result["accent"] = info["accent"]
        return result
    except Exception:
        # Failure of the optional art provider must not disable primary profile repair.
        return {}


def _bound_role(member, role, ref, params):
    result = dict(_role(role), model_ref=ref, **params)
    if "model_ref" not in role and "_legacy_art" not in role:
        # Keep the existing default image when a legacy extension supplied one.
        look = artwork(member, role, local)
        if look:
            result["_legacy_art"] = look
    return result


def stamp(profile):
    return _hash(profile), _hash(identity(profile))


def matches(previous, current):
    """An admitted turn may finish on its pinned adapter after an authorized rebind.

    Keep the exact comparison for legacy edits, revocation and offline entries.
    """
    return isinstance(current, dict) and (
        previous[0] == _hash(current) or
        bool(current.get("model_ref") and current.get("provider") and
             previous[1] == _hash(identity(current))))


def same_member(before, after):
    return before == after or isinstance(before, dict) and matches(stamp(before), after)


def catalog_path(profiles):
    path = Path(profiles)
    return path.with_name(path.name + ".interfaces.json")


def store(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _check(ok, message="接入参数无效"):
    if not ok:
        raise ValueError(message)


def _text(value, pattern):
    return isinstance(value, str) and bool(re.fullmatch(pattern, value))


def _ref(value):
    return _text(value, r"[a-f0-9]{32}")


def _model(value):
    return (_text(value, r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,99}") and "://" not in value
            and not value.startswith(("sk-", "ghp_", "github_pat_")))


def _params(params, levels=None, *, retained=False):
    _check(isinstance(params, dict) and set(_DEFAULTS) <= params.keys() <= {"timeout", "steps", "effort"})
    for key, low, high, label in (("timeout", 10, 600, "超时秒数"), ("steps", 1, 32, "调用上限")):
        if retained and key == "timeout" and openai_model._valid_timeout(params[key]):
            continue  # Preserve pre-existing short/fractional timeouts on a reversible disable.
        _check(type(params[key]) is int and low <= params[key] <= high, f"{label}应在 {low} 到 {high} 之间")
    if "effort" in params:
        _check(params["effort"] in _LEVELS, "推理强度无效")
    if levels is not None:
        _check(params.get("effort") in levels if levels else "effort" not in params,
               "此接入不支持所选推理强度")


def _entry(item):
    _check(isinstance(item, dict) and item.keys() in (_ENTRY, _ENTRY | {"only"}))
    if "only" in item:
        _check(item["provider"] == "openai" and item["only"] in ("tools", "structured"))
    name, provider, alias = item["name"], item["provider"], item["connection"]
    _check(isinstance(name, str) and name == name.strip() and name.isprintable()
           and 1 <= len(name) <= 100 and "://" not in name, "请填写有效的接入名称")
    _check(_text(provider, r"[A-Za-z0-9._-]{1,80}") and _model(item["model"]), "请填写有效的模型 ID")
    _check((provider != "openai" and alias is None) or _text(alias, r"[A-Za-z0-9._-]{1,80}"))
    _check(type(item["enabled"]) is bool)
    _params(item["defaults"], [] if provider == "openai" else None)


def catalog(path):
    file = catalog_path(path)
    if not file.exists() and not file.is_symlink():
        return {}
    try:
        _check(not file.is_symlink() and file.is_file() and file.stat().st_nlink == 1)
        data = parse_json(file.read_text(encoding="utf-8-sig"))
        _check(isinstance(data, dict) and data.keys() == {"version", "entries"}
               and type(data["version"]) is int and data["version"] == 1 and isinstance(data["entries"], dict))
        for ref, item in data["entries"].items():
            _check(_ref(ref))
            _entry(item)
        return data["entries"]
    except (OSError, ValueError):
        raise ValueError(_BAD_FILE) from None


def _effective(role, item):
    """No fallback to retained legacy fields when a reference is unbound or missing."""
    base = _role(role)
    base["model_ref"] = role["model_ref"]
    if item and item["enabled"]:
        base.update(provider=item["provider"], model=item["model"])
        if item["connection"] is not None:
            base["connection"] = item["connection"]
        if "only" in item:
            base["_model_scope"] = item["only"]
        for key, default in item["defaults"].items():
            base[key] = role.get(key, default)
    return base


@contextmanager
def writing(path):
    """Serialize processes sharing a roster even if their board databases differ.

    SQLite holds an OS lock on an empty local companion file. There is no lock
    record to leak or to reclaim after a crash. Readers never create this file.
    """
    path = Path(path).resolve()
    lock = path.with_name(path.name + ".write.lock")
    _check(not lock.is_symlink() and (not lock.exists() or lock.is_file() and lock.stat().st_nlink == 1),
           "角色档案锁不可用")
    with closing(sqlite3.connect(lock, timeout=8)) as handle, handle:
        handle.execute("BEGIN IMMEDIATE")
        yield


def snapshot(path, *, manage=False):
    # A concurrent writer could otherwise reassign X, then edit the released X
    # while a reader is still combining the earlier roster with the directory.
    for _ in range(3):
        roles = read_raw_profiles(path)
        if not manage and not any("model_ref" in p for p in roles.values()):
            return roles, {}
        try:
            entries = catalog(path)
        except ValueError:
            if manage:
                raise
            entries = {}  # Keep the role and repair UI available without a fallback adapter.
        if roles == read_raw_profiles(path):
            return roles, entries
    raise ValueError(_STALE)


def resolve(roles, entries):
    for key, role in roles.items():
        if "model_ref" in role:
            ref = role["model_ref"]
            roles[key] = _effective(role, entries.get(ref) if _ref(ref) else None)
    return roles


def unavailable(profile):
    """A managed role without an active tool-capable interface cannot speak or play."""
    return "model_ref" in profile and (not profile.get("provider") or profile.get("_model_scope") == "structured")


def permissions(path, data):
    """Revoking tools must work even if the adapter directory cannot be opened."""
    roles = read_raw_profiles(path)
    member = data.get("agent")
    _check(isinstance(member, str) and member in roles, "未知成员")
    role = roles[member]
    revision = _hash([member, role])
    if data["action"] == "permissions":
        _check(data.keys() == {"action", "agent"})
        return dict(revision=revision, member=dict(id=member, name=role.get("name") or member,
                                                  task_tools=role.get("task_tools", [])))
    _check(data.get("revision") == revision, _STALE)
    _check(data.keys() == {"action", "agent", "task_tools", "revision"})
    tools = data["task_tools"]
    _check(isinstance(tools, list) and all(t in ("create", "claim", "resolve") for t in tools)
           and len(tools) == len(set(tools)), "无效的任务权限")
    role["task_tools"] = tools
    store(path, roles)
    return {"saved": True}


def _source(provider, alias):
    return _hash([provider, alias])[:32]


def _capabilities(member, item):
    """Use only whitelisted adapter declarations, never its raw presentation or errors."""
    provider, model = item["provider"], item["model"]
    if provider == "openai":
        return [], {}
    if not local:
        raise ValueError(_UNAVAILABLE)
    presentation = local.presentation(member, provider, True)
    variants = presentation.get("variants")
    options = {}
    if isinstance(variants, dict):
        blocked = presentation.get("blockedLevels") or {}
        for key, levels in variants.items():
            if _model(key) and isinstance(levels, list):
                options[key] = [l for l in levels if l in _LEVELS and l not in blocked.get(key, [])]
                if not levels:
                    options[key] = ["auto"]
    if not local.uses_effort(provider):
        return [], {key: [] for key in options}
    return options.get(model, ["low", "medium", "high"]), options


def _legacy(member, profile):
    """Discover existing adapters without writing a file or changing a role's name."""
    provider, model = profile.get("provider"), profile.get("model")
    if not provider or not _model(model):
        return None
    item = dict(name=model, provider=provider, model=model, connection=profile.get("connection"),
                enabled=True, defaults=_DEFAULTS.copy())
    try:
        if provider == "openai":
            openai_model.connection_alias(profile)
        _entry(item)
    except ValueError:
        return None
    if provider != "openai" and local:
        try:
            levels, _ = _capabilities(member, item)
            if levels:
                item["defaults"]["effort"] = "low" if "low" in levels else levels[0]
        except Exception:
            # Uninstalled or broken local code must not prevent switching to another adapter.
            return None
    return item


def _validate(member, profile, item, params, connections, *, retained=False):
    try:
        levels, options = _capabilities(member, item)
    except Exception:
        raise ValueError(_UNAVAILABLE) from None
    _check(item["enabled"], "接入已停用")
    _check(not options or item["model"] in options, "此接入不支持该模型")
    _params(params, levels, retained=retained)
    capabilities = []
    effective = _effective(dict(identity(profile), model_ref=None, **params), item)
    try:
        if item["provider"] == "openai":
            # Constructor validation checks the local endpoint and auth configuration.
            # It never probes a remote model, sends a request or returns an API key.
            adapter = openai_model.OpenAIModel.from_profile(effective, connections=connections)
            if adapter.tool_mode != "off":
                capabilities.append("tools")
            if adapter.structured_mode != "off":
                capabilities.append("structured")
            _check(capabilities)
        else:
            local.validate(member, effective)
    except Exception:
        raise ValueError(_UNAVAILABLE) from None
    return levels, capabilities


def _scoped(item, capabilities):
    # Store only the declared single-scene restriction. Normal roster reads and
    # backup validation must never open the separate credential configuration.
    result = dict(item)
    result.pop("only", None)
    if len(capabilities) == 1:
        result["only"] = capabilities[0]
    return result


def _overrides(role, item):
    return {k: role.get(k, default) for k, default in item["defaults"].items()}


class Directory:
    """One revision and one command under the workspace's configuration write lock."""

    def __init__(self, path):
        self.path = path
        self.roles, self.saved = snapshot(path, manage=True)
        self.revision = _hash([self.roles, self.saved])
        self.entries = dict(self.saved)
        self.bindings, self.owners = {}, {}
        dangling = {r["model_ref"] for r in self.roles.values()
                    if _ref(r.get("model_ref")) and r["model_ref"] not in self.saved}
        for member, role in self.roles.items():
            ref = role.get("model_ref")
            if "model_ref" not in role:
                item = _legacy(member, role)
                if item:
                    spec = tuple(item[k] for k in ("provider", "connection", "model"))
                    ref = _hash(["legacy", spec])[:32]
                    while ref in dangling or ref in self.entries and any(self.entries[ref][k] != item[k]
                                                     for k in ("provider", "connection", "model")):
                        ref = _hash(["legacy", ref])[:32]
                    self.entries.setdefault(ref, item)
            self.bindings[member] = ref if _ref(ref) else None
            if _ref(ref):
                self.owners.setdefault(ref, []).append(member)

    def _members(self, ref):
        return self.owners.get(ref, [])

    @cached_property
    def connections(self):
        return openai_model.management_connections()

    def _sources(self):
        sources = {_source("openai", alias): ("openai", alias) for alias in self.connections}
        for item in self.entries.values():
            provider, alias = item["provider"], item["connection"]
            if provider != "openai" and local:
                sources[_source(provider, alias)] = (provider, alias)
        return sources

    def _person(self, member):
        return dict(id=member, name=self.roles[member].get("name") or member)

    def _view(self, member, manage):
        data = dict(revision=self.revision, entries=[])
        if manage:
            data["sources"] = []
            for key, (provider, alias) in self._sources().items():
                variants, levels = {}, []
                if provider != "openai":
                    try:
                        levels, variants = _capabilities(member, dict(provider=provider, model=""))
                    except Exception:
                        continue  # An unavailable local extension cannot offer new interfaces.
                data["sources"].append(dict(id=key, label=" · ".join(filter(None, [provider, alias])),
                                            levels=levels, variants=variants))
        else:
            role, ref = self.roles[member], self.bindings[member]
            item = self.entries.get(ref)
            data["member"] = dict(self._person(member), ref=ref, params=_overrides(role, item) if item else {})
        for key, item in self.entries.items():
            members = self._members(key)
            target = members[0] if manage and members else member
            try:
                levels, capabilities = _validate(target, self.roles[target], item, item["defaults"], self.connections)
                available = True
            except ValueError:
                available, levels, capabilities = False, [], []
            row = dict(id=key, name=item["name"], model=item["model"], enabled=item["enabled"],
                       available=available, defaults=item["defaults"], levels=levels, capabilities=capabilities,
                       destination=" · ".join(filter(None, [item["provider"], item["connection"]])))
            if manage:
                row.update(members=[self._person(m) for m in members], provider=item["provider"],
                           source=_source(item["provider"], item["connection"]))
            data["entries"].append(row)
        return data

    def _save_entries(self, entries):
        store(catalog_path(self.path), dict(version=1, entries=entries))
        self.saved = entries

    def _materialize(self, *refs):
        # Publish only an unchanged local reference first. If storing the profile
        # then fails, the previous transport is still active, with its original ID.
        pending = {ref: self.entries[ref] for ref in refs if ref in self.entries and ref not in self.saved}
        if pending:
            self._save_entries(self.saved | pending)

    def _bind(self, member, data):
        ref, params = data["ref"], data["params"]
        _check(data["confirm"] is True or (data["confirm"] is False and ref == self.bindings[member]),
               "请确认切换后续请求和已授权上下文的接收方")
        role = self.roles[member]
        if ref is None:
            _check(params == {} and data["confirm"] is True, "请确认解除绑定")
        else:
            _check(_ref(ref) and ref in self.entries, "接入不存在，请重新选择")
            _, capabilities = _validate(member, role, self.entries[ref], params, self.connections)
            checked = _scoped(self.entries[ref], capabilities)
            _check(ref not in self.saved or checked == self.saved[ref],
                   "本机连接的能力已变化，请先在接口管理中重新核对并保存。")
            self.entries[ref] = checked
        # Preserve even a single user's legacy entry when they leave it.
        self._materialize(self.bindings[member], ref)
        self.roles[member] = _bound_role(member, role, ref, params)
        store(self.path, self.roles)

    def _change(self, member, data):
        action = data["action"]
        creating = action == "create"
        ref = uuid.uuid4().hex if creating else data["ref"]
        _check(creating or (_ref(ref) and ref in self.entries), "接入不存在")
        members = self._members(ref)
        old = self.entries.get(ref)
        if action == "remove":
            _check(not members, "仍有角色在使用，请先为这些角色重新绑定或明确解除绑定")
            self._save_entries({k: v for k, v in self.saved.items() if k != ref})
            return
        if not creating:
            _check(type(data["confirm"]) is bool and (not members or data["confirm"]), "请先确认受影响的角色")
        if action in ("disable", "enable"):
            item = dict(old, enabled=action == "enable")
        else:
            source = data["source"]
            sources = self._sources()
            _check(isinstance(source, str) and source in sources, "请选择已配置的本机连接")
            provider, alias = sources[source]
            _check(not members or (provider, alias) == (old["provider"], old["connection"]),
                   "请先为受影响的角色重新绑定，再更换连接")
            item = dict(provider=provider, connection=alias, model=data["model"], name=data["name"],
                        defaults=data["defaults"], enabled=True if creating else old["enabled"])
            _entry(item)
        if action != "disable":
            candidate = dict(item, enabled=True)
            for key in members or [member]:
                _, capabilities = _validate(key, self.roles[key], candidate, item["defaults"], self.connections)
                item = _scoped(item, capabilities)
                if members:
                    params = _overrides(self.roles[key], old)
                    _validate(key, self.roles[key], candidate, params, self.connections, retained=True)
        # Convert only impacted legacy rows. The two preliminary writes are neutral,
        # so there is never an interval in which a role points to a missing entry.
        legacy = [m for m in members if "model_ref" not in self.roles[m]]
        if legacy:
            self._materialize(ref)
            for key in legacy:
                role = self.roles[key]
                self.roles[key] = _bound_role(key, role, ref, _overrides(role, old))
            store(self.path, self.roles)
        self._save_entries({**self.saved, ref: item})

    def handle(self, data):
        _check(isinstance(data, dict) and isinstance(data.get("agent"), str) and data["agent"] in self.roles,
               "未知成员")
        member, action = data["agent"], data.get("action")
        if action in ("get", "catalog"):
            _check(data.keys() == {"agent", "action"})
            return self._view(member, action == "catalog")
        _check(data.get("revision") == self.revision, _STALE)
        actions = {"bind": {"ref", "params", "confirm"},
                   "create": {"name", "model", "source", "defaults"},
                   "edit": {"ref", "confirm", "name", "model", "source", "defaults"},
                   "enable": {"ref", "confirm"}, "disable": {"ref", "confirm"}, "remove": {"ref"}}
        _check(isinstance(action, str) and action in actions
               and data.keys() == {"agent", "action", "revision"} | actions[action])
        if action == "bind":
            self._bind(member, data)
        else:
            self._change(member, data)
        return {"saved": True}
