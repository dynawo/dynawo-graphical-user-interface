#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Built-in versions and in-place replacement of a downloaded version."""

import os

import pytest

from backend.version_install import is_builtin, staging_dir, swap_in


@pytest.fixture
def image(tmp_path):
    """An image-like preinstalled folder holding 'master', with one file."""
    base = tmp_path / "opt" / "dynawo-preinstalled"
    (base / "master").mkdir(parents=True)
    (base / "master" / "dynawo.sh").write_text("old")
    return base


@pytest.fixture
def versions(tmp_path):
    """The folder the app scans for Linux versions."""
    d = tmp_path / "dynawo_versions" / "Linux"
    d.mkdir(parents=True)
    return d


def _staged_copy(version_dir, content="new"):
    staged = staging_dir(str(version_dir))
    os.makedirs(staged)
    with open(os.path.join(staged, "dynawo.sh"), "w") as fh:
        fh.write(content)
    return staged


# ── is_builtin ────────────────────────────────────────────────────────────────

def test_builtin_when_the_image_ships_the_version(monkeypatch, image):
    monkeypatch.setenv("DYNAWO_PREINSTALLED_DIR", str(image))
    assert is_builtin("dynawo", "Linux", "master")


def test_not_builtin_when_the_image_does_not_ship_it(monkeypatch, image):
    monkeypatch.setenv("DYNAWO_PREINSTALLED_DIR", str(image))
    assert not is_builtin("dynawo", "Linux", "1.7.0")


def test_not_builtin_for_another_os(monkeypatch, image):
    monkeypatch.setenv("DYNAWO_PREINSTALLED_DIR", str(image))
    assert not is_builtin("dynawo", "Windows", "master")


def test_nothing_builtin_outside_docker(monkeypatch):
    monkeypatch.delenv("DYNAWO_PREINSTALLED_DIR", raising=False)
    assert not is_builtin("dynawo", "Linux", "master")


def test_each_kind_reads_its_own_folder(monkeypatch, image):
    monkeypatch.setenv("DYNAWO_PREINSTALLED_DIR", str(image))
    monkeypatch.delenv("DYNAFLOW_PREINSTALLED_DIR", raising=False)
    assert not is_builtin("dynaflow", "Linux", "master")


@pytest.mark.parametrize("name", ["", "..", ".hidden", "a/b", "../master"])
def test_names_leaving_the_folder_are_refused(monkeypatch, image, name):
    monkeypatch.setenv("DYNAWO_PREINSTALLED_DIR", str(image))
    with pytest.raises(ValueError):
        is_builtin("dynawo", "Linux", name)


# ── staging_dir ───────────────────────────────────────────────────────────────

def test_staging_dir_is_a_hidden_sibling(versions):
    staged = staging_dir(str(versions / "master"))
    assert staged == str(versions / ".master.update")
    assert not os.path.exists(staged)


def test_staging_dir_clears_a_leftover(versions):
    leftover = versions / ".master.update"
    leftover.mkdir()
    (leftover / "partial.zip").write_text("x")
    staging_dir(str(versions / "master"))
    assert not leftover.exists()


# ── swap_in ───────────────────────────────────────────────────────────────────

def test_link_to_the_image_is_replaced_and_the_image_untouched(image, versions):
    target = versions / "master"
    target.symlink_to(image / "master")
    swap_in(_staged_copy(target), str(target))
    assert not target.is_symlink()
    assert (target / "dynawo.sh").read_text() == "new"
    assert (image / "master" / "dynawo.sh").read_text() == "old"


def test_marked_folder_of_links_is_replaced_and_the_image_untouched(image, versions):
    # master_omc: a real folder marked .from-image, holding links to the image
    # and a ddb of compiled models.
    target = versions / "master"
    target.mkdir()
    (target / ".from-image").touch()
    (target / "dynawo.sh").symlink_to(image / "master" / "dynawo.sh")
    (target / "ddb").mkdir()
    (target / "ddb" / "MyModel.so").write_text("compiled")
    swap_in(_staged_copy(target), str(target))
    assert not (target / ".from-image").exists()
    assert not (target / "ddb").exists()
    assert (target / "dynawo.sh").read_text() == "new"
    assert (image / "master" / "dynawo.sh").read_text() == "old"


def test_downloaded_folder_is_replaced(versions):
    target = versions / "1.7.0"
    target.mkdir()
    (target / "dynawo.sh").write_text("old")
    (target / "stale.txt").write_text("x")
    swap_in(_staged_copy(target), str(target))
    assert (target / "dynawo.sh").read_text() == "new"
    assert not (target / "stale.txt").exists()


def test_no_leftover_after_a_swap(image, versions):
    target = versions / "master"
    target.symlink_to(image / "master")
    swap_in(_staged_copy(target), str(target))
    assert sorted(p.name for p in versions.iterdir()) == ["master"]


def test_missing_target_is_created(versions):
    target = versions / "master"
    swap_in(_staged_copy(target), str(target))
    assert (target / "dynawo.sh").read_text() == "new"


@pytest.mark.parametrize("make_staged", [False, True])
def test_nothing_downloaded_leaves_the_target(image, versions, make_staged):
    target = versions / "master"
    target.symlink_to(image / "master")
    staged = staging_dir(str(target))
    if make_staged:
        os.makedirs(staged)  # empty: extraction never ran
    with pytest.raises(FileNotFoundError):
        swap_in(staged, str(target))
    assert target.is_symlink()
    assert (target / "dynawo.sh").read_text() == "old"


def test_failed_rename_puts_the_old_target_back(monkeypatch, image, versions):
    target = versions / "master"
    target.symlink_to(image / "master")
    staged = _staged_copy(target)
    real_rename = os.rename

    def failing_rename(src, dst):
        if src == staged:
            raise OSError("disk full")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", failing_rename)
    with pytest.raises(OSError):
        swap_in(staged, str(target))
    assert target.is_symlink()
    assert (target / "dynawo.sh").read_text() == "old"
