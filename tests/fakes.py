"""Scripted fake chat model for Part 2 tests. Keyed by the Pydantic schema name the caller asks for.
A value is returned as-is; a callable receives the parsed JSON payload; a list is consumed in order."""
import json


class ScriptedLLM:
    def __init__(self, responses: dict):
        self.r = dict(responses)
        self.calls: list[str] = []
        self._schema = None

    def with_structured_output(self, schema):
        self._schema = schema
        return self

    def invoke(self, msgs, config=None):
        name = self._schema.__name__
        self.calls.append(name)
        spec = self.r.get(name)
        if spec is None:
            raise AssertionError(f"unexpected LLM call: {name}")
        if isinstance(spec, list):
            spec = spec.pop(0) if len(spec) > 1 else spec[0]
        if callable(spec):
            return spec(json.loads(msgs[1][1]))
        return spec

    def count(self, name: str) -> int:
        return self.calls.count(name)
