"""Offline stage-preparation tests. No provider, network or real source tree."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stage_manifest", ROOT / "bench/stage_manifest.py")
sm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sm)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _fixture():
    data = {"source/a": b"one", "source/b": b"two"}
    pin = {"commit": "a" * 40, "tree": "b" * 40,
           "files": {path: (sm._blob_id(body), len(body)) for path, body in data.items()}}
    fixture = b'{"schema":"synthetic-input","body":"fixture, not a provider record"}\n'
    oracle = b'{"synthetic":"answer kept separately"}\n'
    return pin, data, fixture, oracle


def test_public_stage_pins_and_preparation_are_distinct_from_measurement():
    assert list(sm.PINS) == ["B", "C1", "C2", "C3"]
    assert [sm.PINS[s]["commit"] for s in sm.PINS] == [
        "87fd1b48f400063a9c59eee53da683d0186bae6f",
        "d2429ec98f64f6501536b24431afc51f668a25d0",
        "02f67e4afdd5513d6e2f5161c3d98c53849d0f93",
        "607f159a05ff6b3b69fdd6046997ebb0a40a9e2d",
    ]
    assert [sm.PINS[s]["tree"] for s in sm.PINS] == [
        "7c7e6afdc648fc8b920296b625b47adb07a44a01",
        "ed6bafa93ab8efac2f0aa00e2972aa59e20e8ffc",
        "822647e228c22737ccbffa845bad57049fdb0a1b",
        "6465cd1539f89dc951703b94cd1567ea8569c178",
    ]
    for before, after, count in (("B", "C1", 2), ("C1", "C2", 2), ("C2", "C3", 1)):
        a, b = sm.PINS[before]["files"], sm.PINS[after]["files"]
        assert a.keys() == b.keys() and len(a) == 7
        assert sum(a[p] != b[p] for p in a) == count
    for stage, pin in sm.PINS.items():
        result = sm._report(stage, pin)
        assert result["condition"] == ("B-recreated" if stage == "B" else stage)
        assert result["baseline"] == "recreated" and result["source"]["status"] == "unchecked"
        assert result["preparation_status"] == "hold"
        assert result["effective_build"] is result["exposure"] is None
        assert result["measurement_status"] == "not_measured"


def test_exact_offline_checks_do_not_certify_runtime_or_exposure():
    pin, data, fixture, oracle = _fixture()
    result = sm._report("B", pin, declared_commit=pin["commit"], declared_tree=pin["tree"],
                        supplied=data, fixture=fixture, fixture_sha256=_digest(fixture),
                        oracle=oracle, oracle_sha256=_digest(oracle))
    assert result["preparation_status"] == "checks_match"
    assert result["source"] == {"status": "target_files_match", "declared_identity": "match",
                                "checks": dict.fromkeys(data, "match")}
    assert result["fixture"] == {"status": "match", "sha256": _digest(fixture)}
    assert result["oracle"] == {"status": "match", "sha256": _digest(oracle)}
    assert result["effective_build"] is result["exposure"] is None
    assert result["measurement_status"] == "not_measured"
    assert "fixture, not a provider record" not in json.dumps(result)
    assert "answer kept separately" not in json.dumps(result)


@pytest.mark.parametrize("case", ["wrong-tree", "wrong-commit", "missing-file", "changed-file",
                                  "wrong-input", "missing-input", "wrong-oracle", "same-input-oracle"])
def test_incomplete_or_mismatched_preparation_stays_hold(case):
    pin, data, fixture, oracle = _fixture()
    opts = dict(declared_commit=pin["commit"], declared_tree=pin["tree"], supplied=data,
                fixture=fixture, fixture_sha256=_digest(fixture),
                oracle=oracle, oracle_sha256=_digest(oracle))
    if case == "wrong-tree":
        opts["declared_tree"] = "c" * 40
    elif case == "wrong-commit":
        opts["declared_commit"] = "c" * 40
    elif case == "missing-file":
        data.pop("source/a")
    elif case == "changed-file":
        data["source/a"] = b"ONE"  # Same length, different blob.
    elif case == "wrong-input":
        opts["fixture_sha256"] = "0" * 64
    elif case == "missing-input":
        opts["fixture"] = None
    elif case == "wrong-oracle":
        opts["oracle_sha256"] = "0" * 64
    else:
        opts["oracle"], opts["oracle_sha256"] = fixture, _digest(fixture)
    result = sm._report("C1", pin, **opts)
    assert result["preparation_status"] == "hold"
    assert result["effective_build"] is result["exposure"] is None
    assert result["measurement_status"] == "not_measured"
    if case in ("wrong-tree", "wrong-commit"):
        assert result["source"]["declared_identity"] == "mismatch"
    elif case in ("missing-file", "changed-file"):
        assert result["source"]["checks"]["source/a"] == (
            "unavailable" if case == "missing-file" else "mismatch")
    elif case in ("wrong-input", "missing-input"):
        assert result["fixture"]["sha256"] is None
    else:
        assert result["oracle"]["sha256"] is None


def test_describe_never_reads_files(monkeypatch, capsys):
    monkeypatch.setattr(sm, "_read_absolute", lambda path: pytest.fail("unexpected file read"))
    assert sm.main(["describe", "C3"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["stage"] == "C3"
    assert result["source"]["status"] == "unchecked"
    assert result["preparation_status"] == "hold"


def test_verify_reads_only_explicit_selected_files(monkeypatch, capsys):
    pin, data, fixture, oracle = _fixture()
    monkeypatch.setitem(sm.PINS, "B", pin)
    reads = []
    supplied = {"/isolated/" + path: body for path, body in data.items()}
    supplied.update({"/explicit/model-input.json": fixture, "/explicit/oracle.json": oracle})

    def reader(path):
        reads.append(str(path))
        return supplied[str(path)]

    monkeypatch.setattr(sm, "_read_absolute", reader)
    argv = ["verify", "B", "--source-root", "/isolated",
            "--declared-commit", pin["commit"], "--declared-tree", pin["tree"],
            "--fixture", "/explicit/model-input.json", "--fixture-sha256", _digest(fixture),
            "--oracle", "/explicit/oracle.json", "--oracle-sha256", _digest(oracle)]
    assert sm.main(argv) == 0
    raw = capsys.readouterr().out
    assert set(reads) == set(supplied) and len(reads) == len(supplied)
    assert "/isolated" not in raw and "/explicit" not in raw
    assert json.loads(raw)["measurement_status"] == "not_measured"


def test_verify_rejects_relative_input_before_reading(monkeypatch):
    monkeypatch.setattr(sm, "_read_absolute", lambda path: pytest.fail("unexpected file read"))
    pin = sm.PINS["C1"]
    with pytest.raises(SystemExit) as exc:
        sm.main(["verify", "C1", "--source-root", "relative",
                 "--declared-commit", pin["commit"], "--declared-tree", pin["tree"],
                 "--fixture", "/explicit/input", "--fixture-sha256", "a" * 64,
                 "--oracle", "/explicit/oracle", "--oracle-sha256", "b" * 64])
    assert exc.value.code == 2


@pytest.mark.skipif(
    not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
    or os.open not in os.supports_dir_fd,
    reason="POSIX descriptor safety unavailable",
)
def test_real_reader_accepts_only_bounded_regular_files(tmp_path):
    root = tmp_path.resolve()
    regular = root / "regular"
    regular.write_bytes(b"synthetic")
    assert sm._read_absolute(regular) == b"synthetic"
    leaf = root / "leaf"
    leaf.symlink_to(regular)
    assert sm._read_absolute(leaf) is None
    directory = root / "actual"
    directory.mkdir()
    (directory / "inside").write_bytes(b"synthetic")
    alias = root / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    assert sm._read_absolute(alias / "inside") is None
    large = root / "large"
    large.write_bytes(b"x" * (sm.MAX_BYTES + 1))
    assert sm._read_absolute(large) is None
    assert sm._read_absolute(root / "absent") is None
    assert sm._read_absolute(Path("relative")) is None
    if hasattr(os, "mkfifo"):
        fifo = root / "fifo"
        os.mkfifo(fifo)
        assert sm._read_absolute(fifo) is None
