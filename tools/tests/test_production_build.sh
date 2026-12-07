#!/usr/bin/env bash
# Offline orchestration contract test with a mock Docker executable.
set -euo pipefail
script="$(cd "$(dirname "$0")/.." && pwd)/build-production-firmware.sh"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/bin"
cat > "$root/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  build) exit 0 ;;
  image) echo sha256:mock ;;
  run)
    case "$*" in
      *build_firmware.sh*)
        if [[ "${FAIL_BUILD:-0}" == 1 ]]; then exit 1; fi
        printf 'upgrade' > release/specter_upgrade.bin
        cp release/specter_upgrade.bin release/specter_upgrade_unsigned.bin
        printf 'initial' > release/initial_firmware.bin
        printf 'manifest' > release/sha256.txt
        ;;
      *upgrade-generator.py*) echo mock-signing-message ;;
      *parse_pubkeys.py*) echo mock-production-key ;;
      *) exit 2 ;;
    esac ;;
  *) exit 2 ;;
esac
MOCK
chmod +x "$root/bin/docker"
export PATH="$root/bin:$PATH"
fixture() {
  mkdir -p "$root/$1/bootloader/keys/"{production,selfsigned}
  cd "$root/$1"
  git init -q
  git -c user.name=Test -c user.email=test@example.invalid commit --allow-empty -qm fixture
  echo 'public key fixture' > bootloader/keys/production/pubkeys.c
}
fixture preflight
bash "$script" preflight
test ! -e release/meta/signing-message.txt
test ! -e release/sha256.txt
(cd release && sha256sum --check sha256.presign.txt)
if bash "$script" reference; then echo 'Accepted stale release directory' >&2; exit 1; fi
fixture reference
bash "$script" reference
grep -qx mock-signing-message release/meta/signing-message.txt
grep -qx mock-production-key release/meta/production-keys.txt
test "$(cat release/meta/source-commit.txt)" = "$(git rev-parse HEAD)"
fixture failure
if FAIL_BUILD=1 bash "$script" preflight; then echo 'Accepted failed build' >&2; exit 1; fi
test ! -e release/meta/signing-message.txt
echo 'Production build orchestration contract passed'
