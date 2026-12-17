# adapters/artex_adapter/runner.py
# Purpose: How Haskap starts the ARTEX entry. ARTEX is a multi-container appliance that runs on a
#   MACHINE's own container daemon (sandbox.needs machine-appliance), not a single program, so this
#   runner does not launch ARTEX itself: it launches Haskap's launcher (haskap_artex, from the
#   pinned adapter source) inside the entry's jail on the machine, which brings ARTEX's appliance up
#   on that machine's Docker, drives it headless over its REST API from the person's goal, and tears
#   it down (see haskap_artex/orchestrate.py). The machine's side of the run gives the launcher the
#   machine's own daemon socket at $DOCKER_HOST, a machine-side appliance home at $HASKAP_APPLIANCE_
#   HOME (bound into the jail at the same path, so it is a valid Docker -v source), and, when the
#   appliance has egress, the machine-side relay of the run's model proxy at $HASKAP_APPLIANCE_PROXY
#   (harness.entries.remote). The runner's job is to write the launcher's run config (the model's
#   name on this run's grant, the goal, the deadline) and the LaunchPlan that confines it.
# Used by: harness.entries.run (loaded from this file as RUNNER), tests/entries/
#   test_artex_adapter.py.

from __future__ import annotations

import json
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The name ARTEX is given for the run's model: ARTEX sends it to the run's model proxy, so the proxy
# reads this name back as the run's model on its grant (LaunchPlan.model_names). A stable name keeps
# it off any provider's own address.
MODEL_NAME = "haskap-run-model"
# Seconds trimmed from the entry point's timeout so the launcher exports findings and tears the
# appliance down before Haskap stops it for time.
WIND_DOWN_S = 120


class _Runner:

    # Returns: The launch of haskap_artex inside the jail, with the run's config written beside
    #   it. Errors: ValueError when the run has no model or no target.
    def prepare(self, ctx) -> LaunchPlan:
        point = getattr(getattr(ctx, "entry_point", None), "id", "test")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        if not bare:
            raise ValueError("ARTEX needs a model")
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("ARTEX needs a target and goal")
        python = ctx.install_dir / "venv" / "bin" / "python"
        timeout = getattr(getattr(ctx, "entry_point", None), "timeout_s", 0) or 28800
        config = {
            "outputs": str(ctx.outputs_dir),
            # ARTEX sends this name to the run's model proxy; model_names maps it to the run's
            # model. The launcher reaches the proxy as its containers do, through the machine-side
            # relay the machine's agent sets at $HASKAP_APPLIANCE_PROXY, with the grant token.
            "model": MODEL_NAME,
            "proxy_token": ctx.proxy_token,
            # No direct provider endpoint in product: ARTEX's containers reach the model only
            # through the run's proxy relay. (A local validation may set these to talk directly.)
            "model_base": "",
            "model_key": "",
            "target_file": str(target),
            "deadline_s": max(60, int(timeout) - WIND_DOWN_S),
            # The `test-binaries` entry point asks the launcher to bring up ARTEX's optional Ghidra
            # reverse-engineering sidecar, so its ghidra_* tools can decompile and analyse native
            # binaries the run finds. The plain `test` (and `smoke`) run without it, as ARTEX's own
            # default deployment does.
            "ghidra": point == "test-binaries",
        }
        config_path = ctx.scratch / "haskap_artex_config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(HERE),
            "HASKAP_ARTEX_CONFIG": str(config_path),
            # The venv's python and the system places; the broker prepends the pinned `docker` CLI
            # and sets DOCKER_HOST to the machine's own daemon socket (sandbox.needs
            # machine-appliance), and the machine's agent sets HASKAP_APPLIANCE_HOME/DOCKER/PROXY.
            "PATH": f"{python.parent}:/usr/bin:/bin:/usr/sbin:/sbin",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(
            argv=(str(python), "-m", "haskap_artex", point), env=env, chdir=ctx.scratch,
            ro=(ctx.install_dir, HERE, *((interpreter,) if interpreter else ())),
            rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
            model_names={MODEL_NAME: bare})

    # Returns: How the run ended, from the launcher's exit and the outputs collected.
    def interpret(self, ctx, returncode, outputs, problems) -> Outcome:
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="ARTEX ran its test and exported its findings.")
        if returncode in (-15, 143):
            return Outcome(status="stopped", outputs=outputs, problems=problems,
                           detail="ARTEX was stopped; what it found so far was exported.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"ARTEX's launcher exited with status {returncode}.")


RUNNER = _Runner()
