"""Tests for src/projects.py: the per-project declarations in ``<home>/projects.yaml``."""

import json
import logging
import os
import shutil
from pathlib import Path

import pytest

from src.config import Settings
from src.projects import load_projects
from src.roles import load_registry, registry_signature

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "projects.yaml"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return path


def test_no_file_declares_nothing(tmp_path: Path) -> None:
    assert load_projects(tmp_path / "projects.yaml") == {}


def test_empty_file_and_empty_projects_declare_nothing(tmp_path: Path) -> None:
    assert load_projects(write(tmp_path, "")) == {}
    assert load_projects(write(tmp_path, "projects:\n")) == {}


def test_matching_entry_maps_the_resolved_path_to_its_command(tmp_path: Path) -> None:
    project = tmp_path / "app"
    project.mkdir()
    link = tmp_path / "app-link"
    link.symlink_to(project)
    path = write(
        tmp_path,
        "projects:\n"
        f"  {link}:\n"
        "    verify: \"make check && echo 'done'\"\n"
        f"  {tmp_path / 'other'}:\n"
        "    verify: make other\n",
    )
    assert load_projects(path) == {
        os.path.realpath(project): "make check && echo 'done'",
        os.path.realpath(tmp_path / "other"): "make other",
    }


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({"projects": {"relative/app": {"verify": "make"}}}, "absolute"),
        ({"projects": {"/srv/app": {"verify": "make", "fresh": "make -B"}}}, "unknown key 'fresh'"),
        ({"projects": {"/srv/app": {"verify": ""}}}, "non-empty"),
        ({"projects": {"/srv/app": {"verify": "   "}}}, "non-empty"),
        ({"projects": {"/srv/app": {"verify": 3}}}, "non-empty"),
        ({"projects": {"/srv/app": {}}}, "'verify' is required"),
        ({"projects": {"/srv/app": "make"}}, "mapping"),
        ({"projects": ["/srv/app"]}, "mapping"),
        ({"projects": {}, "extra": 1}, "unknown key 'extra'"),
        (["projects"], "mapping"),
        ({"projects": {"/srv/app": {"verify": "a"}, "/srv/./app": {"verify": "b"}}}, "twice"),
    ],
)
def test_invalid_declarations_are_refused(tmp_path: Path, data: object, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        load_projects(write(tmp_path, data))


def test_invalid_yaml_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid YAML"):
        load_projects(write(tmp_path, "projects: {a: [\n"))


# -- part of the registry load --------------------------------------------------------------
def _home(tmp_path: Path) -> Settings:
    shutil.copytree(EXAMPLES / "agents", tmp_path / "agents")
    shutil.copy(EXAMPLES / "roles.yaml", tmp_path / "roles.yaml")
    return Settings(home=tmp_path, auth_disabled=True)


def test_registry_load_carries_the_declarations_on_the_roles(tmp_path: Path) -> None:
    settings = _home(tmp_path)
    write(tmp_path, {"projects": {"/srv/app": {"verify": "make check"}}})
    _, roles = load_registry(settings, logging.getLogger("test-projects"))
    assert roles is not None and roles.projects == {"/srv/app": "make check"}


def test_registry_load_without_projects_file_declares_nothing(tmp_path: Path) -> None:
    _, roles = load_registry(_home(tmp_path), logging.getLogger("test-projects"))
    assert roles is not None and roles.projects == {}


def test_registry_load_refuses_an_invalid_projects_file(tmp_path: Path) -> None:
    settings = _home(tmp_path)
    write(tmp_path, {"projects": {"app": {"verify": "make"}}})
    with pytest.raises(ValueError, match="projects.yaml"):
        load_registry(settings, logging.getLogger("test-projects"))


def test_registry_signature_changes_with_the_projects_file(tmp_path: Path) -> None:
    settings = _home(tmp_path)
    before = registry_signature(settings)
    write(tmp_path, {"projects": {}})
    assert registry_signature(settings) != before
