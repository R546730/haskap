# adapters/trivy_adapter/shim/haskap_trivy_reports.py
# Purpose: Runs inside Trivy's jail (with the system's python3, standard library only) when the
#   task asks for reports beside its findings: runs Trivy's scan once with its JSON report
#   (--format json, the COMMAND given), then Trivy's own `trivy convert` on that report, once
#   for the SARIF findings and once for each report asked for (a format of its: cyclonedx,
#   spdx, spdx-json, github, cosign-vuln, table; or a template: its bundled html.tpl,
#   junit.tpl, gitlab.tpl, gitlab-codequality.tpl, asff.tpl, or the person's own), as Trivy's
#   documentation says to turn one scan into several reports. Every program is the pinned,
#   unmodified Trivy. A report Trivy wrote empty (a table of nothing) is removed, and said.
# Used by: adapters/trivy_adapter/runner.py (the launch it prepares, alone or through
#   adapters/_shared/injail/each_target.py, one target a run).
#
#   python3 -I haskap_trivy_reports.py --trivy PROGRAM --report JSON --sarif OUT
#       [--convert-option OPT ...] [--table-option OPT ...] [--compliance SPEC
#       --compliance-json PATH [--compliance-table PATH]]
#       [--each FORMAT|TEMPLATE|SCANNERS|PATH ...] -- COMMAND ...
#
#   --table-option values are given only to the table report's convert (--table-mode,
#   --dependency-tree and the rest a table renders). With --compliance, a separate pass runs
#   the scan again with --compliance SPEC --format json (and table, where a path is given) and
#   writes the compliance report itself, which Trivy writes only as JSON or table and
#   `trivy convert` cannot read, so it is never made SARIF.
#
# Exit codes: the scan's own status when it failed; else the first nonzero status of its
#   conversions and the compliance pass (0 when every one ran); 3 when the scan wrote no JSON
#   report.

from __future__ import annotations

import os
import subprocess
import sys


# Returns: (options, the scan's command), or raises ValueError for arguments it cannot read.
def parse(argv: list[str]) -> tuple[dict, list[str]]:
    if "--" not in argv:
        raise ValueError("no -- before the scan's command")
    opts, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    got: dict = {"trivy": "", "report": "", "sarif": "", "convert": [], "table": [], "each": [],
                 "compliance": "", "compliance-json": "", "compliance-table": ""}
    i = 0
    while i < len(opts):
        name = opts[i].removeprefix("--")
        if i + 1 >= len(opts) or name not in (
                "trivy", "report", "sarif", "convert-option", "table-option", "each",
                "compliance", "compliance-json", "compliance-table"):
            raise ValueError(f"unknown option {opts[i]!r}")
        value = opts[i + 1]
        if name == "convert-option":
            got["convert"].append(value)
        elif name == "table-option":
            got["table"].append(value)
        elif name == "each":
            parts = value.split("|")
            if len(parts) != 4 or not parts[0] or not parts[3]:
                raise ValueError(f"--each takes FORMAT|TEMPLATE|SCANNERS|PATH, not {value!r}")
            got["each"].append(parts)
        else:
            got[name] = value
        i += 2
    if not (got["trivy"] and got["report"] and got["sarif"] and command):
        raise ValueError("--trivy, --report, --sarif and the scan's command are needed")
    if got["compliance"] and not got["compliance-json"]:
        raise ValueError("--compliance needs --compliance-json")
    return got, command


# Returns: The status of `trivy convert` writing ``report`` as ``fmt`` (with ``template`` and
#   ``scanners`` when given) to ``path``; the table render options are given only to the table
#   format (Trivy refuses --table-mode on any other).
def convert(opts: dict, fmt: str, template: str, scanners: str, path: str) -> int:
    run = [opts["trivy"], "convert", *opts["convert"], "--format", fmt,
           *(("--template", "@" + template) if template else ()),
           *(("--scanners", scanners) if scanners else ()),
           *(opts["table"] if fmt == "table" else ()), "--output", path, opts["report"]]
    return subprocess.run(run, check=False).returncode


# Returns: The status of the compliance pass: the scan again with --compliance SPEC, writing
#   the compliance report as JSON (always) and table (where a path is given); 0 when every one
#   ran. The scan command's trailing "--format json --output <report>" (added by the runner)
#   is replaced, so the base scan keeps all its other flags.
def compliance(opts: dict, command: list[str]) -> int:
    if command[-4:-1] != ["--format", "json", "--output"]:
        print("haskap_trivy_reports.py: the scan command has no JSON report to turn into a "
              "compliance pass", file=sys.stderr)
        return 2
    base = command[:-4]
    passes = [("json", opts["compliance-json"])]
    if opts["compliance-table"]:
        passes.append(("table", opts["compliance-table"]))
    status = 0
    for fmt, path in passes:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        run = [*base, "--compliance", opts["compliance"], "--format", fmt, "--output", path]
        status = status or subprocess.run(run, check=False).returncode
    return status


# Returns: Its exit code (above).
def main(argv: list[str]) -> int:
    try:
        opts, command = parse(argv)
    except ValueError as exc:
        print(f"haskap_trivy_reports.py: {exc}", file=sys.stderr)
        return 2
    got = subprocess.run(command, check=False).returncode
    if got != 0:
        return got
    if not os.path.isfile(opts["report"]):
        print("haskap_trivy_reports.py: Trivy's scan wrote no JSON report", file=sys.stderr)
        return 3
    status = convert(opts, "sarif", "", "", opts["sarif"])
    for fmt, template, scanners, path in opts["each"]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        done = convert(opts, fmt, template, scanners, path)
        status = status or done
        if done == 0 and os.path.isfile(path) and os.path.getsize(path) == 0:
            os.unlink(path)
            print(f"haskap_trivy_reports.py: Trivy's {os.path.basename(path)} was empty "
                  "(nothing to report), so it is left out", file=sys.stderr)
    # Its compliance report (JSON, and table where asked): a pass of its own, since Trivy
    # writes it only as JSON or table and `trivy convert` cannot read it.
    if opts["compliance"]:
        status = status or compliance(opts, command)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
