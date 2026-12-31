"""Carry explicit JSON request examples across the planning and code generation stages."""
import json
import re

# Only accept a local endpoint and a labelled example on the same line. A UI
# placeholder, a response example or an unrelated paragraph is not a schema.
_SAMPLE = re.compile(
    r"^\s*(POST|PUT|PATCH)\s+(/api/[a-zA-Z0-9{}_.:/~-]{1,249})\s+"
    r"(?:(?!\b(?:GET|PUT|POST|PATCH|DELETE)\s+/api/).){0,120}?请求体示例\s*[:：]?\s*",
    re.IGNORECASE,
)
_FIELD = re.compile(r"[A-Za-z_][a-zA-Z0-9_-]{0,63}")
_TYPES = {bool: "boolean", int: "integer", float: "number", str: "string", dict: "object"}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous JSON object")
    return result


def _reject_constant(_value):
    raise ValueError("Invalid JSON constant")


_JSON = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_reject_constant)


def _kind(value):
    if isinstance(value, list):
        kinds = {_TYPES.get(type(x)) for x in value}
        if len(kinds) == 1 and None not in kinds:
            return next(iter(kinds)) + "[]"
        return "array"
    return _TYPES.get(type(value))


def request_examples(text: str) -> dict[str, dict[str, str]]:
    """Retain only consistent top-level field names and types, never literal sample values."""
    examples = {}
    for line in text.splitlines():
        match = _SAMPLE.match(line)
        if not match:
            continue
        try:
            body, _ = _JSON.raw_decode(line[match.end():match.end() + 4096])
        except (ValueError, RecursionError):
            continue
        if not isinstance(body, dict) or len(body) > 64:
            continue
        fields = {k: kind for k, value in body.items() if _FIELD.fullmatch(k) and (kind := _kind(value))}
        name = match[1].upper() + " " + match[2]
        if name in examples:
            fields = {k: v for k, v in fields.items() if examples[name].get(k) == v}
        if name in examples or len(examples) < 32:
            examples[name] = fields
    return {name: shape for name, shape in examples.items() if shape}


def _request_fields(description):
    """Decode structured descriptions once. Nested keys are not top-level fields."""
    if isinstance(description, str):
        description = description.strip()
        if description.startswith(("{", "[")):
            try:
                description = _JSON.decode(description[:4096])
            except (ValueError, RecursionError):
                # Only flat, unquoted field lists can safely fall back to prose.
                if description.count("{") > 1 or not re.match(r"\{\s*[a-zA-Z_]", description):
                    return None
    if isinstance(description, dict) and description.get("type") == "object":
        properties = description.get("properties")
        if isinstance(properties, dict):
            return properties
    return description


def _scalar_string(description, key):
    """Recognise explicit string fields, without guessing at arbitrary prose."""
    if isinstance(description, dict):
        value = description.get(key)
        if isinstance(value, dict):
            value = value.get("type")
        return isinstance(value, str) and value.strip().lower() in ("str", "string", "字符串")
    if not isinstance(description, str):
        return False
    # Include forms such as field(string) and field(1-4 段首尾相接的字符串).
    quantity = r"\d[\d\-~至 ]{0,9}[段个项条位](?:(?![不非无勿禁])[\u4e00-\u9fff]){0,12}的"
    scalar = rf"(?:(?i:str(?:ing)?)|(?:{quantity})?字符串)"
    pattern = (r"(?<![a-zA-Z0-9_-])" + re.escape(key) + r"""["'\x60]?\s*[:：\(（]\s*["'\x60]?"""
               + scalar + r"""["'\x60]?\s*(?=[,，;；。)）}\n]|$)""")
    return re.search(pattern, description[:4096]) is not None


def bind_examples(designs, examples):
    """Return clear array/string contradictions before publishing the architecture."""
    conflicts = []
    for design in designs:
        if not isinstance(design, dict):
            continue
        design.pop("request_example_types", None)
        method, path = design.get("method"), design.get("path")
        if not isinstance(method, str) or not isinstance(path, str):
            continue
        route = method.strip().upper() + " " + path.strip().split("?", 1)[0]
        fields = examples.get(route)
        if not fields:
            continue
        design["request_example_types"] = fields
        request = _request_fields(design.get("request"))
        for key, kind in fields.items():
            if (kind == "array" or kind.endswith("[]")) and _scalar_string(request, key):
                conflicts.append(f"{route} 的 {key} 应保留 JSON 数组")
    return conflicts
