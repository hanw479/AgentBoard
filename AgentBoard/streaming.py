"""Read provider text deltas. Only a response field goes to the web client."""
import json
import re

# Match the top-level response envelope only. Do not surface reasoning, partial tool
# calls, embedded strings, checkpoint fields, or arbitrary diagnostic output.
_START = r'^\s*(?:\x60\x60\x60(?:json)?\s*)?\{\s*'
_ROOM = re.compile(_START + r'(?:"name"\s*:\s*"speak"\s*,\s*"arguments"\s*:\s*\{\s*)?'
                   r'(?:"done"\s*:\s*(?:true|false)\s*,\s*)?"text"\s*:\s*"')
_PRIVATE = re.compile(_START + r'"name"\s*:\s*"finish"\s*,\s*'
                      r'(?:"arguments"\s*:\s*\{\s*)?"answer"\s*:\s*"')


class ModelTimeout(RuntimeError):
    """The provider watchdog stopped this generation at its time limit."""


def visible(raw, group):
    match = (_ROOM if group else _PRIVATE).match(raw)
    if not match:
        return ""
    s = raw[match.end():]
    # Only decode complete escape sequences, including surrogate pairs.
    end = 0
    while end < len(s):
        if s[end] == '"':
            break
        if s[end] == "\\":
            width = 6 if s[end+1:end+2] == "u" else 2
            if len(s) < end + width:
                break
            end += width
        else:
            end += 1
    try:
        value = json.loads('"' + s[:end] + '"')
        return value.encode("utf-8", "ignore").decode()[:800 if group else 4000]
    except ValueError:
        return ""


def _usage(model, usage):
    """Report provider counters only. Generated messages and diagnostic text never enter here."""
    receive = getattr(model, "on_usage", None)
    if not callable(receive) or not isinstance(usage, dict):
        return
    receipt = {}
    for key, aliases in (("input_tokens", ("inputTokens", "input_tokens", "prompt_tokens")),
                         ("output_tokens", ("outputTokens", "output_tokens", "completion_tokens")),
                         ("total_tokens", ("totalTokens", "total_tokens"))):
        for alias in aliases:
            value = usage.get(alias)
            if isinstance(value, dict):
                value = value.get("total")
            if type(value) is int and 0 <= value < 2**53:
                receipt[key] = value
                break
    if receipt:
        receive(receipt)
