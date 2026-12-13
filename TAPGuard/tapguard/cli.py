from __future__ import annotations
import argparse, json
from .io import load_scenario
from .explorer import execute_nominal, explore


def _as_json(res):
    return {
        "safe_within_bound": res.safe_within_bound,
        "explored_states": res.explored_states,
        "violation": None if not res.violation else {
            "kind": res.violation.kind,
            "message": res.violation.message,
            "trace": list(res.violation.trace),
        },
    }


def main():
    p = argparse.ArgumentParser(description="TAPGuard bounded verifier")
    p.add_argument("scenario")
    p.add_argument("--bound", type=int, default=None, help="action bound; default: complete bound |E|")
    p.add_argument("--nominal", action="store_true", help="check only listed order")
    args = p.parse_args()
    cfg, acts = load_scenario(args.scenario)
    fn = execute_nominal if args.nominal else explore
    bound = len(acts) if args.bound is None else args.bound
    res = fn(acts, bound, cfg.get("approval_ttl", 30))
    print(json.dumps(_as_json(res), indent=2))


if __name__ == "__main__":
    main()
