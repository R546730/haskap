#!/usr/bin/env -S bun --no-env-file --config=/dev/null
// adapters/gstack_adapter/shim/capy-run.ts: Capy's execute programs, run here as Capy runs them
// (copied into gstack's installation at install, bin/capy-run.ts, on PATH as `capy-run`). A
// program is the body of an async function given `tools` (Capy's in-thread tools, on Capy's API
// and this machine: capy.ts), `sleep(ms)`, `now()` (milliseconds) and `input`, exactly as
// gstack's skills print them (runaway-stopper's fetch-and-scan, the archive program); its
// `return` value is printed (a string as it is, anything else as JSON). The program is read from
// standard input, so the run's command check sees all of it:
//   capy-run [--timeout <seconds>] [--input <json>] <<'EOF'
//   ...the program...
//   EOF
// Exit 0 after it returns, 1 when it throws (the error on stderr), 124 past its timeout
// (Capy's timeout_seconds; 900 by default).
// Used by: the agent of a gstack run (brief.md: captain, runaway-stopper),
//   tests/entries/test_gstack_capy.py.
import { makeTools, sleep } from "./capy.ts";

// Returns: The value of option ``name`` in ``argv``, or undefined.
function option(argv: string[], name: string): string | undefined {
  const k = argv.indexOf(name);
  return k >= 0 ? argv[k + 1] : undefined;
}

// Runs the program on standard input. Returns: its exit code.
async function main(argv: string[]): Promise<number> {
  if (argv.includes("--help") || argv.includes("-h")) {
    process.stdout.write("capy-run [--timeout <seconds>] [--input <json>] < program.js\n");
    return 0;
  }
  const source = await new Response(Bun.stdin.stream()).text();
  if (!source.trim()) {
    process.stderr.write("capy-run: give the program on standard input (a quoted heredoc)\n");
    return 2;
  }
  const timeout = Math.max(1, Number(option(argv, "--timeout") ?? 900) || 900);
  let input: unknown;
  try {
    input = option(argv, "--input") === undefined ? undefined : JSON.parse(option(argv, "--input")!);
  } catch {
    process.stderr.write("capy-run: --input is not JSON\n");
    return 2;
  }
  const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
  let program: (...a: unknown[]) => Promise<unknown>;
  try {
    program = new AsyncFunction("tools", "sleep", "now", "input", source);
  } catch (e) {
    process.stderr.write(`capy-run: the program does not parse: ${(e as Error).message}\n`);
    return 2;
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(Object.assign(new Error(`past its ${timeout} s`), { late: true })), timeout * 1000);
  });
  try {
    const out = await Promise.race([program(makeTools(), sleep, async () => Date.now(), input), late]);
    if (out !== undefined) process.stdout.write((typeof out === "string" ? out : JSON.stringify(out, null, 1)) + "\n");
    return 0;
  } catch (e) {
    const err = e as Error & { late?: boolean };
    process.stderr.write(`capy-run: ${err?.message ?? String(e)}\n`);
    return err?.late ? 124 : 1;
  } finally {
    clearTimeout(timer);
  }
}

process.exit(await main(Bun.argv.slice(2)));
