#!/usr/bin/env bash
# Runs install.sh --check against made-up Jetsons and checks what it decides.
# The fixture trees are synthetic: they exercise the parsing and the decisions,
# they do not prove a build works on that hardware.
set -euo pipefail
cd "$(dirname "$0")/.."
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
pass=0; fail=0

# mk NAME MODEL COMPATIBLE L4T_LINE OS MEM_KB [CUDA_VER] [nvcc]
mk() {
  local d="$TMP/$1"
  mkdir -p "$d/proc/device-tree" "$d/etc/systemd/system" "$d/usr/local"
  printf '%s\0' "$2" > "$d/proc/device-tree/model"
  printf '%s' "$3" | tr ' ' '\0' > "$d/proc/device-tree/compatible"
  [[ -n "$4" ]] && printf '%s\n' "$4" > "$d/etc/nv_tegra_release"
  printf 'PRETTY_NAME="%s"\n' "$5" > "$d/etc/os-release"
  printf 'MemTotal:       %s kB\n' "$6" > "$d/proc/meminfo"
  if [[ -n "${7:-}" ]]; then
    mkdir -p "$d/usr/local/cuda-$7/bin"
    if [[ "${8:-}" == "nvcc" ]]; then touch "$d/usr/local/cuda-$7/bin/nvcc"; chmod +x "$d/usr/local/cuda-$7/bin/nvcc"; fi
  fi
}

# expect NAME "text that must appear" ...
expect() {
  local name="$1"; shift
  local out want ok=1
  out="$(ANYJETSON_TEST_ROOT="$TMP/$name" bash ./install.sh --check ${EXTRA_ARGS:-} 2>&1)" || { echo "$out"; ok=0; }
  for want in "$@"; do
    if ! grep -qF -- "$want" <<<"$out"; then echo "  [$name] missing: $want"; ok=0; fi
  done
  if (( ok )); then pass=$((pass+1)); echo "ok   $name"; else fail=$((fail+1)); echo "FAIL $name"; echo "$out" | sed 's/^/     | /'; fi
}

export ANYJETSON_FAKE_DF="/ ext4 12000000
/mnt/nvme ext4 200000000
/mnt/usb exfat 900000000"

# 1. The reference node: AGX Xavier 32 GB, JetPack 5, with a model server already running.
mk xavier "Jetson-AGX" "nvidia,galen nvidia,jetson-xavier nvidia,tegra194" \
   "# R35 (release), REVISION: 6.4, GCID: 1, BOARD: t186ref, EABI: aarch64, DATE: x" "Ubuntu 20.04.6 LTS" 31900000 11.4 nvcc
printf '[Service]\nExecStart=/mnt/nvme/llama/build/bin/llama-server --port 8090\n' > "$TMP/xavier/etc/systemd/system/llama-server.service"
printf '[Service]\nExecStart=/usr/bin/python3 /home/x/photo.py\n' > "$TMP/xavier/etc/systemd/system/photo.service"
ANYJETSON_FAKE_PORT_BUSY=1 expect xavier \
  "Xavier, tegra194" "JetPack            5 (L4T 35.6.4)" "sm_72" "Status             reference" \
  "UD-Q3_K_XL" "large tier" "/mnt/nvme/anyjetson" "Tegra guard        on" \
  "service llama-server.service" "port 8090          in use" "Result: READY WITH --wipe"
if grep -q "photo.service" <<<"$(ANYJETSON_TEST_ROOT="$TMP/xavier" bash ./install.sh --check)"; then
  echo "FAIL xavier: an unrelated service was listed as a conflict"; fail=$((fail+1)); fi

# 2. Fresh AGX Orin 64 GB on JetPack 6, compiler not installed yet.
mk orin64 "NVIDIA Jetson AGX Orin Developer Kit" "nvidia,p3737-0000+p3701-0005 nvidia,tegra234" \
   "# R36 (release), REVISION: 4.3, GCID: 1, BOARD: generic, EABI: aarch64, DATE: x" "Ubuntu 22.04.5 LTS" 64300000 12.6
expect orin64 "Orin, tegra234" "JetPack            6" "sm_87" "Status             untested" \
  "compiler not installed yet" "UD-Q4_K_XL" "xl tier" "Tegra guard        off" \
  "nothing that collides" "Result: READY"

# 3. Orin Nano 8 GB on JetPack 6: small model, two compile jobs.
mk nano8 "NVIDIA Jetson Orin Nano Developer Kit" "nvidia,p3768-0000+p3767-0005 nvidia,tegra234" \
   "# R36 (release), REVISION: 4.3, GCID: 1, BOARD: generic, EABI: aarch64, DATE: x" "Ubuntu 22.04.5 LTS" 7800000 12.6 nvcc
expect nano8 "Qwen3-4B" "small tier" "2 compile jobs" "Result: READY"

# 4. Orin NX 16 GB on JetPack 5.
mk nx16 "NVIDIA Orin NX Developer Kit" "nvidia,p3509-0000+p3767-0000 nvidia,tegra234" \
   "# R35 (release), REVISION: 5.0, GCID: 1, BOARD: t186ref, EABI: aarch64, DATE: x" "Ubuntu 20.04.6 LTS" 15700000 11.4 nvcc
expect nx16 "JetPack            5" "sm_87" "untested" "Qwen2.5-Coder-7B" "medium tier" "Tegra guard        on" "4 compile jobs"

# 5. Thor on JetPack 7 with no CUDA installed: version comes from the package sources.
mk thor "NVIDIA Jetson AGX Thor Developer Kit" "nvidia,p3971-0089+p3834-0008 nvidia,tegra264" \
   "# R39 (release), REVISION: 2.1, GCID: 1, BOARD: generic, EABI: aarch64, DATE: x" "Ubuntu 24.04.2 LTS" 125000000
ANYJETSON_FAKE_APT_CUDA=13.2 expect thor "Thor, tegra264" "JetPack            7" "detected at build time" \
  "13.2 available from this Jetson's package sources" "xl tier" "Result: READY"

# 6. Same Thor, nothing offering CUDA: must refuse.
expect thor "No CUDA toolkit is installed" "Result: NOT READY"

# 7. Original Nano on JetPack 4: reported, refused.
mk nano4 "NVIDIA Jetson Nano Developer Kit" "nvidia,p3450-0000 nvidia,jetson-nano nvidia,tegra210" \
   "# R32 (release), REVISION: 7.6, GCID: 1, BOARD: t210ref, EABI: aarch64, DATE: x" "Ubuntu 18.04.6 LTS" 4050000 10.2 nvcc
expect nano4 "JetPack            4" "Status             unsupported" "JetPack 4 (L4T 32" "Result: NOT READY"

# 8. Not a Jetson at all.
mk pc "" "" "" "Ubuntu 24.04 LTS" 16000000
expect pc "not an NVIDIA Jetson" "Result: NOT READY"

# 9. Disk too small.
ANYJETSON_FAKE_DF="/ ext4 12000000" expect orin64 "needs about" "Result: NOT READY"

# 10. Ollama present counts as a conflict; --model and --skip-model are honoured.
mk orin32 "NVIDIA Jetson AGX Orin" "nvidia,tegra234" \
   "# R36 (release), REVISION: 4.0, GCID: 1, BOARD: generic, EABI: aarch64, DATE: x" "Ubuntu 22.04.5 LTS" 31000000 12.6 nvcc
mkdir -p "$TMP/orin32/usr/local/bin"; touch "$TMP/orin32/usr/local/bin/ollama"; chmod +x "$TMP/orin32/usr/local/bin/ollama"
expect orin32 "ollama Ollama" "large tier" "Result: READY WITH --wipe"
EXTRA_ARGS="--model small" expect orin32 "small tier"
EXTRA_ARGS="--skip-model" expect orin32 "none (--skip-model)"

echo
echo "$pass passed, $fail failed"
(( fail == 0 ))
