"""Per-project declarations: ``<home>/projects.yaml``, beside ``roles.yaml``.

Shape::

    projects:
      /absolute/path/to/project:
        verify: "<one shell command>"

Keys are absolute project paths, resolved (symlinks, ``..``) at load and matched exactly against
a task's resolved ``cwd``: no globbing, no parent lookup. ``verify`` is the only key. Nothing is
read from a target repo, so a task branch cannot rewrite its own gate. Loaded with the registry
(``src/roles.py``): an invalid file fails the boot, and a hot reload keeps the previous registry.
"""

import os
from pathlib import Path
from typing import Any

import yaml

from src.registry import yaml_problem

_TOP_KEYS = {"projects"}
_PROJECT_KEYS = {"verify"}


def _entry(path: Path, key: Any, value: Any) -> tuple[str, str]:
    if not isinstance(key, str) or not os.path.isabs(key):
        raise ValueError(f"{path}: project key {key!r} must be an absolute path")
    if not isinstance(value, dict):
        raise ValueError(f"{path}: project {key} must be a mapping")
    unknown = sorted(set(value) - _PROJECT_KEYS, key=str)
    if unknown:
        raise ValueError(f"{path}: project {key}: unknown key '{unknown[0]}'")
    if "verify" not in value:
        raise ValueError(f"{path}: project {key}: 'verify' is required")
    command = value["verify"]
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"{path}: project {key}: 'verify' must be a non-empty command")
    return os.path.realpath(key), command


def load_projects(path: Path) -> dict[str, str]:
    """Resolved project path -> its verify command; ``{}`` when the file is absent. Any problem
    is a ValueError naming the file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML: {yaml_problem(exc)}") from None
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: must be a mapping")
    unknown = sorted(set(raw) - _TOP_KEYS, key=str)
    if unknown:
        raise ValueError(f"{path}: unknown key '{unknown[0]}'")
    projects = raw.get("projects") or {}
    if not isinstance(projects, dict):
        raise ValueError(f"{path}: 'projects' must be a mapping of project paths")
    declared: dict[str, str] = {}
    for key, value in projects.items():
        resolved, command = _entry(path, key, value)
        if resolved in declared:
            raise ValueError(f"{path}: project {resolved} is declared twice")
        declared[resolved] = command
    return declared
