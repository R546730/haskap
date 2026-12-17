# adapters/artex_adapter/haskap_artex/pins.py
# Purpose: The container images ARTEX's appliance is built from, each pinned by the digest of
#   its image index (the manifest list, so one pin serves both linux/amd64 and linux/arm64), at
#   the v0.7.1 release (catalog_upstream/artex). The launcher pulls each by "<ref>@<digest>"
#   through the run's recorded way out; nothing floats on a tag. The two per-task images
#   (worker, egress-proxy) are not started by the launcher: ARTEX's runner instantiates one of
#   each per task on the container daemon, so they are pulled before the run so the runner finds
#   them in the entry's image store.
# Used by: haskap_artex.orchestrate, tests/entries/test_artex_adapter.py.
#
# Verified against the registry (docker buildx imagetools inspect <ref> --format
# '{{.Manifest.Digest}}') on 2026-12-14; each index carries linux/amd64 and linux/arm64.

from __future__ import annotations

# The release the images are tagged with (also catalog_upstream/artex's pinned tag).
TAG = "0.7.1"

# Each service's image: (ref, index digest). The ref is pulled as "ref@digest".
PANEL = ("ghcr.io/baarai/artex",
         "sha256:4ff590c3234af26bfcfe0854456c5a99f19d66b81ba3c8853b3282a41f69c436")
RUNNER = ("ghcr.io/baarai/artex-runner",
          "sha256:2f5739db0e483ecbe79a38ab430e47a271619a76766f26e943ccbe1f8527a3dc")
WORKER = ("ghcr.io/baarai/artex-worker",
          "sha256:bceb73b46e20b1b9ba3b379b5228beb4f9be76a203e8a56eb2b55f71fb6481c3")
EGRESS_PROXY = ("ghcr.io/baarai/artex-egress-proxy",
                "sha256:f8b9e12604f5842974c0bd03139abe4513c8f26b2353be64ab94679dc1af881f")
POSTGRES = ("docker.io/library/postgres",
            "sha256:38fc304aa5b136f221507ef048367b45c83eb46f171b72bb944de128966a79d6")


# Returns: "<ref>@<digest>", the pull-by-digest reference for one of the pins above.
def ref(pin: tuple[str, str]) -> str:
    return f"{pin[0]}@{pin[1]}"


# The images the launcher pulls before it starts the appliance: the three it runs itself and
# the two the runner instantiates per task (so the runner finds them in the image store).
ALL = (PANEL, RUNNER, WORKER, EGRESS_PROXY, POSTGRES)

# ARTEX's optional Ghidra static-analysis sidecar (docker-compose.ghidra.yml), which powers its
# seven ghidra_* reverse-engineering tools. Off in ARTEX's default deployment (and here): it is
# pulled and started only for the `test-binaries` entry point, so it is NOT part of ALL and the
# machine's agent does not pre-pull it with the appliance's images -- the launcher pulls it by
# digest on the machine's own Docker when the run asks for it. The upstream overlay pins this
# exact digest; unlike the index pins above it is linux/amd64 only, so on an arm64 machine Docker
# runs it under emulation (slower but working) and the launcher starts it with --platform
# linux/amd64. Kept in step with the manifest's sandbox.appliance.optional_images.
GHIDRA = ("docker.io/biniamfd/ghidra-headless-rest",
          "sha256:971591a3a8448d8ed969079b452306e806f36079c3ddd298f4a618d6e2f1442d")
# The release the Ghidra sidecar image is tagged with (docker-compose.ghidra.yml); its own
# version, not ARTEX's.
GHIDRA_TAG = "1.2.1"
