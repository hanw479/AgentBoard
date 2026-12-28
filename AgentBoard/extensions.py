"""Optional host code lives only beside this module, outside version control."""
from importlib.util import find_spec
from pathlib import Path


def _load():
    # No registry, entry points or imports derived from a profile, a save or a URL.
    root = Path(__file__).resolve().parent / "local_addons"
    if not root.exists() and not root.is_symlink():
        return None
    init, plugin = root / "__init__.py", root / "plugin.py"
    error = "本机扩展目录无效，请检查安装后重新启动。"
    if (not root.is_dir() or root.resolve() != root or
            any(not p.is_file() or p.resolve() != p or p.stat().st_nlink != 1 for p in (init, plugin))):
        raise RuntimeError(error)
    spec = find_spec("local_addons")
    if not spec or not spec.origin or Path(spec.origin) != init:
        raise RuntimeError(error)
    from local_addons import plugin as host
    if Path(host.__file__) != plugin:
        raise RuntimeError(error)
    return host


local = _load()
