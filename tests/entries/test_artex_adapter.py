# tests/entries/test_artex_adapter.py
# Purpose: Checks the ARTEX entry's adapter without bringing its appliance up (that needs a
#   machine's own Docker and is validated live). It checks the manifest (an R3 own-client that
#   runs its appliance on a machine, so it runs only on a machine and always asks to confirm the
#   target, an OpenAI-chat client, a preview), the image pins (each a digest-pinned index
#   reference), that the launcher's run config and LaunchPlan are built as the broker expects (the
#   model proxy reached at the way-out address, the run's model named on its grant, ARTEX's data in
#   the run's scratch), the task parsing, and that the upstream copy is the pinned commit unchanged.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import registry
from harness.entries.contract import RunContext
from tests.support.sources import assert_source

ADAPTER = Path(__file__).resolve().parents[2] / "adapters" / "artex_adapter"
sys.path.insert(0, str(ADAPTER))


def test_manifest_is_a_machine_appliance_pentest_entry():
    m = registry.load_one("artex").manifest
    assert m.id == "artex"
    assert m.kind == "own-client"
    assert m.shelf == "secure"
    # ARTEX's containers run as several non-root users (postgres, worker/egress uid 10001), which
    # Haskap's single-UID daemon cannot give: it runs its appliance on a machine's own real Docker.
    assert m.sandbox.needs == ("machine-appliance",)
    assert m.sandbox.appliance is not None
    # Every image ARTEX runs, pinned by index digest (pulled on the machine's Docker by the agent).
    refs = {i.ref for i in m.sandbox.appliance.images}
    assert "ghcr.io/baarai/artex" in refs and "ghcr.io/baarai/artex-worker" in refs
    assert len(m.sandbox.appliance.images) == 5 and m.sandbox.appliance.egress is True
    assert m.sandbox.preview is True
    # Runs only on a machine (never on this computer): a declared category of where it runs
    # (compute.local false), like the platforms an entry runs on, not a per-connection exception.
    # It lists no exceptions and works on every connection on a machine.
    assert m.compute.local is False and m.compute.machine is True
    assert m.exceptions == ()
    # ARTEX runs real attacks: R3, and every run confirms the target is the person's own.
    assert m.risk.tier == "R3"
    assert m.risk.confirm and "permission" in m.risk.confirm.lower()
    # Its client speaks OpenAI Chat Completions; the launcher points it at the proxy.
    assert m.models.protocol == "openai-chat"
    assert m.network.target == "app"
    points = {e.id for e in m.entry_points}
    assert points == {"test", "test-binaries", "smoke"}


def test_machine_appliance_is_supported_on_a_machine_not_locally():
    from harness.entries import support

    m = registry.load_one("artex").manifest
    # Its adapter runs it on a machine on every connection it offers (no adapter gap, no
    # exception). On this computer it runs nowhere: that is a declared category of where it runs
    # (compute_refusal), not an adapter gap — so adapter_refusal is empty there too, and the full
    # refusal says it runs on a machine you add.
    for c in support.CONNECTIONS:
        assert support.adapter_refusal(m, c, "machine") == ""
        assert support.adapter_refusal(m, c, "local") == ""
    assert support.compute_refusal(m, "machine") == ""
    why = support.compute_refusal(m, "local")
    assert "machine" in why and why == support.refusal(m, "api_key", "local")


def test_image_pins_are_digest_pinned_indexes():
    from haskap_artex import pins

    for pin in (*pins.ALL, pins.GHIDRA):
        ref, digest = pin
        assert ref and digest.startswith("sha256:") and len(digest) == 71
        assert pins.ref(pin) == f"{ref}@{digest}"
    # The three it runs plus the two the runner instantiates per task; the optional Ghidra sidecar
    # is pinned separately (not in ALL: it is pulled only for a `test-binaries` run).
    assert len(pins.ALL) == 5
    assert pins.PANEL in pins.ALL and pins.WORKER in pins.ALL
    assert pins.GHIDRA not in pins.ALL


def test_pins_match_the_manifest_appliance_images():
    # The launcher brings the appliance up by pins.py; Haskap pulls sandbox.appliance.images on
    # the machine's Docker. They name the same pinned images, so neither can drift from the other.
    from haskap_artex import pins

    m = registry.load_one("artex").manifest
    assert {(i.ref, i.digest) for i in m.sandbox.appliance.images} == set(pins.ALL)
    # The optional Ghidra sidecar is recorded on its own (optional_images), so it too is pinned and
    # audited, and the launcher and the manifest cannot drift on it.
    assert {(i.ref, i.digest) for i in m.sandbox.appliance.optional_images} == {pins.GHIDRA}


def _ctx(tmp: Path) -> RunContext:
    entry = registry.load_one("artex")
    point = next(e for e in entry.manifest.entry_points if e.id == "test")
    for name in ("install", "workspace", "outputs", "scratch"):
        (tmp / name).mkdir(parents=True, exist_ok=True)
    target = tmp / "target.txt"
    target.write_text("Target: http://localhost:8080 (my app). Find auth and injection bugs; "
                      "success = findings with proof.", encoding="utf-8")
    return RunContext(
        entry=entry, entry_point=point, install_dir=tmp / "install",
        workspace=tmp / "workspace", outputs_dir=tmp / "outputs", scratch=tmp / "scratch",
        inputs={"target": target}, connection="api_key", model="api_key/gpt-x",
        proxy_port=18080, proxy_token="grant-xyz")


def test_prepare_builds_the_launch_plan_and_run_config():
    from runner import MODEL_NAME, RUNNER

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        ctx = _ctx(tmp)
        plan = RUNNER.prepare(ctx)
        # It launches Haskap's launcher, not ARTEX itself; the run's model is named on its grant.
        assert plan.argv[1:] == ("-m", "haskap_artex", "test")
        assert plan.model_names == {MODEL_NAME: "gpt-x"}
        assert ctx.scratch in plan.rw and ctx.outputs_dir in plan.rw
        # The launcher does not set DOCKER_HOST itself: the broker binds the machine's own daemon
        # socket there (sandbox.needs machine-appliance), and the machine's agent gives the
        # appliance home, daemon socket and model-proxy relay through the environment.
        assert "DOCKER_HOST" not in plan.env
        # The run config the launcher reads: ARTEX's name for the run's model, the grant token,
        # the goal, the deadline; no direct provider endpoint in product (the proxy relay carries
        # the model).
        cfg = json.loads((ctx.scratch / "haskap_artex_config.json").read_text())
        assert cfg["model"] == MODEL_NAME and cfg["proxy_token"] == "grant-xyz"
        assert cfg["model_base"] == "" and cfg["model_key"] == ""
        assert cfg["target_file"].endswith("target.txt") and cfg["deadline_s"] > 0


def test_prepare_turns_ghidra_on_only_for_the_binaries_entry_point():
    # `test-binaries` tells the launcher to bring ARTEX's Ghidra sidecar up; the plain `test` runs
    # without it, as ARTEX's default deployment does. The launcher reads this from the run config.
    import dataclasses

    from runner import RUNNER

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        base = _ctx(tmp)
        entry = base.entry
        for point_id, want in (("test", False), ("test-binaries", True)):
            point = next(e for e in entry.manifest.entry_points if e.id == point_id)
            ctx = dataclasses.replace(base, entry_point=point)
            plan = RUNNER.prepare(ctx)
            cfg = json.loads((ctx.scratch / "haskap_artex_config.json").read_text())
            assert cfg["ghidra"] is want
            # The chosen point is carried through to the launcher's argv.
            assert plan.argv[1:] == ("-m", "haskap_artex", point_id)


def test_launcher_wires_the_ghidra_sidecar_like_the_overlay(monkeypatch, tmp_path):
    # The launcher reproduces docker-compose.ghidra.yml on the machine's Docker: an internal,
    # egress-less network, the pinned sidecar by digest with the overlay's hardening, and the panel
    # pointed at http://ghidra:9090 and joined to that net. Pure unit check: every `docker` call is
    # recorded, none run.
    from haskap_artex import orchestrate, pins

    calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str, timeout: float = 600.0) -> str:
        calls.append(args)
        return ""  # network ls => "", so a network is always (re)created

    monkeypatch.setattr(orchestrate, "docker", fake_docker)
    monkeypatch.setattr(orchestrate, "wait_health", lambda *a, **k: None)
    monkeypatch.setattr(orchestrate, "say", lambda *a, **k: None)

    cfg = orchestrate.Config.__new__(orchestrate.Config)
    cfg.home = tmp_path
    cfg.ghidra = True
    cfg.model = "haskap-run-model"
    cfg.appliance_proxy = ""
    cfg.model_base = "http://proxy/v1"
    cfg.model_key = "grant"
    cfg.proxy_token = "grant"

    orchestrate.start_ghidra(cfg)
    run = next(a for a in calls if a[:2] == ("run", "-d") and orchestrate.GHIDRA_C in a)
    assert ("network", "create", "--internal", orchestrate.NET_GHIDRA) in calls
    assert ("pull", "--platform", "linux/amd64", pins.ref(pins.GHIDRA)) in calls
    # The overlay's isolation and hardening, unchanged.
    assert run[run.index("--platform") + 1] == "linux/amd64"
    assert run[run.index("--network") + 1] == orchestrate.NET_GHIDRA
    assert run[run.index("--network-alias") + 1] == "ghidra"
    assert "--read-only" in run and run[run.index("--cap-drop") + 1] == "ALL"
    assert run[run.index("--security-opt") + 1] == "no-new-privileges:true"
    assert run[run.index("--pids-limit") + 1] == "256" and run[run.index("--memory") + 1] == "4g"
    assert pins.ref(pins.GHIDRA) == run[-1]
    # The sidecar never publishes a host port (reachable only on the internal net).
    assert "-p" not in run

    # The panel is pointed at the sidecar and joins its net.
    calls.clear()
    orchestrate.start_panel(cfg, "pgpw", "rtok", "secret")
    panel = next(a for a in calls if a[:2] == ("run", "-d") and orchestrate.PANEL_C in a)
    assert f"ARTEX_GHIDRA_URL=http://ghidra:{orchestrate.GHIDRA_PORT}" in panel
    assert "ARTEX_GHIDRA_API_KEY=" in panel
    assert ("network", "connect", orchestrate.NET_GHIDRA, orchestrate.PANEL_C) in calls


def test_prepare_refuses_without_a_model_or_target():
    import dataclasses

    from runner import RUNNER

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        ctx = _ctx(tmp)
        with pytest.raises(ValueError):
            RUNNER.prepare(dataclasses.replace(ctx, model=""))
        with pytest.raises(ValueError):
            RUNNER.prepare(dataclasses.replace(ctx, inputs={}))


def test_task_from_reads_description_and_goal():
    from haskap_artex import drive

    desc, goal = drive.task_from("Pentest my staging API\nFind auth bypasses and IDORs.\n")
    assert desc == "Pentest my staging API"
    assert "IDOR" in goal and goal.startswith("Pentest")


def test_configure_model_activates_a_max_completion_tokens_profile(monkeypatch):
    # Haskap wires ARTEX's model connection through an LLM profile so every OpenAI-compatible model
    # works: OpenAI's reasoning models (o-series, GPT-5+) reject max_tokens and require
    # max_completion_tokens, which older models accept too. The profile carries that field, then is
    # activated.
    from haskap_artex import drive

    calls = []

    def fake_api(base, method, path, token="", body=None, timeout=60.0):
        calls.append((method, path, body))
        return {"id": 7} if path == "/api/llm/profiles" else {"ok": True}

    monkeypatch.setattr(drive, "api", fake_api)
    pid = drive.configure_model("http://panel", "tok", model_base="http://proxy/v1",
                                api_key="grant", model="gpt-5.2")
    assert pid == "7"
    create = next(c for c in calls if c[1] == "/api/llm/profiles")
    assert create[0] == "POST"
    assert create[2]["format"] == "openai"
    assert create[2]["max_tokens_field"] == "max_completion_tokens"
    assert create[2]["model"] == "gpt-5.2" and create[2]["api_key"] == "grant"
    activate = next(c for c in calls if c[1] == "/api/llm/profiles/active")
    assert activate[0] == "POST" and activate[2] == {"id": 7}


def test_upstream_source_is_pinned_unchanged():
    assert_source(registry.load_one("artex"))
