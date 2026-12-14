"""A small JSON Schema checker for ``schema.json``, stdlib only.

``schema.json`` is the published contract, and it is the one source of truth for the
sidecar's shape: this module walks it rather than restating it in Python, so the two
cannot drift. It implements only the keywords ``schema.json`` uses and refuses a schema
that uses any other, so adding a keyword without teaching it here fails loudly instead
of being skipped. ``tests/test_sidecar.py`` checks it against the ``jsonschema`` package
on the examples and on a set of broken documents.

Errors come back as ``(path, message)`` pairs, the path in JSON Pointer form
(``/regions/root/faces/0/fingerprint/area``)."""
from __future__ import annotations

import math
import re

_ANNOTATIONS = {"$schema", "$id", "title", "description"}
_KNOWN = _ANNOTATIONS | {
    "$ref", "$defs", "type", "required", "properties", "additionalProperties",
    "propertyNames", "enum", "const", "pattern", "minLength", "minimum",
    "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems", "items", "oneOf",
}


def _ptr(path: tuple) -> str:
    return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in path) \
        if path else ""


def _is_type(value, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if isinstance(value, bool):
        return False
    if name == "number":
        return isinstance(value, (int, float)) and math.isfinite(value)
    if name == "integer":
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    raise ValueError(f"schema uses type {name!r}, which this checker does not implement")


def _same(a, b) -> bool:
    """JSON equality: 1 == 1.0, but True is not 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


class Checker:
    def __init__(self, schema: dict):
        self.schema = schema
        self._audit(schema, ())

    def _audit(self, node, path):
        """Refuse a schema keyword this checker would otherwise skip."""
        if not isinstance(node, dict):
            raise ValueError(f"schema at {_ptr(path)} is not an object")
        unknown = set(node) - _KNOWN
        if unknown:
            raise ValueError(f"schema at {_ptr(path)} uses {sorted(unknown)}, "
                             "which this checker does not implement")
        for k in ("properties", "$defs"):
            for name, sub in node.get(k, {}).items():
                self._audit(sub, path + (k, name))
        for k in ("items", "propertyNames", "additionalProperties"):
            if isinstance(node.get(k), dict):
                self._audit(node[k], path + (k,))
        for i, sub in enumerate(node.get("oneOf", ())):
            self._audit(sub, path + ("oneOf", i))

    def _resolve(self, ref: str) -> dict:
        if not ref.startswith("#/"):
            raise ValueError(f"only local $ref is supported, got {ref!r}")
        node = self.schema
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def errors(self, instance) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        self._check(instance, self.schema, (), out)
        return out

    def _check(self, value, schema: dict, path: tuple, out: list) -> None:
        if "$ref" in schema:
            self._check(value, self._resolve(schema["$ref"]), path, out)
        if "oneOf" in schema:
            self._one_of(value, schema["oneOf"], path, out)
        if "const" in schema and not _same(value, schema["const"]):
            out.append((_ptr(path), f"must be {schema['const']!r}"))
            return
        if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
            out.append((_ptr(path), f"must be one of {schema['enum']!r}, got {value!r}"))
            return
        if "type" in schema:
            types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_is_type(value, t) for t in types):
                out.append((_ptr(path), f"must be {' or '.join(types)}, "
                                        f"got {type(value).__name__}"))
                return
        if isinstance(value, str):
            if len(value) < schema.get("minLength", 0):
                out.append((_ptr(path), f"must be at least {schema['minLength']} long"))
            if "pattern" in schema and not re.search(schema["pattern"], value):
                out.append((_ptr(path), f"{value!r} does not match {schema['pattern']}"))
        if _is_type(value, "number"):
            if "minimum" in schema and value < schema["minimum"]:
                out.append((_ptr(path), f"must be >= {schema['minimum']}, got {value}"))
            if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
                out.append((_ptr(path), f"must be > {schema['exclusiveMinimum']}, "
                                        f"got {value}"))
            if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
                out.append((_ptr(path), f"must be < {schema['exclusiveMaximum']}, "
                                        f"got {value}"))
        if isinstance(value, list):
            if len(value) < schema.get("minItems", 0):
                out.append((_ptr(path), f"needs at least {schema['minItems']} items, "
                                        f"has {len(value)}"))
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                out.append((_ptr(path), f"allows at most {schema['maxItems']} items, "
                                        f"has {len(value)}"))
            if "items" in schema:
                for i, item in enumerate(value):
                    self._check(item, schema["items"], path + (i,), out)
        if isinstance(value, dict):
            for key in schema.get("required", ()):
                if key not in value:
                    out.append((_ptr(path), f"missing required {key!r}"))
            props = schema.get("properties", {})
            extra = schema.get("additionalProperties", True)
            for key, sub in value.items():
                if "propertyNames" in schema:
                    self._check(key, schema["propertyNames"], path + (key,), out)
                if key in props:
                    self._check(sub, props[key], path + (key,), out)
                elif extra is False:
                    out.append((_ptr(path), f"unknown key {key!r}"))
                elif isinstance(extra, dict):
                    self._check(sub, extra, path + (key,), out)

    def _one_of(self, value, branches: list, path: tuple, out: list) -> None:
        results = []
        for branch in branches:
            errs: list = []
            self._check(value, branch, path, errs)
            results.append(errs)
        passing = [i for i, errs in enumerate(results) if not errs]
        if len(passing) == 1:
            return
        if len(passing) > 1:
            out.append((_ptr(path), f"matches {len(passing)} alternatives; it must match "
                                    "exactly one"))
            return
        # None passed: report the branch the document was evidently aiming at.
        pick = self._intended(value, branches)
        if pick is not None:
            out.extend(results[pick])
        else:
            out.append((_ptr(path), "matches none of the allowed forms"))

    def _intended(self, value, branches: list) -> int | None:
        if not isinstance(value, dict):
            typed = [i for i, b in enumerate(branches)
                     if "type" in b and _is_type(value, b["type"])]
            return typed[0] if len(typed) == 1 else None
        tagged = [i for i, b in enumerate(branches)
                  if _same(value.get("type"), b.get("properties", {}).get("type", {})
                           .get("const", object()))]
        if len(tagged) == 1:
            return tagged[0]
        if any(b.get("properties", {}).get("type", {}).get("const") for b in branches):
            return None     # a tagged union with an unknown or missing tag
        # Otherwise the branch whose required keys the document has most of.
        score = {i: sum(k in value for k in b.get("required", ()))
                 for i, b in enumerate(branches) if b.get("type") == "object"}
        if not score:
            return None
        best = max(score.values())
        top = [i for i, s in score.items() if s == best]
        return top[0] if len(top) == 1 else None
