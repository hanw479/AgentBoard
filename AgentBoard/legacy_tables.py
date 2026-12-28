"""Read-only ownership checks for pre-AP1 rooms. No catalog, artwork or strategy data."""
from hashlib import sha256
import re

from extensions import local


# These are the original slot ranges, independent of the actual number of seats.
_FORMATS = {"wolf": ("", 12), "millions": ("m_", 8), "beacon": ("b_", 6)}
_SAMPLE = ("Alpha", "Beta")
_FAMILIES = ("dragon", "fish")
_KEY = re.compile(r"(m_|b_|)(dragon|fish|oc_.+?)([0-9]{2})(?:_([0-9a-f]{64}))?")


def _parts(kind, key):
    match = _KEY.fullmatch(key) if isinstance(key, str) else None
    if not match or kind not in _FORMATS:
        return None
    prefix, family, slot, digest = match.groups()
    expected, limit = _FORMATS[kind]
    if prefix == expected and 1 <= int(slot) <= limit:
        return family, digest


def _fixed_family(agent):
    if local is None:
        return None
    if agent in local.legacy_pair:
        return _FAMILIES[local.legacy_pair.index(agent)]
    if agent in local.legacy_table_members:
        return "oc_" + agent.lower()


def owns_instance(kind, key, agent):
    """A fixed key requires the host's exact owner. A portable key includes its full owner ID digest."""
    parts = _parts(kind, key)
    if not parts or not isinstance(agent, str) or not agent:
        return False
    family, digest = parts
    if digest is None:
        return family == _fixed_family(agent)
    if digest != sha256(agent.encode("utf8")).hexdigest():
        return False
    # The portable sample's two families are fixed, even after installing host code.
    index = _SAMPLE.index(agent) if agent in _SAMPLE else int(digest[0], 16) % 2
    return family == _FAMILIES[index]


def known_instance(key, profiles):
    if not isinstance(key, str):
        return False
    kind = "millions" if key.startswith("m_") else "beacon" if key.startswith("b_") else "wolf"
    return any(owns_instance(kind, key, agent) for agent in profiles)


def unbound_family(kind, key, agent):
    """Classify a missing dependency for recovery, never authorize by key shape."""
    if local is not None or not agent or agent in _SAMPLE:
        return None
    parts = _parts(kind, key)
    if parts and parts[1] is None and parts[0] in (*_FAMILIES, "oc_" + agent.lower()):
        return parts[0]


def unverified_seats(players):
    """Only a wholly pre-instance table can use an original controller pair."""
    seats = [p for p in players if p["agent"] is not None]
    unknown = [p for p in seats if not p.get("instance")]
    if not unknown:
        return ()
    if len(unknown) == len(seats):
        owners = {p["agent"] for p in seats}
        if owners.issubset(_SAMPLE) or local is not None and owners.issubset(local.legacy_pair):
            return ()
    return tuple(p["id"] for p in unknown)
