"""The installer removes only its own retired resource command."""
from pathlib import Path

import pytest

from test_gemini_core_install_boundary import _run_install_payload

# Exact bytes of bin/agentstack-resource as distributed by fork PR #305.
RETIRED_RESOURCE = Path(__file__).parent / "fixtures" / "retired-agentstack-resource.txt"


def test_retired_resource_command_is_removed_only_on_real_payload_install(tmp_path):
    install = tmp_path / "install"
    binary = install / "bin/agentstack-resource"
    binary.parent.mkdir(parents=True)
    previous = RETIRED_RESOURCE.read_bytes()
    binary.write_bytes(previous)
    binary.chmod(0o755)
    neighbor = install / "bin/operator-helper"
    neighbor.write_text("keep operator helper\n")
    lock = install / "runtime/resource-governor/slot-0.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("keep old runtime lock\n")

    dry_run = _run_install_payload(install, dry_run=True)
    assert dry_run.returncode == 0, dry_run.stdout + dry_run.stderr
    assert binary.read_bytes() == previous
    assert [line for line in dry_run.stdout.splitlines() if str(binary) in line] == [
        f"remove retired managed CLI {binary}"
    ]

    actual = _run_install_payload(install)
    assert actual.returncode == 0, actual.stdout + actual.stderr
    assert not binary.exists()
    assert neighbor.read_text() == "keep operator helper\n"
    assert lock.read_text() == "keep old runtime lock\n"
    assert (install / "bin/agentstack-runtime-client").is_file()

    # A fresh payload must not introduce the retired command either.
    fresh = tmp_path / "fresh"
    result = _run_install_payload(fresh)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (fresh / "bin/agentstack-resource").exists()


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_retired_resource_cleanup_preserves_operator_entries(tmp_path, kind):
    install = tmp_path / "install"
    binary = install / "bin/agentstack-resource"
    binary.parent.mkdir(parents=True)
    if kind == "symlink":
        contents = RETIRED_RESOURCE.read_bytes()
        target = tmp_path / "operator-tool"
        target.write_bytes(contents)
        binary.symlink_to(target)
    else:
        contents = b"#!/bin/sh\n# Local operator command\n"
        binary.write_bytes(contents)
        binary.chmod(0o755)

    dry_run = _run_install_payload(install, dry_run=True)
    assert dry_run.returncode == 0, dry_run.stdout + dry_run.stderr
    assert binary.read_bytes() == contents
    assert binary.is_symlink() == (kind == "symlink")
    assert [line for line in dry_run.stdout.splitlines() if str(binary) in line] == [
        f"keep {binary}: does not match the retired managed CLI"
    ]

    actual = _run_install_payload(install)
    assert actual.returncode == 0, actual.stdout + actual.stderr
    assert binary.read_bytes() == contents
    if kind == "symlink":
        assert binary.is_symlink() and binary.readlink() == target
    assert sum(f"preserved {binary}" in line for line in actual.stderr.splitlines()) == 1
