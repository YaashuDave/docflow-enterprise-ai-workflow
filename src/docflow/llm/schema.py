"""Pydantic model -> strict JSON Schema `response_format` (OpenAI/Azure structured outputs, vLLM guided JSON).

Constrained decoding removes a whole class of failures (malformed JSON, missing keys,
invented enum values) before any accuracy is measured. Strict mode requires every property
to be listed as required and `additionalProperties: false`; optionality is expressed as a
nullable type instead, so "not in the document" is still representable.
"""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel

_DROP = {"default", "title", "examples"}


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = copy.deepcopy(defs[node["$ref"].split("/")[-1]])
            extra = {k: v for k, v in node.items() if k != "$ref" and k not in _DROP}
            return walk({**target, **extra})
        out = {k: walk(v) for k, v in node.items() if k not in _DROP}
        if "properties" in out:
            out["type"] = "object"
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(raw)


def response_format(model: type[BaseModel], name: str | None = None) -> dict[str, Any]:
    return {"type": "json_schema",
            "json_schema": {"name": name or model.__name__, "strict": True, "schema": strict_schema(model)}}
