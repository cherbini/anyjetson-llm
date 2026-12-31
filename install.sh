#!/usr/bin/env bash
# anyjetson-llm: turn-key Qwen on any NVIDIA Jetson, on native llama.cpp.
#
#   curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash
#   curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | bash -s -- --check
#
# Copyright 2026 John Cherbini. Licensed under the Apache License, Version 2.0.
# The llama.cpp patches under patches/xaviernx-llm/ are by Ar-Ray-code
# (https://github.com/Ar-Ray-code/XavierNX-LLM, Apache-2.0). See NOTICE.

set -euo pipefail

VERSION="0.6.0"
REPO_URL="https://github.com/cherbini/anyjetson-llm"
LLAMA_REPO="https://github.com/ggml-org/llama.cpp.git"
# The commit the XavierNX-LLM patches apply to. Every node of a cluster must run
# the same commit, so this is pinned here and nowhere else.
LLAMA_COMMIT="59b716523f1ba73be12a9f0f51eb4c072b7fa523"
CMAKE_FALLBACK_VERSION="3.31.10"

PREFIX="/opt/anyjetson"
ETC="/etc/anyjetson"
SVC_USER="anyjetson"
UNIT_SERVER="anyjetson-llama.service"
UNIT_GUARD="anyjetson-cache-guard.service"
UNIT_GATEWAY="anyjetson-gateway.service"
UNIT_RPC="anyjetson-rpc.service"
UNIT_POOL="anyjetson-pool.service"
RUN_DIR="/var/lib/anyjetson-run"

# Test hook: tests/run.sh points this at a fixture tree. Never set it on a real node.
R="${ANYJETSON_TEST_ROOT:-}"
in_test() { [[ -n "$R" ]]; }

# ---- options -------------------------------------------------------------------------
MODE="install"          # install | check | uninstall
WIPE=0
CONFIRM_WIPE=""
DATA_DIR=""
PORT=8090
MODEL_OVERRIDE=""
JOBS=""
CACHE_GUARD="auto"      # auto | on | off
POWER="max"             # max | keep
SKIP_MODEL=0
PURGE=0
POWER_PENDING=0
ROLE="single"           # single | head | pool-worker
ROLE_SET=0              # 1 when --role was given; otherwise a joining board asks the head
ROLE_WHY=""
INVITE=""               # one code that carries the head address and a join token
TS_AUTHKEY=""
RPC_PORT=50052
JOIN=""                 # head address[:port] to join
TOKEN=""
GW_PORT=8900
ADOPT_URL=""            # head only: front an existing llama-server instead of installing one
ADOPT_KEY_FILE=""
NODE_NAME=""
GGUF_SRC=""             # any GGUF: https link, Hugging Face path, or local file
MMPROJ_SRC=""
MODEL_NAME=""
CTX_OVERRIDE=""
SHA_OVERRIDE=""
LAZY_LOAD=0

usage() {
  cat <<EOF
anyjetson-llm $VERSION

Usage: install.sh [options]

  --check               Change nothing. Print what was detected and what an install would do.
  --wipe                Allow the install on a Jetson that already runs a local model server.
                        Lists what will be stopped or removed and asks for the hostname.
  --confirm-wipe NAME   Non-interactive form of that confirmation (NAME must be the hostname).
  --data-dir DIR        Where llama.cpp and the models go (default: the disk with the most room).
  --model TIER          Force a built-in Qwen tier: xl | large | medium | small | tiny.

Any open GGUF model in place of the built-in Qwen (run again to add another):
  --gguf SRC            An https link, a Hugging Face path (owner/repo/file.gguf), or a local
                        /path/file.gguf. Multi-part files (-00001-of-0000N) are fetched whole.
  --mmproj SRC          The matching vision projector, if the model has one.
  --model-name NAME     The name clients ask for (default: taken from the file name).
  --ctx N               Context size in tokens (default 8192).
  --sha256 HEX          Expected checksum of the GGUF (first part, for multi-part files).
  --lazy-load           Keep on-disk tables on disk (needed by Qwen4-style files).

  --build-only          Build llama.cpp with CUDA and RPC and stop. No model, no services.
  --port N              Port for the model server (default 8090).
  --jobs N              Parallel compile jobs (default: chosen from the node's memory).
  --power MODE          max | keep. Switch the board to its highest power mode (default max).
  --cache-guard MODE    auto | on | off. The Tegra page-cache workaround (default auto: on for JetPack 5).
  --skip-model          Install everything but do not download a model.

Farm mode (many Jetsons behind one address):
  --role head           Also run the farm gateway on this Jetson and print the join command.
  --invite CODE         Join a farm with the one code its owner sent you (from: anyjetson invite NAME).
                        The head picks the role that suits this board and says why; --role overrides it.
  --join HOST[:PORT]    The long form of --invite: the head address. Needs --token.
  --token TOKEN         The join token the head printed.
  --gateway-port N      Port for the gateway on a head (default 8900).
  --name NAME           This node's name in the farm (default: the hostname).
  --adopt-existing URL  With --role head: put the gateway in front of a llama-server that is
                        already running at URL, and install nothing else. Needs --adopt-key-file.
  --adopt-key-file FILE File holding that server's key as LLAMA_API_KEY=...
  --tailscale-authkey K Install Tailscale if needed and connect with this key before joining.
                        For a node at another site. See docs/remote-nodes.md.

Pool mode (small boards lend their GPU to one model on the head; same wired switch only):
  --role pool-worker    Build llama.cpp and run only its RPC worker. No model is downloaded.
                        Needs --join and --token. See docs/pool-mode.md.
  --rpc-port N          Port for the RPC worker (default 50052).

  --uninstall           Stop and remove the services and $PREFIX. Add --purge to delete the models too.
  -h, --help            This text.

Not in this version yet: pool mode (one model split across Jetsons).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE="check" ;;
    --wipe) WIPE=1 ;;
    --confirm-wipe) CONFIRM_WIPE="${2:?--confirm-wipe needs the hostname}"; WIPE=1; shift ;;
    --data-dir) DATA_DIR="${2:?--data-dir needs a path}"; shift ;;
    --model) MODEL_OVERRIDE="${2:?--model needs a tier}"; shift ;;
    --port) PORT="${2:?--port needs a number}"; shift ;;
    --jobs) JOBS="${2:?--jobs needs a number}"; shift ;;
    --power) POWER="${2:?--power needs max or keep}"; shift ;;
    --cache-guard) CACHE_GUARD="${2:?--cache-guard needs auto, on or off}"; shift ;;
    --skip-model) SKIP_MODEL=1 ;;
    --gguf) GGUF_SRC="${2:?--gguf needs a link or path}"; shift ;;
    --mmproj) MMPROJ_SRC="${2:?--mmproj needs a link or path}"; shift ;;
    --model-name) MODEL_NAME="${2:?--model-name needs a name}"; shift ;;
    --ctx) CTX_OVERRIDE="${2:?--ctx needs a number}"; shift ;;
    --sha256) SHA_OVERRIDE="${2:?--sha256 needs a checksum}"; shift ;;
    --lazy-load) LAZY_LOAD=1 ;;
    --build-only) MODE="build" ;;
    --uninstall) MODE="uninstall" ;;
    --purge) PURGE=1 ;;
    --role) ROLE="${2:?--role needs head or single}"; ROLE_SET=1; shift ;;
    --invite) INVITE="${2:?--invite needs the code}"; shift ;;
    --join) JOIN="${2:?--join needs the head address}"; shift ;;
    --token) TOKEN="${2:?--token needs the join token}"; shift ;;
    --gateway-port) GW_PORT="${2:?--gateway-port needs a number}"; shift ;;
    --name) NODE_NAME="${2:?--name needs a name}"; shift ;;
    --adopt-existing) ADOPT_URL="${2:?--adopt-existing needs a URL}"; shift ;;
    --tailscale-authkey) TS_AUTHKEY="${2:?--tailscale-authkey needs a key}"; shift ;;
    --rpc-port) RPC_PORT="${2:?--rpc-port needs a number}"; shift ;;
    --adopt-key-file) ADOPT_KEY_FILE="${2:?--adopt-key-file needs a path}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

# An invite code is "aj1." then base64url of host:port:token.
if [[ -n "$INVITE" ]]; then
  [[ -z "$JOIN$TOKEN" ]] || { echo "Use --invite, or --join with --token, not both." >&2; exit 2; }
  [[ "$INVITE" == aj1.* ]] || { echo "That does not look like an invite code (it starts with aj1.)." >&2; exit 2; }
  inv_body="$(printf '%s' "${INVITE#aj1.}" | tr '_-' '/+')"
  while (( ${#inv_body} % 4 )); do inv_body+="="; done
  inv_raw="$(printf '%s' "$inv_body" | base64 -d 2>/dev/null || true)"
  if [[ "$inv_raw" =~ ^([A-Za-z0-9.-]+):([0-9]+):([A-Za-z0-9_-]+)$ ]]; then
    JOIN="${BASH_REMATCH[1]}:${BASH_REMATCH[2]}"; TOKEN="${BASH_REMATCH[3]}"
  else
    echo "The invite code is damaged. Copy the whole line again, or ask for a new one." >&2; exit 2
  fi
fi
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "--port must be a number" >&2; exit 2; }
[[ "$GW_PORT" =~ ^[0-9]+$ ]] || { echo "--gateway-port must be a number" >&2; exit 2; }
case "$ROLE" in single|head|pool-worker) ;; *) echo "--role must be head, pool-worker or single" >&2; exit 2 ;; esac
[[ "$RPC_PORT" =~ ^[0-9]+$ ]] || { echo "--rpc-port must be a number" >&2; exit 2; }
if [[ "$ROLE" == "pool-worker" && -z "$JOIN" ]]; then echo "--role pool-worker needs --join and --token." >&2; exit 2; fi
if [[ -n "$JOIN" ]]; then
  [[ "$ROLE" != "head" ]] || { echo "A head cannot --join another head." >&2; exit 2; }
  [[ -n "$TOKEN" ]] || { echo "--join needs --token (the head prints both)." >&2; exit 2; }
fi
if [[ -n "$ADOPT_URL" ]]; then
  [[ "$ROLE" == "head" && -n "$ADOPT_KEY_FILE" ]] || { echo "--adopt-existing needs --role head and --adopt-key-file." >&2; exit 2; }
  [[ "$ADOPT_URL" =~ ^http://[^/]+$ ]] || { echo "--adopt-existing must look like http://127.0.0.1:8090" >&2; exit 2; }
fi
[[ -z "$NODE_NAME" || "$NODE_NAME" =~ ^[A-Za-z0-9._-]{1,63}$ ]] || { echo "--name may use letters, digits, dot, dash and underscore." >&2; exit 2; }
[[ -z "$CTX_OVERRIDE" || "$CTX_OVERRIDE" =~ ^[0-9]+$ ]] || { echo "--ctx must be a number" >&2; exit 2; }
[[ -z "$SHA_OVERRIDE" || "$SHA_OVERRIDE" =~ ^[0-9a-f]{64}$ ]] || { echo "--sha256 must be 64 hex characters" >&2; exit 2; }
[[ -z "$MODEL_NAME" || "$MODEL_NAME" =~ ^[A-Za-z0-9._-]{1,63}$ ]] || { echo "--model-name may use letters, digits, dot, dash and underscore." >&2; exit 2; }
if [[ -z "$GGUF_SRC" && -n "$MMPROJ_SRC$MODEL_NAME$SHA_OVERRIDE" ]]; then echo "--mmproj, --model-name and --sha256 go with --gguf." >&2; exit 2; fi
if [[ -n "$GGUF_SRC" && -n "$MODEL_OVERRIDE" ]]; then echo "Use --gguf or --model, not both." >&2; exit 2; fi
case "$POWER" in max|keep) ;; *) echo "--power must be max or keep" >&2; exit 2 ;; esac
case "$CACHE_GUARD" in auto|on|off) ;; *) echo "--cache-guard must be auto, on or off" >&2; exit 2 ;; esac

# ---- small helpers -------------------------------------------------------------------
say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
row()  { printf '  %-18s %s\n' "$1" "$2"; }
gb()   { awk -v b="$1" 'BEGIN{printf "%.1f", b/1e9}'; }
ver_ge() { [[ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" == "$2" ]]; }

# ---- detection (reads only) ----------------------------------------------------------
detect_board() {
  BOARD_MODEL=""
  local compat=""
  [[ -r "$R/proc/device-tree/model" ]] && BOARD_MODEL="$(tr -d '\0' < "$R/proc/device-tree/model")"
  [[ -r "$R/proc/device-tree/compatible" ]] && compat="$(tr '\0' ' ' < "$R/proc/device-tree/compatible")"
  CUDA_ARCH=""
  case "$compat" in
    *tegra264*) SOC="tegra264"; SOC_NAME="Thor" ;;
    *tegra234*) SOC="tegra234"; SOC_NAME="Orin";         CUDA_ARCH=87 ;;
    *tegra194*) SOC="tegra194"; SOC_NAME="Xavier";       CUDA_ARCH=72 ;;
    *tegra186*) SOC="tegra186"; SOC_NAME="TX2";          CUDA_ARCH=62 ;;
    *tegra210*) SOC="tegra210"; SOC_NAME="Nano / TX1";   CUDA_ARCH=53 ;;
    *)          SOC="unknown";  SOC_NAME="unknown" ;;
  esac
  if in_test; then ARCH="${ANYJETSON_FAKE_ARCH:-aarch64}"; else ARCH="$(uname -m)"; fi
}

detect_l4t() {
  L4T_MAJOR=""; L4T_REV=""
  local line=""
  if [[ -r "$R/etc/nv_tegra_release" ]]; then
    line="$(head -1 "$R/etc/nv_tegra_release")"
    L4T_MAJOR="$(sed -n 's/^# R\([0-9]\+\) .*/\1/p' <<<"$line")"
    L4T_REV="$(sed -n 's/.*REVISION: \([0-9.]\+\).*/\1/p' <<<"$line")"
  fi
  if [[ -z "$L4T_MAJOR" ]] && ! in_test && have dpkg-query; then
    local v
    v="$(dpkg-query -W -f='${Version}' nvidia-l4t-core 2>/dev/null || true)"
    if [[ "$v" =~ ^([0-9]+)\.([0-9]+(\.[0-9]+)?) ]]; then
      L4T_MAJOR="${BASH_REMATCH[1]}"; L4T_REV="${BASH_REMATCH[2]}"
    fi
  fi
  JETPACK=""
  if [[ -n "$L4T_MAJOR" ]]; then
    if   (( L4T_MAJOR <= 32 )); then JETPACK=4
    elif (( L4T_MAJOR <= 35 )); then JETPACK=5
    elif (( L4T_MAJOR <= 37 )); then JETPACK=6
    elif (( L4T_MAJOR <= 39 )); then JETPACK=7
    else JETPACK="newer"; fi
  fi
  OS_NAME="$( ( . "$R/etc/os-release" 2>/dev/null && printf '%s' "${PRETTY_NAME:-}" ) || true)"
  IS_JETSON=0
  [[ -n "$L4T_MAJOR" || "$SOC" != "unknown" ]] && IS_JETSON=1
  return 0
}

detect_memory() {
  MEM_KB="$(awk '/^MemTotal:/{print $2}' "$R/proc/meminfo" 2>/dev/null || echo 0)"
  MEM_GB="$(awk -v k="$MEM_KB" 'BEGIN{printf "%.0f", k/1048576}')"
}

detect_cuda() {
  CUDA_DIR=""; CUDA_VER=""; CUDA_SOURCE="none"; HAVE_NVCC=0
  local d best=""
  for d in "$R"/usr/local/cuda-[0-9]*.[0-9]*; do
    [[ -d "$d" ]] || continue
    best="$(printf '%s\n%s\n' "$best" "${d##*/cuda-}" | sort -V | tail -1)"
  done
  if [[ -n "$best" ]]; then
    CUDA_VER="$best"; CUDA_DIR="/usr/local/cuda-$best"; CUDA_SOURCE="installed"
    [[ -x "$R$CUDA_DIR/bin/nvcc" ]] && HAVE_NVCC=1
  else
    local avail=""
    if in_test; then
      avail="${ANYJETSON_FAKE_APT_CUDA:-}"
    elif have apt-cache; then
      avail="$(apt-cache search --names-only '^cuda-nvcc-[0-9]+-[0-9]+$' 2>/dev/null \
               | sed -n 's/^cuda-nvcc-\([0-9]\+\)-\([0-9]\+\) .*/\1.\2/p' | sort -V | tail -1 || true)"
    fi
    if [[ -n "$avail" ]]; then CUDA_VER="$avail"; CUDA_DIR="/usr/local/cuda-$avail"; CUDA_SOURCE="apt"; fi
  fi
  CUDA_PKG="${CUDA_VER//./-}"
}

# Lines of "mountpoint fstype available_kb".
list_mounts() {
  if in_test; then printf '%s\n' "${ANYJETSON_FAKE_DF:-}"; return; fi
  df -PT -k 2>/dev/null | awk 'NR>1 && NF==7 {print $7, $2, $5}'
}

mount_is_readonly() {
  in_test && return 1
  [[ "$(findmnt -no OPTIONS "$1" 2>/dev/null)" =~ (^|,)ro(,|$) ]]
}

# Picks the local Linux filesystem with the most free space. Removable and
# foreign-format drives (exFAT, NTFS) are skipped: models need a real filesystem.
detect_storage() {
  DATA_MOUNT=""; DATA_AVAIL_KB=0
  local m t a
  if [[ -n "$DATA_DIR" ]]; then
    local probe="$DATA_DIR"
    while [[ ! -d "$probe" && "$probe" != "/" ]]; do probe="$(dirname "$probe")"; done
    if in_test; then
      DATA_AVAIL_KB="${ANYJETSON_FAKE_DATA_KB:-0}"
    else
      DATA_AVAIL_KB="$(df -Pk "$probe" 2>/dev/null | awk 'NR==2{print $4}' || true)"
    fi
    DATA_MOUNT="$probe"; DATA_AVAIL_KB="${DATA_AVAIL_KB:-0}"
    return 0
  fi
  while read -r m t a; do
    [[ -n "${m:-}" ]] || continue
    case "$t" in ext4|xfs|btrfs|f2fs) ;; *) continue ;; esac
    case "$m" in /boot*|/snap*|/run*|/var/lib/docker*|/media*|/proc*|/sys*|/dev*) continue ;; esac
    mount_is_readonly "$m" && continue
    if (( a > DATA_AVAIL_KB )); then DATA_AVAIL_KB="$a"; DATA_MOUNT="$m"; fi
  done < <(list_mounts)
  if [[ "$DATA_MOUNT" == "/" ]]; then DATA_DIR="/var/lib/anyjetson"
  elif [[ -n "$DATA_MOUNT" ]]; then DATA_DIR="$DATA_MOUNT/anyjetson"; fi
  return 0
}

# Power modes come from /etc/nvpmodel.conf, whose IDs differ per board. The
# highest is MAXN_SUPER, then MAXN; boards with neither (Xavier NX) get the
# mode with the most watts, then the most cores.
detect_power() {
  POWER_NOW_ID=""; POWER_NOW="not read"; POWER_MAX_ID=""; POWER_MAX=""
  local conf="$R/etc/nvpmodel.conf" status="$R/var/lib/nvpmodel/status" modes=""
  [[ -r "$conf" ]] && modes="$(sed -n 's/^< POWER_MODEL ID=\([0-9]\+\) NAME=\([A-Za-z0-9_]\+\) >.*/\1 \2/p' "$conf")"
  if [[ -n "$modes" ]]; then
    local best
    best="$(awk '
      { id=$1; name=$2; score=0
        if (name == "MAXN_SUPER") score = 3000000
        else if (name == "MAXN") score = 2000000
        else {
          w=0; c=0
          if (match(name, /[0-9]+W/))    w = substr(name, RSTART, RLENGTH-1) + 0
          if (match(name, /[0-9]+CORE/)) c = substr(name, RSTART, RLENGTH-4) + 0
          if (name ~ /_ALL/) c = 99
          score = w * 1000 + c
        }
        if (score > top) { top=score; out=id " " name }
      }
      END { print out }' <<<"$modes")"
    POWER_MAX_ID="${best%% *}"; POWER_MAX="${best#* }"
  fi
  if [[ -r "$status" ]]; then
    POWER_NOW_ID="$(sed -n 's/^pmode:0*\([0-9]\)/\1/p' "$status" | head -1 || true)"
  elif ! in_test && have nvpmodel && [[ $EUID -eq 0 ]]; then
    POWER_NOW_ID="$(nvpmodel -q 2>/dev/null | sed -n '2p' | tr -dc '0-9' || true)"
  fi
  if [[ -n "$POWER_NOW_ID" && -n "$modes" ]]; then
    POWER_NOW="$(awk -v id="$POWER_NOW_ID" '$1 == id {print $2}' <<<"$modes")"
    [[ -n "$POWER_NOW" ]] || POWER_NOW="mode $POWER_NOW_ID"
  fi
  return 0
}

detect_network() {
  NET_IP=""; HAVE_TAILSCALE=0; TS_IP=""
  in_test && return 0
  have ip && NET_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]\+\).*/\1/p' | head -1 || true)"
  if have tailscale; then
    HAVE_TAILSCALE=1
    TS_IP="$(tailscale ip -4 2>/dev/null | head -1 || true)"
  fi
  return 0
}

# What already on this Jetson would collide with the install.
# Each entry: "kind|name|what --wipe does".
detect_conflicts() {
  CONFLICTS=()
  local f name
  for f in "$R"/etc/systemd/system/*.service; do
    [[ -f "$f" ]] || continue
    name="$(basename "$f")"
    [[ "$name" == anyjetson-* ]] && continue
    grep -qE '^ExecStart=.*(llama-server|rpc-server|ollama)' "$f" 2>/dev/null || continue
    if ! in_test; then
      systemctl is-active --quiet "$name" 2>/dev/null || systemctl is-enabled --quiet "$name" 2>/dev/null || continue
    fi
    CONFLICTS+=("service|$name|stop and disable it (its files stay)")
  done
  if [[ -x "$R/usr/local/bin/ollama" || -x "$R/usr/bin/ollama" ]]; then
    CONFLICTS+=("ollama|Ollama|remove the program and its model store in /usr/share/ollama")
  fi
  local busy=""
  if in_test; then
    busy="${ANYJETSON_FAKE_PORT_BUSY:-}"
  elif have ss; then
    busy="$(ss -ltnH "sport = :$PORT" 2>/dev/null | head -1 || true)"
    # Our own server holding the port is a re-install, not a conflict.
    if [[ -n "$busy" ]] && systemctl is-active --quiet "$UNIT_SERVER" 2>/dev/null; then busy=""; fi
  fi
  [[ -n "$busy" ]] && CONFLICTS+=("port|$PORT|must be free once the services above are stopped")
  return 0
}

# ---- model table ---------------------------------------------------------------------
# Tier is chosen from the memory the board reports (a 32 GB board reports ~30).
# File entries: "url|sha256|bytes|filename". Qwen4 is pinned to one Hugging Face
# revision because its quantized files have been re-uploaded since release.
HF_Q4="https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda"
Q4_TABLE="$HF_Q4/UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00002-of-00002.gguf|419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4|11520258240|Qwen4-35B-A3B-UD-Q3_K_XL-00002-of-00002.gguf"
Q4_MMPROJ="$HF_Q4/mmproj-F16.gguf|3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6|899283200|mmproj-F16.gguf"

# Turns what the user gave --gguf into a link or a local path.
resolve_src() {
  local s="$1" owner rest
  case "$s" in
    http://*|https://*|/*) printf '%s' "$s" ;;
    */*/*.gguf)
      owner="${s%%/*}"; rest="${s#*/}"
      printf 'https://huggingface.co/%s/%s/resolve/main/%s' "$owner" "${rest%%/*}" "${rest#*/}" ;;
    *) return 1 ;;
  esac
}

custom_model_plan() {
  local url name base total n i part
  url="$(resolve_src "$GGUF_SRC")" \
    || die "--gguf must be an https link, a Hugging Face path like owner/repo/file.gguf, or a local /path/file.gguf."
  name="$(basename "${url%%\?*}")"
  [[ "$name" == *.gguf ]] || die "--gguf must point at a .gguf file."
  MODEL_TIER="custom"; MODEL_MAIN="$name"; MODEL_CTX="${CTX_OVERRIDE:-8192}"; MODEL_LAZY="$LAZY_LOAD"; MODEL_MMPROJ=""
  MODEL_LABEL="$name (your own GGUF)"
  MODEL_NOTE="not checked against this board's memory; if it does not fit, the self-test says so"
  MODEL_FILES=()
  base="${name%.gguf}"
  if [[ "$name" =~ ^(.*)-00001-of-([0-9]{5})\.gguf$ ]]; then
    base="${BASH_REMATCH[1]}"; total="${BASH_REMATCH[2]}"; n=$(( 10#$total ))
    for (( i = 1; i <= n; i++ )); do
      part="$(printf '%s-%05d-of-%s.gguf' "$base" "$i" "$total")"
      if (( i == 1 )); then MODEL_FILES+=("${url%/*}/$part|${SHA_OVERRIDE:--}|0|$part")
      else MODEL_FILES+=("${url%/*}/$part|-|0|$part"); fi
    done
  else
    MODEL_FILES=("$url|${SHA_OVERRIDE:--}|0|$name")
  fi
  if [[ -n "$MMPROJ_SRC" ]]; then
    url="$(resolve_src "$MMPROJ_SRC")" || die "--mmproj must be a link, a Hugging Face path or a local path."
    MODEL_MMPROJ="$(basename "${url%%\?*}")"
    MODEL_FILES+=("$url|-|0|$MODEL_MMPROJ")
  fi
  MODEL_ID="$MODEL_NAME"
  [[ -n "$MODEL_ID" ]] || MODEL_ID="$(printf '%s' "$base" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9._\n-' '-' | cut -c1-63)"
  MODEL_BYTES=0
}

model_plan() {
  if [[ -n "$GGUF_SRC" ]]; then custom_model_plan; return 0; fi
  local tier="$MODEL_OVERRIDE"
  if [[ -z "$tier" ]]; then
    if   (( MEM_GB >= 56 )); then tier="xl"
    elif (( MEM_GB >= 28 )); then tier="large"
    elif (( MEM_GB >= 12 )); then tier="medium"
    elif (( MEM_GB >= 6  )); then tier="small"
    else tier="tiny"; fi
  fi
  MODEL_TIER="$tier"; MODEL_FILES=(); MODEL_MMPROJ=""; MODEL_LAZY=0; MODEL_NOTE=""
  case "$tier" in
    xl)
      MODEL_ID="qwen4-35b-a3b"; MODEL_LABEL="Qwen4-35B-A3B, UD-Q4_K_XL, with vision"; MODEL_CTX=32768
      MODEL_FILES=(
        "$HF_Q4/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf|a890a0e126b81d9718d67d35f848c6e92d63d25e34984d4d2d663cedb40fd9ce|25096552544|Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
        "${Q4_TABLE//UD-Q3_K_XL/UD-Q4_K_XL}" "$Q4_MMPROJ")
      MODEL_MAIN="Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"; MODEL_MMPROJ="mmproj-F16.gguf"; MODEL_LAZY=1
      MODEL_NOTE="not yet run by this project on a 64 GB board" ;;
    large)
      MODEL_ID="qwen4-35b-a3b"; MODEL_LABEL="Qwen4-35B-A3B, UD-Q3_K_XL, with vision"; MODEL_CTX=16384
      MODEL_FILES=(
        "$HF_Q4/UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf|00a6fed8ad4548162940ba7e112ab9150f416fd452da5b78394bfc043aa9b5be|19360743520|Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf"
        "$Q4_TABLE" "$Q4_MMPROJ")
      MODEL_MAIN="Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf"; MODEL_MMPROJ="mmproj-F16.gguf"; MODEL_LAZY=1
      MODEL_NOTE="the reference node's model (about 16 tokens/second on an AGX Xavier 32 GB)" ;;
    medium)
      MODEL_ID="qwen2.5-coder-7b"; MODEL_LABEL="Qwen2.5-Coder-7B-Instruct, Q4_K_M"; MODEL_CTX=16384
      MODEL_FILES=("https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q4_k_m.gguf|509287f78cb4d4cf6b3843734733b914b2c158e43e22a7f4bf5e963800894d3c|4683073536|qwen2.5-coder-7b-instruct-q4_k_m.gguf")
      MODEL_MAIN="qwen2.5-coder-7b-instruct-q4_k_m.gguf"
      MODEL_NOTE="Qwen4-35B does not fit this board alone; it can join a pool for it later" ;;
    small)
      MODEL_ID="qwen3-4b"; MODEL_LABEL="Qwen3-4B, Q4_K_M"; MODEL_CTX=8192
      MODEL_FILES=("https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf|7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5|2497280256|Qwen3-4B-Q4_K_M.gguf")
      MODEL_MAIN="Qwen3-4B-Q4_K_M.gguf"
      MODEL_NOTE="Qwen4-35B does not fit this board alone; it can join a pool for it later" ;;
    tiny)
      MODEL_ID="qwen3-1.7b"; MODEL_LABEL="Qwen3-1.7B, Q8_0"; MODEL_CTX=4096
      MODEL_FILES=("https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q8_0.gguf|061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a|1834426016|Qwen3-1.7B-Q8_0.gguf")
      MODEL_MAIN="Qwen3-1.7B-Q8_0.gguf"
      MODEL_NOTE="smallest Qwen; meant for 4 GB boards" ;;
    *) die "Unknown model tier '$tier' (use xl, large, medium, small or tiny)." ;;
  esac
  [[ -z "$CTX_OVERRIDE" ]] || MODEL_CTX="$CTX_OVERRIDE"
  MODEL_BYTES=0
  local e b
  for e in "${MODEL_FILES[@]}"; do IFS='|' read -r _ _ b _ <<<"$e"; MODEL_BYTES=$(( MODEL_BYTES + b )); done
  (( SKIP_MODEL )) && MODEL_BYTES=0
  return 0
}

# ---- verdict -------------------------------------------------------------------------
# SUPPORT: reference | untested | unsupported.  BLOCKERS: reasons an install cannot start.
assess() {
  BLOCKERS=(); SUPPORT="untested"; SUPPORT_WHY=""
  if (( ! IS_JETSON )); then
    SUPPORT="unsupported"; BLOCKERS+=("This is not an NVIDIA Jetson (no L4T release file and no Tegra chip found).")
  elif [[ "$ARCH" != "aarch64" ]]; then
    SUPPORT="unsupported"; BLOCKERS+=("Unexpected CPU architecture: $ARCH.")
  elif [[ "$JETPACK" == "4" ]]; then
    SUPPORT="unsupported"
    BLOCKERS+=("JetPack 4 (L4T $L4T_MAJOR, CUDA 10.2, GCC 7) cannot build the pinned llama.cpp. Re-flash to JetPack 5 or later if the board supports it.")
  elif [[ -z "$JETPACK" ]]; then
    SUPPORT_WHY="the L4T version could not be read; treating it as a current JetPack"
  elif [[ "$JETPACK" == "5" && "$SOC" == "tegra194" ]]; then
    SUPPORT="reference"; SUPPORT_WHY="same board family and JetPack as the node this recipe comes from"
  else
    SUPPORT_WHY="same recipe as the reference node, not yet run on this board and JetPack"
  fi
  if (( IS_JETSON )) && [[ "$SUPPORT" != "unsupported" ]]; then
    [[ -n "$CUDA_VER" ]] || BLOCKERS+=("No CUDA toolkit is installed and none is offered by this Jetson's package sources.")
    NEED_KB=$(( MODEL_BYTES / 1024 + 8 * 1024 * 1024 ))
    if [[ -z "$DATA_MOUNT" ]]; then
      BLOCKERS+=("No suitable disk found for the models. Pass --data-dir.")
    elif (( DATA_AVAIL_KB < NEED_KB )); then
      BLOCKERS+=("$DATA_DIR has $(( DATA_AVAIL_KB / 1048576 )) GB free; this install needs about $(( NEED_KB / 1048576 )) GB. Add an NVMe or SSD, or pass --data-dir.")
    fi
  fi
  USE_GUARD=0
  case "$CACHE_GUARD" in
    on) USE_GUARD=1 ;;
    auto) [[ "$JETPACK" == "5" ]] && USE_GUARD=1 ;;
  esac
  if [[ -z "$JOBS" ]]; then
    local n
    if in_test; then n=8; else n="$(nproc 2>/dev/null || echo 2)"; fi
    # nvcc needs more than 1.5 GB per job; -j4 hangs an 8 GB board (XavierNX-LLM notes).
    if   (( MEM_GB < 12 )); then JOBS=2
    elif (( MEM_GB < 24 )); then JOBS=4
    else JOBS=$(( n > 2 ? n - 2 : 1 )); fi
    (( JOBS > n )) && JOBS="$n"
  fi
  return 0
}

detect_all() {
  detect_board; detect_l4t; detect_memory; detect_cuda
  model_plan; detect_storage; detect_power; detect_network; detect_conflicts; assess
}

report() {
  local host
  if in_test; then host="${ANYJETSON_FAKE_HOST:-testnode}"; else host="$(hostname 2>/dev/null || echo unknown)"; fi
  say "anyjetson-llm $VERSION: node report for $host"
  say
  say "Detected"
  row "Board" "${BOARD_MODEL:-unknown} (${SOC_NAME}, ${SOC})"
  row "JetPack" "${JETPACK:-unknown}${L4T_MAJOR:+ (L4T $L4T_MAJOR.$L4T_REV)}"
  row "OS" "${OS_NAME:-unknown}"
  row "Memory" "${MEM_GB} GB"
  case "$CUDA_SOURCE" in
    installed) row "CUDA" "$CUDA_VER installed$( (( HAVE_NVCC )) || printf ', compiler not installed yet')" ;;
    apt)       row "CUDA" "$CUDA_VER available from this Jetson's package sources, not installed yet" ;;
    *)         row "CUDA" "not found" ;;
  esac
  if [[ -n "$CUDA_ARCH" ]]; then row "GPU target" "sm_$CUDA_ARCH"; else row "GPU target" "detected at build time"; fi
  if [[ -z "$POWER_MAX" ]]; then
    row "Power mode" "$POWER_NOW (no mode list found; it will be left as it is)"
  elif [[ "$POWER_NOW_ID" == "$POWER_MAX_ID" ]]; then
    row "Power mode" "$POWER_NOW (already the maximum)"
  elif [[ "$POWER" == "keep" ]]; then
    row "Power mode" "$POWER_NOW (kept; the maximum is $POWER_MAX)"
  else
    row "Power mode" "$POWER_NOW; an install switches it to $POWER_MAX"
  fi
  if ! in_test; then
    row "Network" "${NET_IP:-no default route}$( (( HAVE_TAILSCALE )) && printf ', Tailscale %s' "${TS_IP:-installed, not connected}")"
  fi
  say
  say "Support"
  row "Status" "$SUPPORT${SUPPORT_WHY:+: $SUPPORT_WHY}"
  if [[ "$SUPPORT" != "unsupported" ]]; then
    say
    say "An install would"
    row "Use disk" "${DATA_DIR:-none found} ($(( DATA_AVAIL_KB / 1048576 )) GB free)"
    row "Build" "llama.cpp ${LLAMA_COMMIT:0:12} with CUDA and RPC, $JOBS compile jobs (about an hour on a Xavier)"
    (( HAVE_NVCC )) || row "Add packages" "the CUDA $CUDA_VER compiler and headers"
    if (( SKIP_MODEL )); then
      row "Model" "none (--skip-model)"
    else
      if [[ "$MODEL_TIER" == "custom" ]]; then
        row "Model" "$MODEL_LABEL, served as '$MODEL_ID', context $MODEL_CTX"
      else
        row "Model" "$MODEL_LABEL ($MODEL_TIER tier, $(gb "$MODEL_BYTES") GB download)"
      fi
      [[ -n "$MODEL_NOTE" ]] && row "" "$MODEL_NOTE"
    fi
    row "Serve on" "port $PORT, with an API key"
    if [[ "$ROLE" == "pool-worker" ]]; then row "Pool" "RPC worker on port $RPC_PORT for the head at $JOIN; no model of its own"
    elif [[ "$ROLE" == "head" ]]; then row "Farm" "head: gateway on port $GW_PORT"
    elif [[ -n "$JOIN" ]]; then row "Farm" "joins the head at $JOIN and answers requests with its own model"; fi
    [[ -n "$ROLE_WHY" ]] && row "Why this role" "$ROLE_WHY"
    row "Tegra guard" "$( (( USE_GUARD )) && printf 'on (page-cache workaround for JetPack 5)' || printf 'off')"
  fi
  say
  if (( ${#CONFLICTS[@]} )); then
    say "Already on this Jetson (an install needs --wipe)"
    local c kind name act
    for c in "${CONFLICTS[@]}"; do
      IFS='|' read -r kind name act <<<"$c"
      if [[ "$kind" == "port" ]]; then row "port $name" "in use; $act"
      else row "$kind $name" "--wipe would $act"; fi
    done
  else
    say "Already on this Jetson: nothing that collides with the install."
  fi
  if (( ${#BLOCKERS[@]} )); then
    say
    say "Cannot install yet"
    local b; for b in "${BLOCKERS[@]}"; do say "  - $b"; done
  fi
  say
  if (( ${#BLOCKERS[@]} )); then say "Result: NOT READY"
  elif (( ${#CONFLICTS[@]} )); then say "Result: READY WITH --wipe"
  else say "Result: READY"; fi
}

# ---- install steps -------------------------------------------------------------------
need_root() { [[ $EUID -eq 0 ]] || die "Run the install with sudo (the --check mode does not need it)."; }

confirm_wipe() {
  local host; host="$(hostname)"
  say
  say "--wipe will change this Jetson ($host):"
  local c kind name act
  for c in "${CONFLICTS[@]}"; do IFS='|' read -r kind name act <<<"$c"; say "  - $kind $name: $act"; done
  say "The operating system, user accounts and home folders are not touched."
  if [[ -n "$CONFIRM_WIPE" ]]; then
    [[ "$CONFIRM_WIPE" == "$host" ]] || die "--confirm-wipe '$CONFIRM_WIPE' does not match this Jetson's hostname ($host)."
    return 0
  fi
  [[ -r /dev/tty ]] || die "No terminal to confirm on. Re-run with --confirm-wipe $host."
  local ans
  printf 'Type the hostname (%s) to go ahead: ' "$host" > /dev/tty
  read -r ans < /dev/tty
  [[ "$ans" == "$host" ]] || die "Hostname did not match. Nothing was changed."
}

do_wipe() {
  step "Clearing what collides with the install"
  local c kind name
  for c in "${CONFLICTS[@]}"; do
    IFS='|' read -r kind name _ <<<"$c"
    case "$kind" in
      service) say "stopping $name"; systemctl disable --now "$name" >/dev/null 2>&1 || true ;;
      ollama)
        say "removing Ollama"
        systemctl disable --now ollama.service >/dev/null 2>&1 || true
        rm -f /etc/systemd/system/ollama.service /usr/local/bin/ollama /usr/bin/ollama
        rm -rf /usr/share/ollama ;;
    esac
  done
  systemctl daemon-reload
  sleep 2
  if [[ -n "$(ss -ltnH "sport = :$PORT" 2>/dev/null | head -1 || true)" ]]; then
    die "Port $PORT is still in use by something this installer does not manage. Free it, or pick another with --port."
  fi
}

set_power() {
  [[ "$POWER" == "max" && -n "$POWER_MAX_ID" && "$POWER_NOW_ID" != "$POWER_MAX_ID" ]] || return 0
  have nvpmodel || { warn "nvpmodel not found; leaving the power mode as it is."; return 0; }
  step "Switching the power mode to $POWER_MAX"
  # Some boards need a reboot for this and ask on the terminal; answer no and report it.
  nvpmodel -m "$POWER_MAX_ID" </dev/null >/dev/null 2>&1 || true
  local now
  now="$(nvpmodel -q 2>/dev/null | sed -n '2p' | tr -dc '0-9' || true)"
  if [[ "$now" == "$POWER_MAX_ID" ]]; then
    say "power mode is now $POWER_MAX"
  else
    POWER_PENDING=1
    warn "this board needs a reboot to change power mode. After the install, run: sudo nvpmodel -m $POWER_MAX_ID"
  fi
}

install_packages() {
  step "Installing build tools"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq || warn "apt-get update reported errors; continuing with the current package lists."
  apt-get install -y --no-install-recommends build-essential pkg-config git curl ca-certificates python3 >/dev/null
  if [[ ! -x "$CUDA_DIR/bin/nvcc" || ! -f "$CUDA_DIR/include/cublas_v2.h" ]]; then
    say "adding the CUDA $CUDA_VER compiler and headers"
    apt-get install -y --no-install-recommends \
        "cuda-nvcc-$CUDA_PKG" "cuda-cudart-dev-$CUDA_PKG" "libcublas-dev-$CUDA_PKG" "libcublas-$CUDA_PKG" >/dev/null \
      || apt-get install -y --no-install-recommends "cuda-toolkit-$CUDA_PKG" >/dev/null \
      || die "Could not install the CUDA $CUDA_VER build packages from this Jetson's package sources."
    apt-get install -y --no-install-recommends "cuda-nvml-dev-$CUDA_PKG" >/dev/null 2>&1 || true
  fi
  [[ -x "$CUDA_DIR/bin/nvcc" ]] || die "nvcc not found in $CUDA_DIR after installing the CUDA packages."

  CMAKE="cmake"
  local v=""
  if ! have cmake; then
    # Only take the packaged CMake when it is new enough (Ubuntu 20.04's is not).
    local cand
    cand="$(apt-cache policy cmake 2>/dev/null | sed -n 's/^ *Candidate: \([0-9.]\+\).*/\1/p' | head -1 || true)"
    if [[ -n "$cand" ]] && ver_ge "$cand" "3.18"; then
      apt-get install -y --no-install-recommends cmake >/dev/null 2>&1 || true
    fi
  fi
  have cmake && v="$(cmake --version | sed -n '1s/.* \([0-9.]\+\).*/\1/p')"
  if [[ -z "$v" ]] || ! ver_ge "$v" "3.18"; then
    # Ubuntu 20.04 (JetPack 5) ships CMake 3.16; llama.cpp's CUDA build needs 3.18.
    CMAKE="$DATA_DIR/tools/cmake/bin/cmake"
    if [[ ! -x "$CMAKE" ]]; then
      say "fetching CMake $CMAKE_FALLBACK_VERSION (the system one is ${v:-missing})"
      mkdir -p "$DATA_DIR/tools/cmake"
      curl -fsSL "https://github.com/Kitware/CMake/releases/download/v$CMAKE_FALLBACK_VERSION/cmake-$CMAKE_FALLBACK_VERSION-linux-aarch64.tar.gz" \
        | tar -xz --strip-components=1 -C "$DATA_DIR/tools/cmake"
    fi
  fi
}

# The rest of this repository (patches). Uses the checkout next to this script
# when there is one, otherwise clones it.
locate_repo() {
  local self="${BASH_SOURCE[0]:-}"
  if [[ -n "$self" && -f "$self" && -d "$(dirname "$self")/patches" ]]; then
    REPO_DIR="$(cd "$(dirname "$self")" && pwd)"
    return 0
  fi
  REPO_DIR="$PREFIX/repo"
  if [[ -d "$REPO_DIR/.git" ]]; then
    git -C "$REPO_DIR" pull -q --ff-only || warn "could not update $REPO_DIR; using the copy already there."
  else
    mkdir -p "$PREFIX"
    git clone -q --depth 1 "$REPO_URL" "$REPO_DIR"
  fi
}

build_llama() {
  step "Building llama.cpp ${LLAMA_COMMIT:0:12} (this is the long step)"
  local src="$DATA_DIR/src" bld="$DATA_DIR/build" stamp="$DATA_DIR/build/.anyjetson-build"
  local want psum
  psum="$(cat "$REPO_DIR"/patches/xaviernx-llm/*.patch | sha256sum | cut -c1-12)"
  want="$LLAMA_COMMIT cuda=$CUDA_VER arch=${CUDA_ARCH:-native} patches=$psum"
  if [[ -x "$bld/bin/llama-server" && -f "$stamp" && "$(cat "$stamp")" == "$want" ]]; then
    say "already built for this configuration; skipping"
    write_build_env
    return 0
  fi
  mkdir -p "$src"
  if [[ ! -d "$src/.git" ]]; then
    git -C "$src" init -q
    git -C "$src" remote add origin "$LLAMA_REPO"
  fi
  git -C "$src" fetch -q --depth 1 origin "$LLAMA_COMMIT"
  git -C "$src" checkout -q -f --detach FETCH_HEAD
  git -C "$src" clean -qfd
  [[ "$(git -C "$src" rev-parse HEAD)" == "$LLAMA_COMMIT" ]] || die "llama.cpp checkout is not at the pinned commit."
  local p
  for p in "$REPO_DIR"/patches/xaviernx-llm/*.patch; do
    say "applying $(basename "$p")"
    git -C "$src" apply "$p" || die "Patch $(basename "$p") does not apply to llama.cpp ${LLAMA_COMMIT:0:12}."
  done

  export PATH="$CUDA_DIR/bin:$PATH" CUDACXX="$CUDA_DIR/bin/nvcc"
  local args=(-S "$src" -B "$bld" -DCMAKE_BUILD_TYPE=Release
              -DGGML_CUDA=ON -DGGML_RPC=ON
              # Tegra's CUDA driver reports virtual memory management but
              # cuMemAddressReserve() fails, which crashes image prompts.
              -DGGML_CUDA_NO_VMM=ON
              -DCUDAToolkit_ROOT="$CUDA_DIR"
              -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF
              -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF)
  # Known chips get an explicit GPU target (CUDA 11.4 cannot detect one itself);
  # anything else is left to CMake's "native" detection.
  [[ -n "$CUDA_ARCH" ]] && args+=(-DCMAKE_CUDA_ARCHITECTURES="$CUDA_ARCH")
  rm -rf "$bld"
  "$CMAKE" "${args[@]}" > "$DATA_DIR/logs/cmake-configure.log" 2>&1 \
    || die "CMake configure failed. See $DATA_DIR/logs/cmake-configure.log"
  say "compiling with $JOBS jobs; progress is in $DATA_DIR/logs/build.log"
  "$CMAKE" --build "$bld" --target llama-server ggml-rpc-server -j "$JOBS" > "$DATA_DIR/logs/build.log" 2>&1 \
    || die "Build failed. See $DATA_DIR/logs/build.log"
  [[ -x "$bld/bin/llama-server" ]] || die "Build finished but llama-server is missing."
  printf '%s' "$want" > "$stamp"
  write_build_env
}

# Where the binaries are, for the pool commands of the anyjetson tool.
write_build_env() {
  mkdir -p "$ETC"
  printf 'BIN_DIR=%s\nCUDA_DIR=%s\nSOC=%s\nJETPACK=%s\nLLAMA_COMMIT=%s\n' \
    "$DATA_DIR/build/bin" "$CUDA_DIR" "$SOC" "$JETPACK" "$LLAMA_COMMIT" > "$ETC/build.env"
}

sha_of() { sha256sum "$1" | cut -d' ' -f1; }

fetch_file() {
  local url="$1" sha="$2" bytes="$3" dest="$4" try got
  if [[ "$url" == /* ]]; then
    [[ -r "$url" ]] || die "Cannot read the local model file $url."
    ln -sfn "$url" "$dest"
    say "using $url"
    return 0
  fi
  if [[ -f "$dest" ]]; then
    if [[ "$sha" == "-" ]]; then say "have $(basename "$dest")"; return 0; fi
    if [[ "$(stat -c %s "$dest")" == "$bytes" || "$bytes" == "0" ]] && [[ "$(sha_of "$dest")" == "$sha" ]]; then
      say "have $(basename "$dest")"; return 0
    fi
  fi
  if (( bytes > 0 )); then say "downloading $(basename "$dest") ($(gb "$bytes") GB)"
  else say "downloading $(basename "$dest")"; fi
  for try in 1 2 3 4 5; do
    curl -fL --retry 3 --retry-delay 10 -C - -sS -o "$dest.part" "$url" && break
    [[ $try -eq 5 ]] && die "Download failed after 5 attempts: $url"
    say "retry $try"; sleep 20
  done
  # A wrong link often returns a small web page, not a model.
  [[ "$(head -c 4 "$dest.part")" == "GGUF" ]] || die "$(basename "$dest") is not a GGUF file. Check the link. The download is at $dest.part"
  got="$(sha_of "$dest.part")"
  if [[ "$sha" == "-" ]]; then
    say "sha256 $got  (no expected checksum was given)"
  else
    [[ "$got" == "$sha" ]] || die "Checksum mismatch for $(basename "$dest"). The partial file is at $dest.part"
  fi
  mv "$dest.part" "$dest"
}

fetch_model() {
  (( SKIP_MODEL )) && return 0
  step "Getting the model: $MODEL_LABEL"
  MODEL_DIR="$DATA_DIR/models/$MODEL_ID"
  mkdir -p "$MODEL_DIR"
  local e url sha bytes name
  for e in "${MODEL_FILES[@]}"; do
    IFS='|' read -r url sha bytes name <<<"$e"
    fetch_file "$url" "$sha" "$bytes" "$MODEL_DIR/$name"
  done
}

ensure_user() {
  if ! id "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$RUN_DIR" --create-home --shell /usr/sbin/nologin "$SVC_USER"
  fi
  mkdir -p "$RUN_DIR"; chown "$SVC_USER":"$SVC_USER" "$RUN_DIR"; chmod 750 "$RUN_DIR"
  local g
  for g in video render; do
    if getent group "$g" >/dev/null; then usermod -aG "$g" "$SVC_USER"; fi
  done
}

write_config() {
  step "Writing the configuration and services"
  mkdir -p "$ETC"
  ensure_user

  if ! grep -q '^LLAMA_API_KEY=.' "$ETC/llama-server.env" 2>/dev/null; then
    ( umask 077; printf 'LLAMA_API_KEY=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" > "$ETC/llama-server.env" )
  fi
  chown root:"$SVC_USER" "$ETC/llama-server.env"; chmod 640 "$ETC/llama-server.env"

  # One fragment per model in models.d, so running the installer again with
  # --gguf adds a model next to the ones already there.
  mkdir -p "$ETC/models.d"
  {
    printf '; Written by anyjetson-llm %s. Context is pinned on purpose: letting the\n' "$VERSION"
    printf '; server pick it can spill the model onto the CPU.\n[*]\nn-gpu-layers = 999\nparallel = 1\njinja = true\n'
    printf '; give the memory back after 15 idle minutes; the next message reloads the model\nsleep-idle-seconds = 900\n'
  } > "$ETC/models.d/_defaults.ini"
  if (( ! SKIP_MODEL )); then
    {
      printf '[%s]\nmodel = %s\n' "$MODEL_ID" "$DATA_DIR/models/$MODEL_ID/$MODEL_MAIN"
      [[ -n "$MODEL_MMPROJ" ]] && printf 'mmproj = %s\n' "$DATA_DIR/models/$MODEL_ID/$MODEL_MMPROJ"
      printf 'c = %s\n' "$MODEL_CTX"
      # Qwen4's second file is an n-gram table that must stay on disk.
      (( MODEL_LAZY )) && printf 'load-mode = mmap\nlazy-mode = on\n'
      true
    } > "$ETC/models.d/$MODEL_ID.ini"
  fi
  {
    printf 'version = 1\n\n'
    cat "$ETC/models.d/_defaults.ini"
    local frag
    for frag in "$ETC"/models.d/*.ini; do
      [[ "$(basename "$frag")" == "_defaults.ini" ]] && continue
      printf '\n'; cat "$frag"
    done
  } > "$ETC/models.ini"

  local memdir="MemoryLimit" guard_lines=""
  [[ "$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" == "cgroup2fs" ]] && memdir="MemoryMax"
  if (( USE_GUARD )); then
    # Bounds the file cache the server may hold while reading a model, so the
    # GPU allocation finds free memory. GPU memory is not charged to this limit.
    guard_lines="$memdir=$(( (MEM_GB + 3) / 4 > 2 ? (MEM_GB + 3) / 4 : 2 ))G"
  fi
  # Xavier GPUs (SM72): XavierNX-LLM's dense-rows path. Measured on an AGX Xavier:
  # +12% on a dense 7B Q4_K_M model, +1% on Qwen4-35B (a mixture of experts).
  local sm72_line=""
  [[ "$SOC" == "tegra194" ]] && sm72_line="Environment=GGML_CUDA_SM72_DENSE_ROWS=1"
  cat > "/etc/systemd/system/$UNIT_SERVER" <<EOF
[Unit]
Description=anyjetson-llm: llama.cpp server (router mode)
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target
RequiresMountsFor=$DATA_DIR

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$RUN_DIR
EnvironmentFile=$ETC/llama-server.env
Environment=LD_LIBRARY_PATH=$DATA_DIR/build/bin:$CUDA_DIR/lib64:/usr/lib/aarch64-linux-gnu/tegra:/usr/lib/aarch64-linux-gnu/nvidia
$sm72_line
ExecStart=$DATA_DIR/build/bin/llama-server --host 0.0.0.0 --port $PORT --models-preset $ETC/models.ini --models-max 1
$guard_lines
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
  if (( USE_GUARD )); then
    # On Tegra with JetPack 5, cudaMalloc goes through NvMap, which fails instead
    # of evicting the page cache. Empty the cache as each model starts loading.
    cat > "/etc/systemd/system/$UNIT_GUARD" <<EOF
[Unit]
Description=anyjetson-llm: empty the page cache as a model starts loading
After=$UNIT_SERVER
PartOf=$UNIT_SERVER

[Service]
Type=simple
ExecStart=/bin/sh -c 'journalctl -u $UNIT_SERVER -f -n 0 -o cat | grep --line-buffered -E "spawning server instance with name=|server is exiting sleeping state" | while read -r line; do sync; echo 1 > /proc/sys/vm/drop_caches; done'
Restart=always
RestartSec=5

[Install]
WantedBy=$UNIT_SERVER
EOF
  else
    systemctl disable --now "$UNIT_GUARD" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$UNIT_GUARD"
  fi

  cat > "$ETC/node.env" <<EOF
# Written by anyjetson-llm $VERSION on $(date -u +%Y-%m-%dT%H:%M:%SZ)
ANYJETSON_VERSION=$VERSION
BOARD="$BOARD_MODEL"
SOC=$SOC
JETPACK=$JETPACK
L4T=$L4T_MAJOR.$L4T_REV
CUDA=$CUDA_VER
MEM_GB=$MEM_GB
DATA_DIR=$DATA_DIR
PORT=$PORT
LLAMA_COMMIT=$LLAMA_COMMIT
MODEL_ID=$( (( SKIP_MODEL )) && printf none || printf '%s' "$MODEL_ID")
EOF
  systemctl daemon-reload
  systemctl enable "$UNIT_SERVER" >/dev/null 2>&1
  (( USE_GUARD )) && systemctl enable "$UNIT_GUARD" >/dev/null 2>&1
  systemctl restart "$UNIT_SERVER"
  if (( USE_GUARD )); then systemctl restart "$UNIT_GUARD"; fi
}

self_test() {
  step "Self-test"
  local url="http://127.0.0.1:$PORT" _
  for _ in $(seq 1 60); do
    curl -sf --max-time 3 "$url/health" >/dev/null 2>&1 && break
    sleep 2
  done
  curl -sf --max-time 3 "$url/health" >/dev/null 2>&1 \
    || die "The model server did not come up. See: journalctl -u $UNIT_SERVER -n 80"
  say "server is up"
  (( SKIP_MODEL )) && return 0
  say "loading the model for a first prompt (a large model takes a minute or two)"
  LLM_URL="$url" LLM_KEY="$(sed -n 's/^LLAMA_API_KEY=//p' "$ETC/llama-server.env")" \
  LLM_MODEL="$MODEL_ID" LLM_VISION="$( [[ -n "$MODEL_MMPROJ" ]] && echo 1 || echo 0)" python3 - <<'PY' \
    || die "The self-test prompt failed. See: journalctl -u anyjetson-llama -n 80"
import base64, json, os, struct, sys, urllib.request, zlib

def ask(content, max_tokens):
    body = {"model": os.environ["LLM_MODEL"], "stream": False, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": content}],
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(os.environ["LLM_URL"] + "/v1/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["LLM_KEY"]})
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.load(r)
    return d["choices"][0]["message"]["content"].strip(), d.get("timings", {})

text, t = ask("Count from one to twenty in words, separated by commas.", 96)
if not text:
    sys.exit("empty reply to the text prompt")
print("text prompt: ok, %.1f tokens/second" % t.get("predicted_per_second", 0.0))

if os.environ["LLM_VISION"] == "1":
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    size = 64
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))   # a solid red square
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    uri = "data:image/png;base64," + base64.b64encode(png).decode()
    text, _ = ask([{"type": "text", "text": "What single colour fills this image? Answer with one word."},
                   {"type": "image_url", "image_url": {"url": uri}}], 16)
    if "red" not in text.lower():
        sys.exit("image prompt answered %r, expected red" % text)
    print("image prompt: ok")
PY
}

node_name() {
  local n="$NODE_NAME"
  # The dash goes last in the set: mid-set, GNU tr reads it as a range and fails.
  [[ -n "$n" ]] || n="$(hostname 2>/dev/null | tr -c 'A-Za-z0-9._\n-' '-' | cut -c1-63 || true)"
  printf '%s' "${n:-jetson}"
}

# The farm gateway: one address in front of every node. Runs on the head.
install_gateway() {
  step "Setting up the farm gateway on port $GW_PORT"
  ensure_user
  mkdir -p "$ETC" "$PREFIX/bin"
  if [[ -n "$(ss -ltnH "sport = :$GW_PORT" 2>/dev/null | head -1 || true)" ]] \
     && ! systemctl is-active --quiet "$UNIT_GATEWAY" 2>/dev/null; then
    die "Port $GW_PORT is already in use. Pick another with --gateway-port."
  fi
  install -m 755 "$REPO_DIR/cluster/gateway.py" "$PREFIX/bin/gateway.py"
  install -m 755 "$REPO_DIR/cluster/anyjetson" /usr/local/bin/anyjetson
  install -m 644 "$REPO_DIR/cluster/jobs.py" "$PREFIX/bin/jobs.py"
  local local_url="http://127.0.0.1:$PORT" key_file="$ETC/llama-server.env"
  if [[ -n "$ADOPT_URL" ]]; then local_url="$ADOPT_URL"; key_file="$ADOPT_KEY_FILE"; fi
  GW_CFG="$ETC/gateway.json" GW_NODES="$RUN_DIR/nodes.json" GW_PORT="$GW_PORT" \
  N_NAME="$(node_name)" N_URL="$local_url" N_KEY="$(sed -n 's/^LLAMA_API_KEY=//p' "$key_file" | head -1)" \
  N_BOARD="$BOARD_MODEL" N_MEM="$MEM_GB" N_JP="$JETPACK" N_VER="$VERSION" python3 - <<'PY'
import json, os, secrets, time
cfg_path, nodes_path = os.environ["GW_CFG"], os.environ["GW_NODES"]
cfg = {}
if os.path.exists(cfg_path):
    cfg = json.load(open(cfg_path))
cfg.setdefault("cluster_key", secrets.token_urlsafe(32))      # kept across re-installs
cfg.setdefault("join_token", secrets.token_urlsafe(24))
cfg.update(port=int(os.environ["GW_PORT"]), nodes_file=nodes_path)
json.dump(cfg, open(cfg_path, "w"), indent=1)
nodes = json.load(open(nodes_path)) if os.path.exists(nodes_path) else []
me = {"name": os.environ["N_NAME"], "url": os.environ["N_URL"], "key": os.environ["N_KEY"], "slots": 1,
      "board": os.environ["N_BOARD"], "mem_gb": int(os.environ["N_MEM"] or 0), "jetpack": os.environ["N_JP"],
      "version": os.environ["N_VER"], "joined": int(time.time())}
old = [n for n in nodes if n["name"] == me["name"]]
if old:
    me["joined"] = old[0].get("joined", me["joined"])
nodes = [me] + [n for n in nodes if n.get("name") and n["name"] != me["name"]]
json.dump(nodes, open(nodes_path, "w"), indent=1)
PY
  chown root:"$SVC_USER" "$ETC/gateway.json"; chmod 640 "$ETC/gateway.json"
  chown "$SVC_USER":"$SVC_USER" "$RUN_DIR/nodes.json"; chmod 600 "$RUN_DIR/nodes.json"
  cat > "/etc/systemd/system/$UNIT_GATEWAY" <<UNIT
[Unit]
Description=anyjetson-llm: farm gateway
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$RUN_DIR
ExecStart=/usr/bin/python3 $PREFIX/bin/gateway.py --config $ETC/gateway.json
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable "$UNIT_GATEWAY" >/dev/null 2>&1
  systemctl restart "$UNIT_GATEWAY"
  local _ ok=0
  for _ in $(seq 1 30); do
    if curl -sf --max-time 3 "http://127.0.0.1:$GW_PORT/health" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
  done
  (( ok )) || die "The gateway is not healthy. See: journalctl -u $UNIT_GATEWAY -n 40"
  say "gateway is up and sees this node's model server"
}

# A joining board asks the head which role suits it: a farm node that answers
# requests with its own model, or a pool worker that lends its memory to a
# bigger model on the head. The head answers with the role and one line of why.
choose_role() {
  [[ -n "$JOIN" && "$ROLE_SET" == 0 ]] || return 0
  in_test && return 0
  if [[ -n "$TS_AUTHKEY" ]]; then
    ROLE_WHY="it joins over Tailscale, and pooling needs a wired switch beside the head"; return 0
  fi
  detect_memory
  local head_host="${JOIN%%:*}" hp=8900 hip dev wired=false ans
  [[ "$JOIN" == *:* ]] && hp="${JOIN##*:}"
  hip="$(getent ahostsv4 "$head_host" 2>/dev/null | awk 'NR==1{print $1}' || true)"
  dev="$(ip -4 route get "${hip:-$head_host}" 2>/dev/null | sed -n 's/.* dev \([^ ]\+\).*/\1/p' | head -1 || true)"
  if [[ -n "$dev" && "$dev" != tailscale* && "$dev" != wl* && ! -d "/sys/class/net/$dev/wireless" ]]; then wired=true; fi
  ans="$(A_URL="http://${hip:-$head_host}:$hp/cluster/advise" A_TOKEN="$TOKEN" A_MEM="$MEM_GB" A_WIRED="$wired" python3 - 2>/dev/null <<'PY'
import json, os, urllib.request
req = urllib.request.Request(os.environ["A_URL"],
    data=json.dumps({"mem_gb": int(os.environ["A_MEM"] or 0), "wired": os.environ["A_WIRED"] == "true"}).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["A_TOKEN"]})
with urllib.request.urlopen(req, timeout=15) as r:
    d = json.load(r)
print("%s|%s" % (d["role"], d["reason"]))
PY
)" || ans=""
  case "${ans%%|*}" in
    pool-worker) ROLE="pool-worker"; ROLE_WHY="${ans#*|}" ;;
    farm) ROLE_WHY="${ans#*|}" ;;
    *) ROLE_WHY="the head did not answer the role question, so this board joins as an ordinary farm node" ;;
  esac
}

# Works out the head's address and which of this Jetson's addresses faces it.
resolve_head() {
  local head_host="${JOIN%%:*}"
  HEAD_PORT=8900
  [[ "$JOIN" == *:* ]] && HEAD_PORT="${JOIN##*:}"
  HEAD_IP="$(getent ahostsv4 "$head_host" 2>/dev/null | awk 'NR==1{print $1}' || true)"
  [[ -n "$HEAD_IP" ]] || die "Cannot resolve the head address '$head_host'."
  MY_IP="$(ip -4 route get "$HEAD_IP" 2>/dev/null | sed -n 's/.* src \([0-9.]\+\).*/\1/p' | head -1 || true)"
  [[ -n "$MY_IP" ]] || die "No route from this Jetson to the head at $HEAD_IP. Is Tailscale up on both?"
}

# For a node at another site: get onto the owner's Tailscale network first.
setup_tailscale() {
  [[ -n "$TS_AUTHKEY" ]] || return 0
  step "Connecting to Tailscale"
  if ! have tailscale; then
    say "installing Tailscale"
    curl -fsSL https://tailscale.com/install.sh | sh >/dev/null 2>&1 || die "Could not install Tailscale."
  fi
  tailscale up --authkey "$TS_AUTHKEY" --hostname "$(node_name)" >/dev/null \
    || die "Tailscale did not accept the key. It may be used up or expired; ask for a new one."
  TS_IP="$(tailscale ip -4 2>/dev/null | head -1 || true)"
  say "connected as $(node_name) (${TS_IP:-no address yet})"
}

# A node tells the head where it is. A farm node also hands over its API key, so
# the head can send it work. Meant for a private network (Tailscale or a LAN).
join_cluster() {
  step "Joining the farm at $JOIN"
  resolve_head
  local kind="llm" url="http://$MY_IP:$PORT" key=""
  if [[ "$ROLE" == "pool-worker" ]]; then
    kind="rpc"; url="rpc://$MY_IP:$RPC_PORT"
  else
    key="$(sed -n 's/^LLAMA_API_KEY=//p' "$ETC/llama-server.env" | head -1)"
  fi
  J_URL="http://$HEAD_IP:$HEAD_PORT/cluster/join" J_TOKEN="$TOKEN" N_NAME="$(node_name)" N_KIND="$kind" \
  N_URL="$url" N_KEY="$key" N_BOARD="$BOARD_MODEL" N_MEM="$MEM_GB" N_JP="$JETPACK" N_VER="$VERSION" python3 - <<'PY' \
    || die "Could not join the farm. Check the address, the token, and that the head can reach this Jetson."
import json, os, sys, urllib.error, urllib.request
body = {"name": os.environ["N_NAME"], "url": os.environ["N_URL"], "key": os.environ["N_KEY"], "slots": 1,
        "kind": os.environ["N_KIND"], "board": os.environ["N_BOARD"], "mem_gb": int(os.environ["N_MEM"] or 0),
        "jetpack": os.environ["N_JP"], "version": os.environ["N_VER"]}
req = urllib.request.Request(os.environ["J_URL"], data=json.dumps(body).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["J_TOKEN"]})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
except urllib.error.HTTPError as e:
    sys.exit("the head answered %d: %s" % (e.code, e.read().decode(errors="replace")[:200]))
except OSError as e:
    sys.exit("could not reach the head: %s" % e)
if not d.get("reachable"):
    sys.exit("joined as %s, but the head cannot reach %s. Check the network path from the head to this Jetson."
             % (d.get("name"), os.environ["N_URL"]))
print("joined as %s; the farm now has %d node(s)" % (d["name"], d["nodes"]))
PY
  printf 'CLUSTER_HEAD=%s:%s\n' "$HEAD_IP" "$HEAD_PORT" >> "$ETC/node.env"
}

# Pool worker: lends this board's GPU to a model that lives on the head.
# llama.cpp's RPC protocol has no authentication, so the worker listens only on
# the address that faces the head, never on every interface.
install_rpc_worker() {
  step "Starting the pool worker on $MY_IP:$RPC_PORT"
  ensure_user
  mkdir -p "$DATA_DIR/rpc-cache"; chown "$SVC_USER":"$SVC_USER" "$DATA_DIR/rpc-cache"
  local sm72=""
  [[ "$SOC" == "tegra194" ]] && sm72="Environment=GGML_CUDA_SM72_DENSE_ROWS=1"
  cat > "/etc/systemd/system/$UNIT_RPC" <<UNIT
[Unit]
Description=anyjetson-llm: pool worker (llama.cpp RPC)
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target
RequiresMountsFor=$DATA_DIR

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$RUN_DIR
Environment=LD_LIBRARY_PATH=$DATA_DIR/build/bin:$CUDA_DIR/lib64:/usr/lib/aarch64-linux-gnu/tegra:/usr/lib/aarch64-linux-gnu/nvidia
# Tensors the head sends are cached here, so a reload does not cross the network again.
Environment=LLAMA_CACHE=$DATA_DIR/rpc-cache
Environment=XDG_CACHE_HOME=$DATA_DIR/rpc-cache
# XavierNX-LLM patch switches. The graph cache limit must match the head's.
Environment=GGML_RPC_BATCH_REQUEST=1
Environment=GGML_RPC_GRAPH_CACHE_MAX=32
$sm72
ExecStart=$DATA_DIR/build/bin/ggml-rpc-server -H $MY_IP -p $RPC_PORT -c
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable "$UNIT_RPC" >/dev/null 2>&1
  systemctl restart "$UNIT_RPC"
  sleep 3
  systemctl is-active --quiet "$UNIT_RPC" || die "The pool worker did not start. See: journalctl -u $UNIT_RPC -n 40"
}

do_pool_worker() {
  need_root
  SKIP_MODEL=1
  detect_all
  report
  (( ${#BLOCKERS[@]} )) && die "This Jetson is not ready. See 'Cannot install yet' above."
  mkdir -p "$DATA_DIR/logs" "$PREFIX" "$ETC"
  set_power
  setup_tailscale
  install_packages
  locate_repo
  build_llama
  resolve_head
  install_rpc_worker
  cat > "$ETC/node.env" <<EOF
# Written by anyjetson-llm $VERSION on $(date -u +%Y-%m-%dT%H:%M:%SZ)
ANYJETSON_VERSION=$VERSION
ROLE=pool-worker
BOARD="$BOARD_MODEL"
SOC=$SOC
JETPACK=$JETPACK
MEM_GB=$MEM_GB
DATA_DIR=$DATA_DIR
RPC=$MY_IP:$RPC_PORT
MODEL_ID=none
EOF
  join_cluster
  step "Done"
  say "This board now lends its GPU to the head at $HEAD_IP. It holds no model of its own."
  say "On the head, start a pooled model with: sudo anyjetson pool up --model <name or /path.gguf>"
  say "Logs: journalctl -u $UNIT_RPC -f"
}

farm_summary() {
  local ip="$1" key
  key="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["cluster_key"])' "$ETC/gateway.json")"
  say
  say "Farm address:  http://$ip:$GW_PORT/v1   (OpenAI-compatible; use this one, not a node's)"
  say "Farm API key:  $key"
  say "Farm status:   sudo anyjetson status"
  say
  say "To add another Jetson of your own:      sudo anyjetson join-command"
  say "To invite someone else and their boards: sudo anyjetson invite THEIR-NAME"
  say "Who has given and used what:            sudo anyjetson credits"
}

# --role head --adopt-existing: this Jetson already serves a model and must not
# be rebuilt. Only the gateway is added; the existing server is left alone.
do_adopt_head() {
  need_root
  detect_board; detect_l4t; detect_memory; detect_network
  step "Adopting the model server at $ADOPT_URL as the farm's first node"
  [[ -r "$ADOPT_KEY_FILE" ]] || die "Cannot read $ADOPT_KEY_FILE."
  grep -q '^LLAMA_API_KEY=.' "$ADOPT_KEY_FILE" || die "$ADOPT_KEY_FILE has no LLAMA_API_KEY=... line."
  curl -sf --max-time 5 "$ADOPT_URL/health" >/dev/null 2>&1 || die "Nothing healthy answers at $ADOPT_URL/health."
  have git || die "git is needed to fetch the gateway. Install it and re-run."
  mkdir -p "$PREFIX" "$ETC"
  locate_repo
  install_gateway
  if [[ ! -f "$ETC/node.env" ]]; then
    printf '# Written by anyjetson-llm %s. This node was adopted: its model server is not managed here.\nANYJETSON_VERSION=%s\nADOPTED=1\nBOARD="%s"\nMODEL_ID=existing\nPORT=%s\n' \
      "$VERSION" "$VERSION" "$BOARD_MODEL" "${ADOPT_URL##*:}" > "$ETC/node.env"
  fi
  step "Done"
  farm_summary "${TS_IP:-${NET_IP:-<this-jetson>}}"
}

do_uninstall() {
  need_root
  step "Removing anyjetson-llm"
  local data=""
  [[ -r "$ETC/node.env" ]] && data="$(sed -n 's/^DATA_DIR=//p' "$ETC/node.env")"
  systemctl disable --now "$UNIT_POOL" "$UNIT_RPC" "$UNIT_GATEWAY" "$UNIT_GUARD" "$UNIT_SERVER" >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/$UNIT_POOL" "/etc/systemd/system/$UNIT_RPC"
  rm -f "/etc/systemd/system/$UNIT_GATEWAY" "/etc/systemd/system/$UNIT_GUARD" "/etc/systemd/system/$UNIT_SERVER"
  rm -f /usr/local/bin/anyjetson "$RUN_DIR/nodes.json"
  systemctl daemon-reload
  rm -rf "$PREFIX" "$ETC"
  if (( PURGE )) && [[ -n "$data" && "$(basename "$data")" == "anyjetson" ]]; then
    rm -rf "$data"; say "removed $data"
  elif [[ -n "$data" ]]; then
    say "kept the build and models in $data (use --uninstall --purge to delete them)"
  fi
  say "done"
}

# --build-only: compile llama.cpp (CUDA, RPC, the XavierNX-LLM patches) and stop.
# Starts nothing and stops nothing, so it is safe beside a server that is running.
do_build_only() {
  need_root
  SKIP_MODEL=1
  detect_all
  report
  (( ${#BLOCKERS[@]} )) && die "This Jetson is not ready for a build. See 'Cannot install yet' above."
  mkdir -p "$DATA_DIR/logs" "$PREFIX"
  install_packages
  locate_repo
  build_llama
  step "Done"
  say "Binaries: $DATA_DIR/build/bin (llama-server, ggml-rpc-server)"
  say "Nothing was started and no existing service was touched."
}

do_install() {
  need_root
  detect_all
  report
  (( ${#BLOCKERS[@]} )) && die "This Jetson is not ready for an install. See 'Cannot install yet' above."
  if (( ${#CONFLICTS[@]} )); then
    (( WIPE )) || die "This Jetson already runs a local model server. Re-run with --wipe to replace it, or leave it as it is."
    confirm_wipe
    do_wipe
  fi
  mkdir -p "$DATA_DIR/logs" "$PREFIX"
  set_power
  setup_tailscale
  install_packages
  locate_repo
  build_llama
  fetch_model
  write_config
  self_test
  if [[ "$ROLE" == "head" ]]; then install_gateway; fi
  if [[ -n "$JOIN" ]]; then join_cluster; fi
  step "Done"
  local ip; ip="${TS_IP:-${NET_IP:-<this-jetson>}}"
  say "Chat page:  http://$ip:$PORT   (it asks for the API key)"
  say "API:        http://$ip:$PORT/v1   (OpenAI-compatible)"
  say "API key:    sudo cat $ETC/llama-server.env"
  say "Logs:       journalctl -u $UNIT_SERVER -f"
  if [[ "$ROLE" == "head" ]]; then farm_summary "$ip"; fi
  if (( POWER_PENDING )); then say "Power mode: still $POWER_NOW. Run 'sudo nvpmodel -m $POWER_MAX_ID' and reboot for $POWER_MAX."; fi
}

main() {
  case "$MODE" in check|install) [[ -n "$ADOPT_URL" ]] || choose_role ;; esac
  case "$MODE" in
    check) detect_all; report ;;
    uninstall) do_uninstall ;;
    build) do_build_only ;;
    install)
      if [[ -n "$ADOPT_URL" ]]; then do_adopt_head
      elif [[ "$ROLE" == "pool-worker" ]]; then do_pool_worker
      else do_install; fi ;;
  esac
}

# Wrapped so a truncated download cannot run half a script.
[[ "${ANYJETSON_SOURCE_ONLY:-}" == "1" ]] || main
