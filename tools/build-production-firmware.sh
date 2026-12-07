#!/usr/bin/env bash
# Common production build entry point for PR checks, reference builds and finalization.
# No private keys, publishing credentials or release authorization belong here.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
mode="${1:-}"
case "$mode" in
  preflight|reference) ;;
  *) echo "Usage: $0 preflight|reference" >&2; exit 2 ;;
esac
if [[ $# != 1 ]]; then exit 2; fi
# Use a clean checkout: never accidentally hash stale release files.
if [[ -e release ]]; then
  echo "Expected a clean checkout without a release directory" >&2
  exit 1
fi
git submodule status --recursive > /tmp/specter-submodules-$$
trap 'rm -f "/tmp/specter-submodules-$$"' EXIT
if grep -Eq '^[-+U]' "/tmp/specter-submodules-$$"; then
  echo "Submodule checkout does not match the source commit" >&2
  exit 1
fi
mkdir -p release/meta
git rev-parse HEAD > release/meta/source-commit.txt
cp "/tmp/specter-submodules-$$" release/meta/submodules.txt
sha256sum bootloader/keys/production/pubkeys.c > release/meta/production-pubkeys.sha256
cp bootloader/keys/production/pubkeys.c bootloader/keys/selfsigned/pubkeys.c
docker build --platform linux/amd64 -t specter-production-build .
docker image inspect --format '{{.Id}}' specter-production-build > release/meta/docker-image-id.txt
# The underlying script emits a signing message. Keep it out of PR logs:
# this is compilation parity, not a signing request.
if ! docker run --rm --platform linux/amd64 --network none \
  -v "$PWD:/app" -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
  specter-production-build ./build_firmware.sh main bootloader assemble hash ownership \
  > build.log 2>&1; then
  if [[ "$mode" == reference ]]; then cat build.log >&2; fi
  echo "Production firmware build failed (no signing request issued)" >&2
  exit 1
fi
for file in specter_upgrade.bin specter_upgrade_unsigned.bin initial_firmware.bin sha256.txt; do
  test -s "release/$file"
done
cmp release/specter_upgrade.bin release/specter_upgrade_unsigned.bin
# Recompute the manifest over the precise expected outputs; no wildcard artifacts.
(
  cd release
  sha256sum initial_firmware.bin specter_upgrade.bin specter_upgrade_unsigned.bin > sha256.presign.txt
  sha256sum --check sha256.presign.txt
)
rm release/sha256.txt
if [[ "$mode" == preflight ]]; then
  echo "Production firmware compilation and assembly passed. Not a release or signing request."
  exit 0
fi
docker run --rm --platform linux/amd64 --network none \
  -v "$PWD:/app:ro" specter-production-build \
  python3 ./bootloader/tools/upgrade-generator.py message ./release/specter_upgrade.bin \
  > release/meta/signing-message.txt
test -s release/meta/signing-message.txt
docker run --rm --platform linux/amd64 --network none \
  -v "$PWD:/app:ro" specter-production-build \
  python3 bootloader/tools/parse_pubkeys.py bootloader/keys/production/pubkeys.c \
  > release/meta/production-keys.txt
