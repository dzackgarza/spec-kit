"""Safe YAML for workflow definitions and run state.

An advance parses the bound definitions many times. libyaml does it several
times faster than PyYAML's Python code and gives the same values, so it is used
wherever PyYAML was built with it.
"""

from __future__ import annotations

from typing import Any

import yaml

Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
Dumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


def safe_load(source: Any) -> Any:
    try:
        return yaml.load(source, Loader=Loader)
    except yaml.MarkedYAMLError as exc:
        if exc.problem == "exceeded maximum nesting depth":
            raise RecursionError(str(exc)) from exc
        raise


def safe_dump(data: Any, stream: Any = None, **options: Any) -> Any:
    return yaml.dump(data, stream, Dumper=Dumper, **options)
