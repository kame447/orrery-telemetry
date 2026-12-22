"""Per-child Codex service tier (#324): catalog, spawn request and launcher argv."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sys

import pytest

import dashboard.codex_models as models
import dashboard.server as server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_initial_prompt_argv import _child_scripts, _fake_bin, _task_file  # noqa: E402
from test_spawn_child_parent_lineage import _codex_child, _launched, _spawn  # noqa: E402
from test_spawn_dry_run import preview_env  # noqa: E402,F401

FAST = {"id": "priority", "name": "Fast", "description": "unused"}
MODEL = "gpt-6.1-sol"


def _catalog(home: Path, *, age: int = 0, tiers=(FAST,)) -> None:
    home.mkdir(parents=True, exist_ok=True)
    fetched = datetime.now(timezone.utc) - timedelta(seconds=age)
    rows = [{"slug": MODEL, "visibility": "list", "default_reasoning_level": "low",
             "supported_reasoning_levels": [{"effort": "low"}], "service_tiers": list(tiers)},
            {"slug": "gpt-6-sol", "visibility": "list", "supported_reasoning_levels": []}]
    (home / "models_cache.json").write_text(json.dumps(
        {"fetched_at": fetched.isoformat(), "client_version": "0.160.0", "models": rows}))


@pytest.fixture
def codex_home(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "_LAUNCHER_CHOICES", None)
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)
    monkeypatch.delenv("AGENTSTACK_CODEX_DEFAULT_MODEL", raising=False)
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "install"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(models, "resolve_launcher",
                        lambda: models.LauncherPolicy(binary="/selected/codex", version=(0, 160, 0)))
    monkeypatch.setattr(models, "cli_version", lambda: (0, 160, 0))
    monkeypatch.setattr(models, "refresh_live_catalog", lambda launcher: None)
    return tmp_path / "codex"


def test_picker_offers_only_tiers_listed_by_a_fresh_catalog(codex_home):
    _catalog(codex_home)
    assert models.provider_catalog()["model_service_tiers"] == {
        MODEL: [{"id": "priority", "name": "Fast"}]}
    _catalog(codex_home, age=models.CACHE_TTL_SECONDS + 60)
    assert models.provider_catalog()["model_service_tiers"] == {}
    with pytest.raises(ValueError, match="not listed"):
        models.resolve_service_tier(MODEL, "priority")


@pytest.mark.parametrize("fresh", [False, True])
def test_fresh_mode_does_not_offer_a_tier_it_would_refuse(codex_home, monkeypatch, fresh):
    _catalog(codex_home)
    monkeypatch.setattr(server, "FRESH_MODE", fresh)
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [])
    codex = next(p for p in server.spawn_names_payload(models_only=True)["providers"] if p["id"] == "codex")
    assert codex["model_service_tiers"] == ({} if fresh else {MODEL: [{"id": "priority", "name": "Fast"}]})


def test_live_catalog_keeps_service_tiers(codex_home, tmp_path):
    path = tmp_path / "live.json"
    assert models._save_live_catalog(path, (0, 160, 0), [{
        "model": MODEL, "hidden": False, "defaultReasoningEffort": "low",
        "supportedReasoningEfforts": [{"reasoningEffort": "low"}], "serviceTiers": [FAST]}])
    assert models._read_cache(path, models.time.time())[MODEL].service_tiers == (("priority", "Fast"),)


def _preview(directory, **extra):
    return server.do_spawn({"standalone": True, "name": "Sunny-Curie", "task": "review",
                            "dir": str(directory), "provider": "codex", "model": MODEL,
                            "dry_run": True, **extra})


def test_spawn_request_adds_the_tier_only_when_selected(codex_home, preview_env):
    directory, _ = preview_env
    _catalog(codex_home)
    fast = _preview(directory, service_tier="priority")["argv"]
    plain = _preview(directory)["argv"]
    index = fast.index("--service-tier")
    assert fast[index + 1] == "priority"
    assert fast[:index] + fast[index + 2:] == plain
    assert _preview(directory, service_tier="")["argv"] == plain
    assert _preview(directory, service_tier=None)["argv"] == plain


@pytest.mark.parametrize("extra,error", [
    ({"service_tier": "ultrafast"}, "not listed"),
    ({"service_tier": "fast"}, "not listed"),
    ({"service_tier": "priority", "model": "gpt-6-sol"}, "not listed"),
    ({"service_tier": 1}, "must be a string"),
    ({"service_tier": "priority", "provider": "claude", "model": ""}, "not supported for provider"),
])
def test_spawn_request_refuses_an_unlisted_tier(codex_home, preview_env, extra, error):
    directory, _ = preview_env
    _catalog(codex_home)
    result = _preview(directory, **extra)
    assert result["ok"] is False and error in result["error"]


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("which", [0, 1], ids=["pre-registered", "direct"])
def test_child_codex_argv_carries_only_its_own_tier(tmp_path, shell, which):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    script = _child_scripts()[which]
    argv = {}
    for label, tier in (("fast", "priority"), ("unset", None), ("empty", "")):
        root = tmp_path / label
        root.mkdir()
        argv[label] = _run_with_tier(root, shell, script, tier)
    index = argv["fast"].index("service_tier=priority")
    assert argv["fast"][index - 1] == "-c"
    assert not any("service_tier" in arg for arg in argv["empty"])
    assert argv["empty"] == argv["unset"]
    assert argv["fast"][:index - 1] + argv["fast"][index + 1:] == argv["empty"]


def _run_with_tier(root, shell, script, tier):
    """test_codex_initial_prompt_argv._run_child with a fixed cwd and a tier."""
    import subprocess
    bindir = _fake_bin(root)
    argv_out = root / "argv.json"
    workdir = root.parent / "work"
    workdir.mkdir(exist_ok=True)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(root), "ARGV_OUT": str(argv_out),
        "AGENTSTACK_CODEX_BIN": str(bindir / "codex"), "AGENTSTACK_CODEX_MODEL": MODEL,
        "AGENTSTACK_CODEX_EFFORT": "low", "AGENTSTACK_CODEX_APPROVAL": "--ask-for-approval never",
        "AGENTSTACK_CODEX_NETWORK_FLAGS": "", "AGENTSTACK_CODEX_ADD_DIRS_RESOLVED": "",
        "AGENTSTACK_HOOKS_DIR": str(root / "hooks"), "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_CODEX_PROMPT_FILE": str(_task_file(root, "task")),
        "AGENTSTACK_LAUNCH_WORK_DIR": str(workdir),
        "AGENTSTACK_LAUNCH_PROJECT_KEY": "fixture-mail-namespace",
        "AGENTSTACK_LAUNCH_EXTRA_PROTECTED_ROOTS": "",
        "AGENTSTACK_LAUNCH_CONTEXT_HELPER": str(
            Path(__file__).resolve().parents[1] / "hooks" / "project-context.sh"),
    }
    if tier is not None:
        env["AGENTSTACK_CODEX_SERVICE_TIER"] = tier
    result = subprocess.run([shell, "-c", script], cwd=workdir, env=env,
                            capture_output=True, text=True, timeout=60)
    assert argv_out.exists(), result.stderr
    return json.loads(argv_out.read_text(encoding="utf-8"))


@pytest.mark.parametrize("tier", ["priority", ""])
def test_launcher_hands_a_listed_tier_to_the_child_session(tmp_path, tier):
    env, args = _codex_child(tmp_path, "PeachFermi")
    env["CODEX_HOME"] = str(tmp_path / "catalog")
    env.pop("AGENTSTACK_CODEX_MODELS", None)
    _catalog(tmp_path / "catalog")
    if tier:
        args[args.index("--codex") + 1:args.index("--codex") + 1] = ["--model", MODEL, "--service-tier", tier]
    result = _spawn(env, args)
    assert result.returncode == 0, result.stderr
    log = Path(env["FAKE_TMUX_LOG"]).read_text(encoding="utf-8")
    assert f"AGENTSTACK_CODEX_SERVICE_TIER={tier}\x1c" in log


@pytest.mark.parametrize("flags,error", [
    (["--codex", "--model", MODEL, "--service-tier", "ultrafast"], "not listed"),
    (["--model", "sonnet", "--service-tier", "priority"], "requires --codex"),
])
def test_launcher_refuses_a_tier_before_starting_the_child(tmp_path, flags, error):
    env, args = _codex_child(tmp_path, "PeachFermi")
    env["CODEX_HOME"] = str(tmp_path / "catalog")
    env.pop("AGENTSTACK_CODEX_MODELS", None)
    _catalog(tmp_path / "catalog")
    at = args.index("--codex")
    args[at:at + 1] = flags
    result = _spawn(env, args)
    assert result.returncode != 0 and error in result.stderr, result.stderr
    assert not _launched(env)
