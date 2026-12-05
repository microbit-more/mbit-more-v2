#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OVERLAY_FILE="${SCRIPT_DIR}/boards/bbc_microbit_v2.overlay"
CONF_FILE="${SCRIPT_DIR}/prj.conf"
OUT_DIR="${SCRIPT_DIR}/build"
OUT_HEX="${OUT_DIR}/microbit-v2-hci-uart-115200.hex"
DOCKER_IMAGE="${ZEPHYR_DOCKER_IMAGE:-ghcr.io/zephyrproject-rtos/zephyr-build:main}"
ZEPHYR_BRANCH="${ZEPHYR_BRANCH:-v4.5.0}"

mkdir -p "${OUT_DIR}"

build_with_local_west() {
    local build_dir="${OUT_DIR}/west-build"
    echo "[build-hci-hex] Building with local west (ZEPHYR_BASE=${ZEPHYR_BASE})"
    west build -p always -b bbc_microbit_v2 -d "${build_dir}" \
        "${ZEPHYR_BASE}/samples/bluetooth/hci_uart" -- \
        -DEXTRA_DTC_OVERLAY_FILE="${OVERLAY_FILE}" \
        -DEXTRA_CONF_FILE="${CONF_FILE}"
    cp "${build_dir}/zephyr/zephyr.hex" "${OUT_HEX}"
}

build_with_docker() {
    local cache_dir="${SCRIPT_DIR}/.west-cache"
    mkdir -p "${cache_dir}"
    echo "[build-hci-hex] Building with Docker image: ${DOCKER_IMAGE} (Zephyr ${ZEPHYR_BRANCH})"
    docker run --rm \
        -v "${SCRIPT_DIR}:/workdir/cfg:ro" \
        -v "${cache_dir}:/workdir/zephyrproject" \
        -v "${OUT_DIR}:/workdir/out" \
        "${DOCKER_IMAGE}" \
        bash -lc "
            set -euo pipefail
            git config --global --add safe.directory '*'
            if [ ! -d /workdir/zephyrproject/.west ]; then
                west init -m https://github.com/zephyrproject-rtos/zephyr --mr ${ZEPHYR_BRANCH} /workdir/zephyrproject
            fi
            cd /workdir/zephyrproject
            west update --narrow -o=--depth=1 cmsis cmsis_6 hal_nordic
            west zephyr-export
            west build -p always -b bbc_microbit_v2 -d /workdir/zephyrproject/build-microbit-v2 \
                zephyr/samples/bluetooth/hci_uart -- \
                -DEXTRA_DTC_OVERLAY_FILE=/workdir/cfg/boards/bbc_microbit_v2.overlay \
                -DEXTRA_CONF_FILE=/workdir/cfg/prj.conf
            cp /workdir/zephyrproject/build-microbit-v2/zephyr/zephyr.hex /workdir/out/microbit-v2-hci-uart-115200.hex
        "
}

if [[ "${1:-}" == "--docker" ]]; then
    build_with_docker
elif [[ -n "${ZEPHYR_BASE:-}" ]] && command -v west >/dev/null 2>&1; then
    build_with_local_west
elif command -v docker >/dev/null 2>&1; then
    build_with_docker
else
    echo "Error: neither local west (with ZEPHYR_BASE) nor docker is available." >&2
    exit 1
fi

echo ""
echo "Build succeeded: ${OUT_HEX}"
echo "Next step: Copy ${OUT_HEX} onto the MICROBIT USB drive (e.g. /Volumes/MICROBIT):"
echo "  cp \"${OUT_HEX}\" /Volumes/MICROBIT/"
