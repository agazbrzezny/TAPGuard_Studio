from __future__ import annotations
import json
from pathlib import Path
from .actions import Action
from .wellformed import validate_actions


def _validate(actions):
    validate_actions(actions)


def compile_policy_annotations(actions, trusted_verifiers):
    """Compile scenario policy into immutable action annotations.

    ``trusted_verifier`` is intentionally not an authority assertion supplied by
    an action. It is derived from the scenario-level ``TrustedVerifiers`` set.
    The compiled bit keeps the source/A-TIIS/SMT core API compact while the
    policy remains the source of trust.
    """
    from dataclasses import replace
    tv = frozenset(trusted_verifiers)
    return tuple(
        replace(a, trusted_verifier=(a.actor in tv)) if a.kind == "verify_data" else a
        for a in actions
    )


def load_scenario(path):
    obj = json.loads(Path(path).read_text())
    acts = []
    legacy_key = obj.get("requires_trusted_key")
    raw_trusted_verifiers = obj.get("trusted_verifiers", [])
    if not isinstance(raw_trusted_verifiers, list):
        raise ValueError("trusted_verifiers must be a list of non-empty actor names")
    trusted_verifiers = frozenset(raw_trusted_verifiers)
    if "approval_ttl" in obj and (type(obj["approval_ttl"]) is not int or obj["approval_ttl"] < 0):
        raise ValueError("approval_ttl must be a non-negative JSON integer")
    if not all(isinstance(x, str) and x for x in trusted_verifiers):
        raise ValueError("trusted_verifiers must be a list of non-empty actor names")
    for raw in obj["actions"]:
        if "trusted_verifier" in raw:
            raise ValueError(
                "trusted_verifier is a compiled policy annotation; "
                "declare actors in the scenario-level trusted_verifiers list"
            )
        x = dict(raw)
        # Reject invalid JSON field types before dataclass construction: Python's
        # type annotations do not perform runtime validation (bool("false") is True).
        boolean_fields = ("trusted", "verified", "critical")
        integer_fields = ("delay", "ttl", "depth_left")
        string_fields = ("name", "actor", "kind", "obj", "delegatee", "tool",
                         "operation", "parent_cap", "cap_id", "source", "key", "value")
        sequence_fields = ("scope", "requires", "uses_data")
        for field in boolean_fields:
            if field in x and type(x[field]) is not bool:
                raise ValueError(f"action {x.get('name', '<unnamed>')}: {field} must be a JSON boolean")
        for field in integer_fields:
            if field in x and x[field] is not None and type(x[field]) is not int:
                raise ValueError(f"action {x.get('name', '<unnamed>')}: {field} must be a JSON integer")
        for field in string_fields:
            if field in x and not isinstance(x[field], str):
                raise ValueError(f"action {x.get('name', '<unnamed>')}: {field} must be a JSON string")
        for field in sequence_fields:
            if field in x and (not isinstance(x[field], list) or
                               any(not isinstance(v, str) for v in x[field])):
                raise ValueError(f"action {x.get('name', '<unnamed>')}: {field} must be a list of strings")
        if "scope" in x:
            x["scope"] = frozenset(x["scope"])
        if "requires" in x:
            x["requires"] = tuple(x["requires"])
        if "uses_data" in x:
            x["uses_data"] = tuple(x["uses_data"])
        # Backward compatibility with legacy scenarios.
        if legacy_key and x.get("kind") == "commit" and "uses_data" not in x:
            x["uses_data"] = (legacy_key,)
            x["critical"] = True
        acts.append(Action(**x))
    acts = compile_policy_annotations(acts, trusted_verifiers)
    _validate(acts)
    return obj, list(acts)
