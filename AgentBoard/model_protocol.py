"""Small helpers for the object/array schemas supplied by AgentBoard callers."""
import json


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复字段")
    return obj


def parse_json(raw):
    """Reject ambiguous keys, non-finite numbers and unpaired UTF-16 surrogates."""
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        return value
    except (ValueError, TypeError, RecursionError):
        raise ValueError("模型接口的 JSON 格式无效") from None


def _types(schema):
    kind = schema.get("type")
    return kind if isinstance(kind, list) else [kind]


def strict_schema(schema):
    """Strict output providers require all keys. Encode omitted values as null on the wire."""
    result = dict(schema)
    if "items" in schema:
        result["items"] = strict_schema(schema["items"])
    if "properties" in schema:
        properties = {}
        for key, field in schema["properties"].items():
            child = strict_schema(field)
            if key not in schema.get("required", ()) and "null" not in _types(field):
                child = {"anyOf": [child, {"type": "null"}]}
            properties[key] = child
        result.update(properties=properties, required=list(properties), additionalProperties=False)
    return result


def restore_optional(value, schema):
    """Undo the strict wire encoding without discarding false, zero or empty containers."""
    if isinstance(value, list) and "items" in schema:
        return [restore_optional(item, schema["items"]) for item in value]
    if isinstance(value, dict) and "properties" in schema:
        fields = schema["properties"]
        return {k: restore_optional(v, fields.get(k, {})) for k, v in value.items()
                if v is not None or k not in fields or k in schema.get("required", ())
                or "null" in _types(fields[k])}
    return value


_TYPES = {"string": (str,), "integer": (int,), "number": (float, int), "boolean": (bool,),
          "object": (dict,), "array": (list,), "null": (type(None),)}


def matches(value, schema):
    """Check the schema subset used by the host. The caller still enforces permissions."""
    if "type" in schema and not any(type(value) in _TYPES.get(t, ()) for t in _types(schema)):
        return False
    if "enum" in schema and not any(type(value) is type(v) and value == v for v in schema["enum"]):
        return False
    if isinstance(value, dict):
        props = schema.get("properties", {})
        return (set(schema.get("required", ())) <= value.keys() <= props.keys()
                and all(matches(v, props[k]) for k, v in value.items()))
    if isinstance(value, list):
        return (schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value))
                and all(matches(v, schema.get("items", {})) for v in value))
    if type(value) in (int, float):
        return schema.get("minimum", value) <= value <= schema.get("maximum", value)
    if isinstance(value, str):
        return schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value))
    return True
