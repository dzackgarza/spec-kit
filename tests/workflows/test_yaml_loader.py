"""The workflow YAML module reads and writes the values that PyYAML's safe subset does."""

from pathlib import Path

import pytest
import yaml

from specify_cli.workflows import _execution, _yaml, engine

ROOT = Path(__file__).resolve().parents[2]
DEFINITIONS = sorted((ROOT / "workflows").rglob("*.yml"))


def test_libyaml_is_used_where_pyyaml_has_it():
    if not yaml.__with_libyaml__:
        pytest.skip("PyYAML was built without libyaml")
    assert _yaml.Loader is yaml.CSafeLoader
    assert _yaml.Dumper is yaml.CSafeDumper
    assert _execution._yaml is engine._yaml is _yaml


@pytest.mark.parametrize("path", DEFINITIONS, ids=lambda path: path.parent.name)
def test_definition_keeps_its_value(path):
    source = path.read_text(encoding="utf-8")
    value = yaml.safe_load(source)
    assert _yaml.safe_load(source) == value
    assert yaml.safe_load(_yaml.safe_dump(value, sort_keys=False)) == value


def test_python_objects_are_refused():
    with pytest.raises(yaml.YAMLError):
        _yaml.safe_load("!!python/object/apply:os.getcwd []")
