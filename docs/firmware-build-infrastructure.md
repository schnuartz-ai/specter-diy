# Firmware build infrastructure

This change is an alternative to #414, compatible with the dispatcher design in
#440. It does not replace the simulator or the existing development CI. Do not
merge #414 as well: both introduce reproducible-build.yml.

| Context | Build | Output / trust |
| --- | --- | --- |
| Native CI / #440 paired simulator | Nix, Unix and development STM32 | Experimental PR artifacts; never release signing requests |
| Production preflight | Docker, production keys, secure bootloader, assembly | Opt-in or release-tooling changes only; no release artifact upload |
| Reproducible reference build | Same production script, exact reviewed source | Unsigned artifacts, source/submodule/key-set provenance, pre-sign hashes |
| Release finalization (#416, separate PR) | Independently rebuild the exact reviewed release source | Verify offline signatures before producing final hashes and signed upgrade |

The shared production entry point is:

    bash tools/build-production-firmware.sh preflight
    bash tools/build-production-firmware.sh reference

Use a fresh checkout. The script rejects a preexisting release directory and
mismatched submodules. Compilation has no network access inside the build
container; image preparation still fetches pinned dependencies. The Docker image
ID is diagnostic metadata, not a reproducibility guarantee.

The reference workflow accepts a full 40-character commit SHA or a release tag
matching vMAJOR.MINOR.PATCH[-rcN]. It executes orchestration from the trusted
master workflow commit, independently checks candidate ancestry, and checks out
submodules only after validating the source. It never uses artifacts from PR
jobs or from the paired simulator.

To request a manual reference build (repository_dispatch needs appropriate
repository contents permission):

    gh api repos/cryptoadvance/specter-diy/dispatches \
      -f event_type=reproducible-build \
      -F 'client_payload[ref]=v1.10.5'

Signers must independently rebuild and compare the source SHA, key set,
submodules, and exact signing message. An Actions artifact is not an
attestation, and multiple signatures over a single unverified CI output do not
provide independent build verification. Restrict changes to master and release
tags with repository rulesets.

## Rollout and follow-up

- Land simulator #12, then #440 after its production contract check and required
  status-App setup. Do not change the dispatcher or grant new secrets here.
- Run production preflight on this PR and verify an upstream reference build
  against a known historical release. Compare with a separately executed build.
- Do not require the path-filtered production-preflight check globally: skipped workflows can leave required checks pending. Preserve native and simulator required checks.
- Adapt #416 to use the same production entry point in reference mode from the
  trusted orchestration checkout, then perform its existing independent
  signature verification. Do not import binaries from the reference artifact.
  #416 currently expects release/sha256.txt before finalization; update that
  consumer to explicitly use sha256.presign.txt and generate final hashes only
  after signature verification. This PR intentionally does not modify #416.
- Protect master and release tags; separately migrate the existing ARM download
  integrity check from MD5 to a verified SHA-256 digest.
- The Nix development builds remain necessary for simulator coverage. This PR
  does not claim that they use the same compiler as the Docker release build.
  The expensive production preflight is limited to release tooling changes or manual runs. Ordinary PRs retain the existing required firmware status. Release verification must still independently rebuild.
