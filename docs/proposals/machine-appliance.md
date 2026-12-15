# RFC: Sandbox-extending capabilities, and `machine-appliance` as the first one

**Status:** Proposal, with a reference implementation that is built and validated. This RFC asks
the Haskap maintainers to ratify the *process* below (how a sandbox-extending capability is
reviewed and landed) and the *category* it introduces, and to confirm `machine-appliance` as the
first one. It is baseline infrastructure, on by default — not an Experiment (see §3.2).

**Reference example:** ARTEX (BaaRai/ARTEX, AGPL-3.0), the first machine-required catalog entry.

---

## 1. The problem, stated generally

Haskap's promise is that every catalog entry works *exactly as it does without Haskap* — every
feature, on every model connection, **everywhere it can run** — and that Haskap extends itself
around a project rather than trimming the project to fit.

Haskap's baseline sandbox is a rootless, **single-UID** bubblewrap jail (and a pinned rootless
Podman for `container-daemon`), chosen deliberately so Haskap *never needs admin rights*. That
baseline cannot satisfy every upstream project. Some need capabilities the local jail won't give:

- **Multiple non-root UIDs at once** — a real (rootful) Docker daemon. ARTEX is the forcing case:
  its images run as several users (PostgreSQL drops to its own user; its worker and egress-proxy
  run as uid 10001), which a single-UID daemon cannot provide. Proven live: PostgreSQL fails with
  `operation not permitted` on Haskap's own daemon.
- Foreseeably also: GPUs beyond the local device, specific kernel features, or far more
  memory/CPU than the person's own machine has.

Before this work Haskap had **no first-class answer** for "this entry needs more than the local
sandbox can give." Every listed entry ran on this computer (no entry set `compute.local = false`),
and the guard tests (`test_every_connection`, `test_contract`) encoded that as an invariant. So an
entry like ARTEX could only be admitted by *bending* that invariant — per-connection local
"exceptions" plus relaxed guard tests — which is the wrong way to do it.

## 2. The principle

Haskap should **strive**: when an upstream project genuinely needs more than the baseline
sandbox, Haskap extends itself to deliver the project faithfully — it does not refuse the project
and does not trim its features. But that extension must be a **recognized, first-class concept
decided through an established process**, not a one-off exception slipped past the guard tests by
whoever happens to implement it.

## 3. Proposal

### 3.1 A first-class category: machine-required entries

Make "an entry whose sandbox needs can only be met on a machine" a named, understood category,
not an exception:

- An entry declares the need (today: `sandbox.needs: [machine-appliance]`) and `compute.local =
  false`, `compute.machine = true`.
- The support model treats where an entry runs (`compute.local` / `compute.machine`) as a
  **declared category of the entry, like the platforms it runs on** — not an adapter gap, and not
  a cell that needs a hand-written exception. A compute the entry does not offer is refused with a
  plain reason (`support.compute_refusal`) that `support.gap`/`adapter_refusal` deliberately leave
  out, so the contract test never asks for an exception to cover it. The catalog rule for the
  category is the honest one: *works on every connection, on a machine.*

This is the key correction over the first ARTEX branch: the invariant isn't weakened, it's made
**category-aware**. "Every entry runs on this computer" becomes "every entry runs everywhere it
can — locally when its needs fit the local jail, on a machine when they require one." The guard
tests stay strict; `test_contract`'s set of deliberate exceptions returns to empty.

### 3.2 Baseline, not an Experiment — but decided through review

Making a catalog entry's real functionality work is Haskap's core promise, not an optional
add-on. A capability that an entry *needs* in order to run as upstream is **baseline
infrastructure** — the same category as `container-daemon` — not a Crews/voice-style Experiment.
AGENTS.md agrees: it excludes "a feature an upstream project already has that its entry didn't
offer yet" from Experiments. So a sandbox-extending capability ships **on by default**.

What makes this safe and principled is not a gate but a **process**, and this RFC is step one of
it:

1. **Propose.** A sandbox-extending capability is written up as an RFC like this one, with a
   **controls-and-safety mapping** (§3.3) and a reference entry.
2. **Review and ratify.** The maintainers decide whether the capability and its category belong in
   the baseline (this is the step that was skipped when the first ARTEX branch simply relaxed the
   guard tests). The category becomes first-class in the support model (§3.1), so the guard tests
   stay strict — they just become category-aware.
3. **Land as baseline, surfaced honestly.** No hidden gate. The person is told plainly what the
   entry needs, through Haskap's existing entry-card marking (§3.3), and opts in naturally: an
   appliance entry is usable only once they add a machine for it.

This gives every future "needs more than local" case a ready-made lane — *propose → review →
baseline, marked on the card* — instead of a test being quietly relaxed. **ARTEX +
`machine-appliance` are the worked reference** for how one goes through it.

### 3.3 Controls & safety mapping (what a proposal must document)

For `machine-appliance` specifically, and as the template for future capabilities:

- **The machine is the sandbox boundary.** The appliance's containers run on a *disposable*
  machine's own daemon (an Incus/KVM instance, or an SSH machine the person designates), not on
  the person's own computer — so a tool like ARTEX never gets the host's Docker.
- **Opt-in privilege.** Granting the machine's steps-user Docker access is root-equivalent on that
  machine, so it is opt-in per machine: `machines add --appliances`. A machine not added for
  appliances cannot run them.
- **Egress stays Haskap's.** The appliance's containers reach the model and the network only
  through the run's one way out (an agent-side relay to the way-out socket); the entry's own
  controls (e.g. ARTEX's recording egress-proxy and scope gates) apply inside; Haskap's budget and
  the person's approval apply at the boundary.
- **Everything pinned.** Images are pulled by digest on the machine's daemon; nothing floats on a
  tag.
- **Prerequisite, not a weakening.** Haskap still changes no sysctl/AppArmor itself; unprivileged
  user namespaces are a documented machine prerequisite (e.g. Ubuntu 24.04 needs
  `kernel.apparmor_restrict_unprivileged_userns=0`).
- **Marked on the card, not hidden.** The capability is surfaced through Haskap's existing entry
  marking (`harness/ui/catalog_needs.py`), which already shows "Needs from you: a Tavily account"
  and "This computer needs a GPU." A machine-required entry gets its own badge kind with its own
  symbol — "Runs on a machine you add" — in a calm informational tone (not the amber "!" of an
  account need), met once a suitable machine is added, alongside the entry's existing risk badge
  (ARTEX is R3 / High). Transparency replaces gating: the person sees exactly what the entry needs
  and chooses to add a machine for it.

## 4. Reference implementation (built and validated, provided as evidence)

On real Docker and a real disposable KVM VM:

- The `machine-appliance` sandbox need runs an entry's launcher on a machine's own rootful Docker
  (harness: `needs`, `manifest`, `broker`, `remote`, `remote_agent`, `support`), validated
  end-to-end through Haskap's real remote path (`tests/entries/test_machine_appliance.py`).
- ARTEX's full multi-UID stack (panel, runner, PostgreSQL, worker + egress-proxy) comes up and is
  driven headless; gpt-4.x and gpt-5.x both work (the latter via a `max_completion_tokens` LLM
  profile Haskap configures).
- The opt-in onboarding (`--appliances`) was run on the VM: Haskap's real locked-down steps-user
  (`haskap-steps`) gained Docker access and brought ARTEX's whole stack up, panel healthy.

This is what gives confidence the design is sound.

## 5. What this changes in Haskap

- **Support model:** `compute.local` / `compute.machine` are a declared category of where an entry
  runs (`support.compute_refusal`, `support.runs_on_compute`); a compute the entry does not offer
  is not an adapter gap and needs no exception. ARTEX carries no `exceptions:`, and
  `test_contract`'s deliberate-exceptions set is empty again.
- **Card marking:** a machine-required badge kind in `harness/ui/catalog_needs.py` (its own
  symbol, translated into all 15 languages, met once a suitable machine is added), so the entry's
  card and its "Before it can run" box say what it needs. `compute_of` shows the machine row's
  readiness for a machine-only entry rather than a spurious local gap.
- **Machines:** the opt-in `--appliances` onboarding stays, documented under the capability's
  safety mapping.
- **Docs:** the catalog guide and `entries.md` explain machine-required entries as a category.
- **No Experiments gating:** the capability is baseline / on by default (§3.2).

## 6. Scope / non-goals

- Not proposing to run appliances on the person's *own* computer's Docker (even if present): the
  disposable-machine boundary is the safety posture. (Could be revisited later, explicitly.)
- Not proposing to change the baseline local sandbox.
- Not auto-enabling the capability: it is opt-in per machine (`--appliances`), and an entry that
  needs it is usable only once such a machine is added.

## 7. Decisions for the maintainers (these are yours, not the implementer's)

1. Is "a sandbox-extending capability, proposed via RFC, reviewed and ratified by the maintainers,
   landed as baseline, and surfaced honestly on the entry's card" the process Haskap wants to
   adopt as precedent? (Baseline, not Experiment-gated — because refusing to ship it would trim
   the OSS.)
2. Is `compute.local = false` (machine-required) an allowed entry shape, with the category-aware
   invariant — i.e. may the guard tests become category-aware rather than "every entry is local"?
3. What must be true before a sandbox-extending capability is accepted into the baseline (the
   controls-and-safety mapping of §3.3, a live-validated reference entry, …)?
4. Does `machine-appliance` ship as the first instance under this process, with ARTEX as its
   reference entry?

## 8. Rollout

If adopted: land `machine-appliance` as **baseline** (on by default), with the category-aware
support model and the machine-required card badge, and ARTEX as the reference entry — usable once
the person adds an `--appliances` machine. Iterate through the normal review process. Nothing is
hidden behind a gate; the card tells the person what the entry needs.

## 9. ARTEX's optional Ghidra sidecar (now offered)

ARTEX ships an **opt-in** Ghidra static-analysis sidecar (`docker-compose.ghidra.yml`) that powers
its seven `ghidra_*` binary-analysis tools (`ghidra_analyze`, `ghidra_decompile`,
`ghidra_attack_surface`, …). It is **off in ARTEX's default deployment** — the base and GHCR compose
files do not start it, and there the tools report "not configured". The entry keeps that default for
the plain `test` entry point, and now offers the feature through a second entry point,
`test-binaries`, which matches upstream's own "layer the overlay" choice: a per-run decision, so a
run that does not need reverse engineering pays none of its cost.

When `test-binaries` is chosen, the launcher reproduces `docker-compose.ghidra.yml` on the machine's
Docker: it pins `biniamfd/ghidra-headless-rest` by the overlay's exact digest
(`sandbox.appliance.optional_images`, so the image is pinned and audited but **not** pre-pulled with
the appliance's images), pulls it by digest, and starts it on an **internal, egress-less** network
(`--internal`; no host port) with the overlay's hardening (read-only root; `/tmp`, `/var/tmp`,
`/home/ghidra` tmpfs with `uid=10001`; `--cap-drop ALL`; `no-new-privileges`; `--pids-limit 256`;
`--memory 4g`; `--cpus 2.0`; `MAX_CONCURRENT_ANALYSES=1`; uploads capped at 512 MiB). The panel runs
the tools, is pointed at the sidecar with `ARTEX_GHIDRA_URL=http://ghidra:9090`, and joins that
network; the worker never touches it (ARTEX forbids panel→worker forwarding of `ARTEX_*`, and the
sidecar attaches to that network alone). The sidecar and its net are torn down with the rest of the
appliance when the run ends. The published image is `linux/amd64` only, so the launcher starts it
with `--platform linux/amd64`: native on an x86-64 machine, emulated on arm64 (slower, but working);
if a machine cannot run it the sidecar does not become healthy and the run refuses with a clear
message rather than quietly dropping the capability.

**Validated live** (2026-12-15, x86-64, on the machine's own rootful Docker):

- *Sidecar and tools, end to end.* The pinned image (`sha256:971591a3…`, 2.89 GB, `linux/amd64`)
  was pulled and started with the launcher's exact flags and was healthy in ~8 s. Driven over the
  internal network it answered all seven tools: `ghidra-11.3.2`; an upload→analyze job
  (`queued`→`running`→`done`, 27 functions); `ghidra_attack_surface`, which correctly ranked a
  planted unsafe `strcpy`/`vulnerable_copy` at the top; `ghidra_decompile`, which recovered
  `check_password`'s source and its hard-coded string; `ghidra_strings`; and SHA-256 dedup
  (`cache_hit`).
- *Appliance wiring, through the product path.* The real `start_ghidra`/`start_panel` (with
  `cfg.ghidra`) brought the whole appliance up: the panel carries `ARTEX_GHIDRA_URL=http://ghidra:9090`
  with an empty key and joins the internal net; the sidecar attaches to that **egress-less net
  alone**; and from inside the panel that URL answers `/v1/health` (`ok`) and `/v1/version` — the
  exact reach the `ghidra_*` tools use.
- *Model-driven run (stand-in model).* Pointed at a local Qwen2.5-3B stand-in, the agent correctly
  selected and called the `ghidra_*` tools (`ghidra_status`, `ghidra_analyze` with the right path),
  confirming the tools register and the agent drives them. It did not finish a full
  download→analyze→decompile chain: the 3B stand-in could not reliably satisfy ARTEX's
  goal-decomposition JSON gate or its own web-download step — stand-in-model limits, not integration
  gaps (the tool path itself is proven above). A production-grade model drives these tools.

**Licence.** The sidecar bundles the NSA's Ghidra (Apache-2.0); the thin REST wrapper
(`github.com/biniamf/ai-reverse-engineering`) is a single-maintainer project that states **no licence
of its own**, so only the Ghidra payload's licence is relied on. Haskap neither bundles nor
redistributes the image — it is pulled by digest to run on the person's own machine, reproducing
ARTEX's own pinned default. Recorded in `THIRD_PARTY_NOTICES.md`.

A larger machine is still wanted for `test-binaries`, since the sidecar's 4 GiB is on top of the rest
of the appliance (the entry's `compute.memory_mb` gate is the baseline for the plain `test`).
