"""Read pinned, local PathfinderWiki point features. Network access is an explicit CLI option."""
import hashlib
import json
import math
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

REVISION = "3326bf50a2bad54013e511becf8512d2acb0fa5e"
SOURCE = "https://github.com/pf-wikis/mapping"
FILES = {
    "cities": ("64b06820c26064653ee84852664ae8ee17d96b2ae8e6ca7b40fd417a63c78ef3", 936),
    "locations": ("8add178a64f2698b6531ea12985765725e5f327be199bdbd02400446dc9faee8", 1822),
}
ALIASES = {"Absalom": ["阿布萨洛姆", "阿布萨罗姆", "阿布萨隆"], "Diobel": ["迪奥贝尔"],
           "Escadar": ["埃斯卡达"], "Otari": ["奥塔里"], "Katapesh": ["卡塔佩什"]}
LICENSE = "PF-Wikis / CC BY-NC-SA 4.0; Paizo Community Use; local only"
BLOBS = {"cities": "b6c90f05b256ab2a09875bd76732fa9da37d8852",
         "locations": "dae12dc2098e125c5ea3e2de2cda995b863a858c"}


def verified(raw, layer):
    expected, count = FILES[layer]
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"{layer} 未通过固定版本 SHA-256 校验")
    obj = json.loads(raw)
    if obj.get("type") != "FeatureCollection" or len(obj["features"]) != count:
        raise ValueError("地理资料数量或类型不符")
    return obj["features"]


def source(folder, layer, *, download=False):
    """A missing file may be downloaded. Never replace a mismatched local source."""
    if layer not in FILES:
        raise ValueError("未知地理数据层")
    name = layer + ".geojson"
    path = Path(folder) / name
    if path.is_symlink():
        raise ValueError("不支持链接文件")
    if path.exists():
        if not path.is_file() or path.stat().st_size > 3_000_000:
            raise ValueError("地理数据大小或类型不符")
        return verified(path.read_bytes(), layer)
    if not download:
        raise ValueError(f"缺少 {name}，请提供本地副本或显式启用下载")
    url = f"https://raw.githubusercontent.com/pf-wikis/mapping/{REVISION}/sources/{name}"
    headers = {"User-Agent": "AgentBoard-Geo/1", "Accept": "application/vnd.github.raw+json"}
    try:
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            raw = response.read(3_000_001)
    except (URLError, TimeoutError):
        alternate = "https://api.github.com/repos/pf-wikis/mapping/git/blobs/" + BLOBS[layer]
        with urlopen(Request(alternate, headers=headers), timeout=45) as response:
            raw = response.read(3_000_001)
    features = verified(raw, layer)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
    return features


def record(feature, layer, index):
    """Do not forward HTML, article text or executable metadata from the upstream file."""
    props = feature["properties"]
    geometry = feature["geometry"]
    # This map keeps locations on the far side of its seam in the same unwrapped
    # coordinate system. Akafuto, for example, is at x=185.7736. Preserve the source.
    coords = geometry["coordinates"]
    if (feature["type"] != "Feature" or geometry["type"] != "Point" or len(coords) != 2
            or not all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= lim
                       for x, lim in zip(coords, (360, 90)))):
        raise ValueError("无效地理坐标")
    label = props["labels"]
    if not isinstance(label, str) or not 1 <= len(label) <= 160 or any(c in label for c in "<>\x00"):
        raise ValueError("无效地名")
    link = props.get("link") or ""
    url = urlsplit(link)
    canonical = (link if url.scheme == "https" and url.netloc == "pathfinderwiki.com"
                 and url.path.startswith("/wiki/") else "")
    kind = "city" if layer == "cities" else "location"
    uid = f"geo:{layer}:{index}"
    digest = hashlib.sha256(json.dumps(feature, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    return dict(id=uid, category=kind, original_id=feature.get("id", canonical or uid),
                hash=digest, origin=f"{SOURCE}/blob/{REVISION}/sources/{layer}.geojson",
                version=REVISION, license=LICENSE, coordinates=coords, url=canonical,
                entry=dict(id=uid, title=label, text=f"{label} · 地图坐标 {coords[0]}, {coords[1]}。",
                           keywords=[label], aliases=ALIASES.get(label, []), priority=5,
                           visibility="public", scope="world", world="golarion", source="PF-Wikis · " + layer))


def records(folder, *, download=False):
    for layer in FILES:
        for i, feature in enumerate(source(folder, layer, download=download)):
            yield record(feature, layer, i)
