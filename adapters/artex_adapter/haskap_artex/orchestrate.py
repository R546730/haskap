# adapters/artex_adapter/haskap_artex/orchestrate.py
# Purpose: Brings ARTEX's appliance up on a MACHINE's own container daemon (real Docker) for one
#   run and tends it until the run ends, then tears it down. Runs inside the entry's jail on the
#   machine (started by runner.py as `python -m haskap_artex test`), talking to that daemon through
#   $DOCKER_HOST (the machine's socket, bound in by the broker) with the pinned `docker` CLI. The
#   machine is the sandbox boundary: ARTEX's images run as several non-root users (PostgreSQL drops
#   to its own user, the worker and egress-proxy run as uid 10001), which Haskap's single-UID daemon
#   cannot give. In order it:
#     1. creates ARTEX's three networks (panel<->PostgreSQL, an internal panel<->runner net, and
#        the egress net the runner attaches a task's worker to), plus, for a `test-binaries` run,
#        an internal egress-less net for ARTEX's optional Ghidra reverse-engineering sidecar;
#     2. starts PostgreSQL, the runner and the panel on the machine's daemon, each waited on until
#        healthy, ARTEX's model endpoint pointed at the run's model proxy (reached by the
#        containers at $HASKAP_APPLIANCE_PROXY, the machine-side relay of the run's way out) so
#        every request rides the run's grant and budget; telemetry and the update check off, and
#        ARTEX's own sandbox required (never its degraded mode);
#     3. drives ARTEX headless over its REST API (drive.py: sign in, configure the model profile,
#        create a task from the person's goal, watch it to the end, export its findings);
#     4. exports ARTEX's run evidence into the run's outputs and tears the appliance down.
#   The appliance's data lives in $HASKAP_APPLIANCE_HOME, a machine-side folder the broker binds
#   into the jail at the SAME path, so one path serves both the launcher's file access and the
#   Docker -v mounts the runner needs (the daemon resolves -v against the machine's own files). The
#   runner is given the machine's own daemon socket ($HASKAP_APPLIANCE_DOCKER) so it can start its
#   per-task worker and egress-proxy containers. ARTEX itself is unmodified: the launcher only
#   starts its published images and wires their documented environment.
# Used by: haskap_artex.__main__ (the `test`/`smoke` entry points), tests/entries/test_artex_adapter.py.

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import drive, pins

# The container/network/label names the launcher gives ARTEX's appliance (one run at a time).
PROJECT = "haskap-artex"
NET_DEFAULT = f"{PROJECT}-net"          # panel <-> PostgreSQL
NET_RUNNER = f"{PROJECT}-runner-net"    # panel <-> runner (internal: no way out)
NET_EGRESS = f"{PROJECT}-egress-net"    # the runner attaches a task's worker to this
PG = f"{PROJECT}-postgres"
RUNNER_C = f"{PROJECT}-runner"
PANEL_C = f"{PROJECT}-panel"
# ARTEX's optional Ghidra sidecar (docker-compose.ghidra.yml): its own internal, egress-less
# network and the container the panel reaches at http://ghidra:9090. Brought up only for the
# `test-binaries` entry point.
NET_GHIDRA = f"{PROJECT}-ghidra-net"    # panel <-> ghidra (internal: no way out)
GHIDRA_C = f"{PROJECT}-ghidra"
# ARTEX's ports in the panel container: its web console, and its event/stream port.
PANEL_PORT = 8787
STREAM_PORT = 8788
# The runner's internal execution API (compose: artex-runner:8789).
RUNNER_PORT = 8789
# The Ghidra sidecar's REST port inside its container (docker-compose.ghidra.yml: http://ghidra:9090).
GHIDRA_PORT = 9090
# How long each service may take to come up.
PG_TIMEOUT_S = 90
RUNNER_TIMEOUT_S = 120
PANEL_TIMEOUT_S = 120
# The Ghidra sidecar is a heavy JVM service and, on an arm64 machine, runs under amd64 emulation
# (several times slower to start), so it is given a long grace to become healthy.
GHIDRA_TIMEOUT_S = 300


# One run's wiring, as runner.py wrote it to $HASKAP_ARTEX_CONFIG plus what the machine's side of
# the run set in the environment (harness.entries.remote: the appliance's machine-side home and
# daemon socket, and the machine-side relay of the run's way out its containers reach).
class Config:

    def __init__(self, raw: dict) -> None:
        self.outputs = Path(raw["outputs"])
        # ARTEX's data for this run (PostgreSQL store, keys, evidence): the machine-side appliance
        # home, bound into the jail at the same path, so it is both a file path here and a valid
        # Docker -v source on the machine. A fresh ARTEX per run.
        self.home = Path(os.environ["HASKAP_APPLIANCE_HOME"])
        # The machine's own daemon socket, for the one container (the runner) ARTEX gives the
        # daemon so it can start its per-task containers.
        self.machine_docker = os.environ["HASKAP_APPLIANCE_DOCKER"]
        # Haskap's name for the run's model, and the run's grant token.
        self.model = raw["model"]
        self.proxy_token = raw["proxy_token"]
        # How ARTEX's containers reach the run's model proxy: the machine-side relay of the run's
        # way out (host:port), set by the machine's agent when the appliance has egress. When it is
        # not set (a local validation), the launcher falls back to the base URL and key in the
        # config, so ARTEX talks to the provider directly.
        self.appliance_proxy = os.environ.get("HASKAP_APPLIANCE_PROXY", "")
        self.model_base = raw.get("model_base", "")
        self.model_key = raw.get("model_key", "")
        # The task (the target and goal) the person gave, which Haskap turns into an ARTEX task.
        self.target_file = Path(raw["target_file"]) if raw.get("target_file") else None
        # The whole run's deadline (seconds from now), from the entry point's timeout.
        self.deadline_s = float(raw.get("deadline_s", 8 * 3600))
        # Whether this run asked for ARTEX's optional Ghidra reverse-engineering sidecar (the
        # `test-binaries` entry point): the launcher brings the sidecar up and points the panel at
        # it, so ARTEX's ghidra_* tools can decompile and analyse native binaries it finds. Off by
        # default, as in ARTEX's own default deployment.
        self.ghidra = bool(raw.get("ghidra"))

    # Returns: (base_url, api_key) ARTEX's panel reaches the model with. Through the run's way out
    # (its machine-side relay) with the grant token when egress is wired; else the config's own.
    def model_endpoint(self) -> tuple[str, str]:
        if self.appliance_proxy:
            return f"http://{self.appliance_proxy}", self.proxy_token
        return self.model_base, self.model_key


# Returns: The config runner.py wrote for this run.
def load_config() -> Config:
    path = os.environ.get("HASKAP_ARTEX_CONFIG", "")
    if not path:
        raise SystemExit("haskap_artex: HASKAP_ARTEX_CONFIG is not set")
    return Config(json.loads(Path(path).read_text(encoding="utf-8")))


# Runs `docker <args>` and returns its standard output. Errors: SystemExit with the command's
# standard error when it fails. DOCKER_HOST (the machine's daemon socket, bound into the jail) is
# in the environment, set by the broker.
def docker(*args: str, timeout: float = 600.0) -> str:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          check=False)
    if proc.returncode != 0:
        raise SystemExit(f"haskap_artex: docker {' '.join(args)} failed "
                         f"({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


# Creates ARTEX's networks if they are not there yet (the runner makes its per-task nets).
def create_networks() -> None:
    have = {n for n in docker("network", "ls", "--format", "{{.Name}}").split()}
    if NET_DEFAULT not in have:
        docker("network", "create", NET_DEFAULT)
    if NET_RUNNER not in have:
        docker("network", "create", "--internal", NET_RUNNER)
    if NET_EGRESS not in have:
        docker("network", "create", NET_EGRESS)


# Starts ARTEX's optional Ghidra sidecar (docker-compose.ghidra.yml) for a `test-binaries` run,
# reproducing the upstream overlay on the machine's Docker: its own internal, egress-less network
# (no host port, no way out -- the sidecar has no authentication of its own), the pinned image by
# digest (--platform linux/amd64: native on an x86-64 machine, emulated on arm64), and the
# overlay's hardening (read-only root with bounded tmpfs scratch, all capabilities dropped,
# no-new-privileges, a pids limit, a 4 GiB memory bound, two CPUs, one analysis at a time). The
# panel reaches it at http://ghidra:9090 (start_panel sets ARTEX_GHIDRA_URL and joins this net).
# Pulled by digest first so a pull that would not resolve fails with a clear message rather than
# mid-start. Errors: SystemExit when the image will not pull or the sidecar is not healthy in time.
def start_ghidra(cfg: Config) -> None:
    if NET_GHIDRA not in docker("network", "ls", "--format", "{{.Name}}").split():
        docker("network", "create", "--internal", NET_GHIDRA)
    docker("pull", "--platform", "linux/amd64", pins.ref(pins.GHIDRA), timeout=1800)
    (cfg.home / "ghidra").mkdir(parents=True, exist_ok=True)
    docker("run", "-d", "--name", GHIDRA_C, "--platform", "linux/amd64",
           "--network", NET_GHIDRA, "--network-alias", "ghidra",
           "--label", f"{PROJECT}=ghidra",
           # The overlay's trust boundary and resource bounds, unchanged: no capabilities, no new
           # privileges, a read-only root with bounded tmpfs scratch (the image runs as uid 10001
           # with HOME=/home/ghidra), one analysis at a time, uploads capped at 512 MiB.
           "--read-only",
           "--tmpfs", "/tmp:rw,noexec,nosuid,size=512m",
           "--tmpfs", "/var/tmp:rw,noexec,nosuid,size=128m",
           "--tmpfs", "/home/ghidra:rw,nosuid,size=128m,uid=10001,gid=10001,mode=0700",
           "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true",
           "--pids-limit", "256", "--memory", "4g", "--cpus", "2.0",
           "-e", "MAX_CONCURRENT_ANALYSES=1", "-e", "MAX_UPLOAD_SIZE=536870912",
           # Analysis projects persist in the run's own scratch (a fresh Ghidra per run, torn down
           # with the appliance), as PostgreSQL's data does.
           "-v", f"{cfg.home / 'ghidra'}:/data/ghidra_projects",
           pins.ref(pins.GHIDRA))
    wait_health(GHIDRA_C, GHIDRA_TIMEOUT_S)
    say("the Ghidra sidecar is ready")


# Starts PostgreSQL on the panel<->PostgreSQL net and waits until it answers.
# Errors: SystemExit when it does not come up in time.
def start_postgres(cfg: Config, pg_password: str) -> None:
    (cfg.home / "pgdata").mkdir(parents=True, exist_ok=True)
    docker("run", "-d", "--name", PG, "--network", NET_DEFAULT, "--network-alias", "postgres",
           "--label", f"{PROJECT}=postgres",
           "-e", "POSTGRES_USER=artex", "-e", f"POSTGRES_PASSWORD={pg_password}",
           "-e", "POSTGRES_DB=artex",
           "-v", f"{cfg.home / 'pgdata'}:/var/lib/postgresql/data",
           pins.ref(pins.POSTGRES))
    deadline = time.monotonic() + PG_TIMEOUT_S
    while time.monotonic() < deadline:
        ok = subprocess.run(["docker", "exec", PG, "pg_isready", "-U", "artex", "-d", "artex"],
                            capture_output=True, check=False)
        if ok.returncode == 0:
            say("PostgreSQL is ready")
            return
        time.sleep(2)
    raise SystemExit(f"haskap_artex: PostgreSQL did not come up in {PG_TIMEOUT_S} s:\n" + logs(PG))


# Starts the runner (given the machine's own daemon socket) and waits until its API is healthy.
# The host roots it hands the daemon for its per-task containers are the appliance home's own
# folders (machine paths, bound into the jail at the same path). Errors: SystemExit on timeout.
def start_runner(cfg: Config, runner_token: str) -> None:
    (cfg.home / "data" / "tasks").mkdir(parents=True, exist_ok=True)
    (cfg.home / "data" / "egress-audit").mkdir(parents=True, exist_ok=True)
    docker("run", "-d", "--name", RUNNER_C, "--network", NET_RUNNER,
           "--network-alias", "artex-runner", "--label", f"{PROJECT}=runner",
           "--health-cmd",
           'curl -fsS -H "Authorization: Bearer $ARTEX_RUNNER_TOKEN" '
           f"http://127.0.0.1:{RUNNER_PORT}/v1/health",
           "--health-interval", "5s", "--health-timeout", "3s", "--health-retries", "20",
           "-e", f"ARTEX_RUNNER_TOKEN={runner_token}",
           "-e", f"ARTEX_WORKER_IMAGE={pins.ref(pins.WORKER)}",
           "-e", f"ARTEX_EGRESS_PROXY_IMAGE={pins.ref(pins.EGRESS_PROXY)}",
           "-e", "ARTEX_WORKSPACE_ROOT=/app/data/tasks",
           "-e", f"ARTEX_HOST_WORKSPACE_ROOT={cfg.home / 'data' / 'tasks'}",
           "-e", "ARTEX_AUDIT_ROOT=/app/data/egress-audit",
           "-e", f"ARTEX_HOST_AUDIT_ROOT={cfg.home / 'data' / 'egress-audit'}",
           "-e", "ARTEX_TASK_NET_PREFIX=artex-task-",
           "-e", f"ARTEX_EGRESS_NET={NET_EGRESS}",
           "-v", f"{cfg.machine_docker}:/var/run/docker.sock",
           "-v", f"{cfg.home / 'data' / 'tasks'}:/app/data/tasks",
           "-v", f"{cfg.home / 'data' / 'egress-audit'}:/app/data/egress-audit",
           pins.ref(pins.RUNNER))
    wait_health(RUNNER_C, RUNNER_TIMEOUT_S)
    say("the runner is ready")


# Starts the panel, its model endpoint pointed at the run's model proxy (or, in a local
# validation, straight at the configured provider), publishing its console on the machine's
# loopback, which the launcher's jail shares. On both the panel<->PostgreSQL and panel<->runner nets
# (and, for a `test-binaries` run, the panel<->Ghidra net, with ARTEX pointed at the sidecar).
def start_panel(cfg: Config, pg_password: str, runner_token: str, secret_key: str) -> None:
    (cfg.home / "data").mkdir(parents=True, exist_ok=True)
    (cfg.home / "keys").mkdir(parents=True, exist_ok=True)
    model_base, model_key = cfg.model_endpoint()
    args = ["run", "-d", "--name", PANEL_C, "--network", NET_DEFAULT,
            "--network-alias", "artex", "--label", f"{PROJECT}=panel",
            "--security-opt", "no-new-privileges:true",
            "-e", "ARTEX_PG_HOST=postgres", "-e", "ARTEX_PG_PORT=5432",
            "-e", "ARTEX_PG_USER=artex", "-e", f"ARTEX_PG_PASSWORD={pg_password}",
            "-e", "ARTEX_PG_DBNAME=artex", "-e", "ARTEX_PG_SSLMODE=disable",
            # The run's model proxy: ARTEX's OpenAI-compatible client posts to
            # <base>/chat/completions (agent/provider.go), which is the proxy's route.
            "-e", "ARTEX_LLM_PROVIDER=openai", "-e", f"ARTEX_LLM_BASE_URL={model_base}",
            "-e", f"OPENAI_API_KEY={model_key}", "-e", f"ARTEX_LLM_MODEL={cfg.model}",
            "-e", "ARTEX_JWT_KEY_DIR=/app/keys", "-e", f"ARTEX_SECRET_KEY={secret_key}",
            "-e", "ARTEX_SANDBOX=required", "-e", "ARTEX_UPDATE_CHECK=0",
            "-e", f"ARTEX_RUNNER_URL=http://artex-runner:{RUNNER_PORT}",
            "-e", f"ARTEX_RUNNER_TOKEN={runner_token}"]
    # The Ghidra sidecar, when this run asked for it (docker-compose.ghidra.yml): the panel runs
    # the ghidra_* tools and reaches the sidecar at http://ghidra:9090 on the internal net it joins
    # below. The bundled sidecar has no authentication of its own (it is reachable only on that
    # egress-less net), so the key is empty, as the overlay leaves it.
    if cfg.ghidra:
        args += ["-e", f"ARTEX_GHIDRA_URL=http://ghidra:{GHIDRA_PORT}",
                 "-e", "ARTEX_GHIDRA_API_KEY="]
    # Reach the run's model proxy relay on the machine (when egress is wired) through the host
    # gateway, as ARTEX's containers cannot see the jail's own loopback.
    if cfg.appliance_proxy:
        args += ["--add-host", "host.docker.internal:host-gateway"]
    args += ["-p", f"127.0.0.1:{PANEL_PORT}:{PANEL_PORT}",
             "-p", f"127.0.0.1:{STREAM_PORT}:{STREAM_PORT}",
             "-v", f"{cfg.home / 'data'}:/app/data", "-v", f"{cfg.home / 'keys'}:/app/keys",
             pins.ref(pins.PANEL)]
    docker(*args)
    # The panel joins the runner net too (compose: default + runner-net).
    docker("network", "connect", NET_RUNNER, PANEL_C)
    # And the Ghidra net when this run asked for it (overlay: default + ghidra-internal), so it
    # resolves and reaches the sidecar at http://ghidra:9090.
    if cfg.ghidra:
        docker("network", "connect", NET_GHIDRA, PANEL_C)


# Waits until the panel's console answers on the machine's loopback (the launcher's jail shares the
# machine network). Errors: SystemExit when it does not answer in time.
def wait_panel() -> None:
    deadline = time.monotonic() + PANEL_TIMEOUT_S
    url = f"http://127.0.0.1:{PANEL_PORT}/"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                if resp.status < 500:
                    say(f"the panel is ready on 127.0.0.1:{PANEL_PORT}")
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)
    raise SystemExit(f"haskap_artex: the panel did not answer in {PANEL_TIMEOUT_S} s:\n"
                     + logs(PANEL_C))


# Waits until container ``name`` reports healthy. Errors: SystemExit on timeout or exit.
def wait_health(name: str, timeout_s: int) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = docker("inspect", "--format",
                       "{{.State.Status}}:{{if .State.Health}}{{.State.Health.Status}}"
                       "{{else}}none{{end}}", name).strip()
        status, _, health = state.partition(":")
        if status == "exited":
            raise SystemExit(f"haskap_artex: {name} exited while starting:\n" + logs(name))
        if health in ("healthy", "none"):
            return
        time.sleep(2)
    raise SystemExit(f"haskap_artex: {name} was not healthy in {timeout_s} s:\n" + logs(name))


# Returns: The end of container ``name``'s log (for a refusal).
def logs(name: str, n: int = 4000) -> str:
    try:
        out = subprocess.run(["docker", "logs", "--tail", "80", name], capture_output=True,
                             text=True, timeout=30, check=False)
        return (out.stdout + out.stderr)[-n:].strip() or "(no output)"
    except (OSError, subprocess.SubprocessError):
        return "(no output)"


# Copies ARTEX's run evidence (its task workspaces and egress audit, kept in the appliance home)
# into the run's outputs under artex/. Best-effort: a missing folder is skipped. (The findings JSON
# and the markdown report come from ARTEX's export API, drive.export_findings.)
def export(cfg: Config) -> None:
    import shutil

    dest = cfg.outputs / "artex"
    for name in ("data/tasks", "data/egress-audit"):
        src = cfg.home / name
        if src.is_dir():
            try:
                shutil.copytree(src, dest / Path(name).name, dirs_exist_ok=True)
            except (OSError, shutil.Error):
                pass


# Removes the appliance's containers and networks (a task's worker/egress-proxy containers are the
# runner's, torn down with it; left-over per-task nets are removed too).
def teardown() -> None:
    for name in (PANEL_C, RUNNER_C, GHIDRA_C, PG):
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False, timeout=60)
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", "label=artex", "--filter",
                         "name=artex-task"], capture_output=True, text=True, check=False)
    for cid in (ps.stdout or "").split():
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False, timeout=60)
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"],
                          capture_output=True, text=True, check=False).stdout.split()
    for net in [NET_RUNNER, NET_DEFAULT, NET_EGRESS, NET_GHIDRA,
                *(n for n in nets if n.startswith("artex-task-"))]:
        subprocess.run(["docker", "network", "rm", net], capture_output=True, check=False, timeout=60)


# Writes one line to the run's log (its records show the launcher's progress).
def say(line: str) -> None:
    print(f"[haskap_artex] {line}", flush=True)


# Brings the appliance up and either drives ARTEX through the person's goal (``point`` "test") or
# just checks the model path is wired and tears down (``point`` "smoke").
def run(point: str = "test") -> int:
    cfg = load_config()
    # The `test-binaries` entry point enables the Ghidra sidecar even when the config did not say
    # so (a local validation that runs `python -m haskap_artex test-binaries` directly).
    cfg.ghidra = cfg.ghidra or point == "test-binaries"
    pg_password = secrets.token_urlsafe(24)
    runner_token = secrets.token_urlsafe(24)
    secret_key = secrets.token_hex(32)

    stop = threading.Event()

    def on_signal(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        create_networks()
        start_postgres(cfg, pg_password)
        start_runner(cfg, runner_token)
        # ARTEX's optional Ghidra sidecar, for a `test-binaries` run, before the panel that
        # depends on it (overlay: depends_on ghidra healthy).
        if cfg.ghidra:
            start_ghidra(cfg)
        start_panel(cfg, pg_password, runner_token, secret_key)
        wait_panel()
        # Haskap drives ARTEX from here: no one needs to touch its console (the preview is only
        # there for anyone who wants to watch). Sign in, wire the model, turn the person's target
        # and goal into an ARTEX task, and run it to the end.
        base = f"http://127.0.0.1:{PANEL_PORT}"
        drive.wait_ready(base)
        token = drive.sign_in(base, cfg.home, PANEL_C)
        model_base, model_key = cfg.model_endpoint()
        pid = drive.configure_model(base, token, model_base=model_base, api_key=model_key,
                                    model=cfg.model)
        if point == "smoke":
            # The whole appliance is up on the machine's Docker and Haskap has signed in and
            # activated the run's model profile (drive.configure_model raises if either the create
            # or the activate failed). We do not call ARTEX's own connection-test endpoint: in
            # v0.7.1 it ignores the profile's token field and always sends max_tokens, which
            # OpenAI's reasoning models reject; the agents' own calls use the activated profile,
            # which sends max_completion_tokens.
            say(f"ARTEX is up on the machine's Docker; the run's model profile (#{pid}) is active.")
            (cfg.outputs / "ready.txt").write_text(
                "ARTEX came up on the machine's Docker and reached the run's model proxy.\n",
                encoding="utf-8")
            return 0
        text = cfg.target_file.read_text(encoding="utf-8") if (
            cfg.target_file and cfg.target_file.is_file()) else ""
        if not text.strip():
            raise SystemExit("haskap_artex: no target or goal was given")
        description, goal = drive.task_from(text)
        tid = drive.create_task(base, token, description, goal)
        say(f"ARTEX is running task #{tid}: {description}. Open the preview to watch.")
        deadline = time.monotonic() + cfg.deadline_s
        status = drive.watch(base, token, tid, is_stopped=stop.is_set, deadline=deadline,
                             log=lambda s: say(f"task #{tid} is {s}"))
        say(f"ARTEX finished task #{tid} ({status or 'stopped'}); exporting its findings")
        drive.export_findings(base, token, cfg.outputs)
        return 0
    finally:
        try:
            export(cfg)
        finally:
            teardown()
