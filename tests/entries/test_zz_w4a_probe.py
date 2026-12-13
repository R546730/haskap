import os
import subprocess
import time

from harness.entries import broker, registry
from harness.runtime import winsock_unix
from tests.entries.test_anthropic_skills_pack import _shell


def test_probe(tmp_path):
    from harness.runtime.run_env import subprocess_env

    pack = os.environ.get("W4A_PACK", "anthropic-skills")
    cmd = os.environ.get("W4A_CMD", "echo hi")
    e = registry.get(pack)
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "codex", "pack": pack, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*_shell(ws), cmd], "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [] if os.environ.get("W4A_SKILL") == "-" else [str(e.source_dir / "skills" / os.environ.get("W4A_SKILL", "docx"))], "rw": [str(ws)]}}
    t = time.time()
    argv, env, tok = b.command(req)
    print("command took", time.time() - t)
    t = time.time()
    try:
        proc = subprocess.run(argv, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=1500, check=False)
    finally:
        relay.close()
    print("ran", time.time() - t, proc.returncode)
    print("OUT", proc.stdout[-6000:])
    print("ERR", proc.stderr[-3000:])
