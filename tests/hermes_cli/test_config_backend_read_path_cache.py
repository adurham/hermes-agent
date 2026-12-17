"""FileBackend.read_path parses each unchanged config file once and hands out copies.

The gateway reads a profile's config.yaml on every request (``read_yaml_layers`` ->
``read_config_doc`` -> ``FileBackend.read_path``). Since the pure YAML reader replaced the
segfaulting C parser (2026-12-17), an uncached parse of a real profile config costs ~60 ms
under the GIL, so read_path caches the parse on the file's signature.
"""

import os
from pathlib import Path

from hermes_cli.config_backend import FileBackend


def test_read_path_reparses_only_after_the_file_changes(tmp_path, monkeypatch):
    import utils

    path = tmp_path / "config.yaml"
    path.write_text("name: one\n", encoding="utf-8")
    calls = []
    real = utils.fast_safe_load

    def counting(stream):
        calls.append(1)
        return real(stream)

    monkeypatch.setattr(utils, "fast_safe_load", counting)
    FileBackend._READ_PATH_CACHE.clear()

    first = FileBackend.read_path(path)
    second = FileBackend.read_path(path)
    assert first == second == {"name": "one"}
    assert len(calls) == 1

    # The caller owns the dict it gets back: mutating it must not poison the cache.
    second["name"] = "changed"
    assert FileBackend.read_path(path) == {"name": "one"}

    # An atomic replace (fresh inode + ctime, what the config writers do) misses the cache.
    replacement = Path(tmp_path / "config.yaml.new")
    replacement.write_text("name: two\n", encoding="utf-8")
    os.replace(replacement, path)
    assert FileBackend.read_path(path) == {"name": "two"}
    assert len(calls) == 2
