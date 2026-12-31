# anyjetson-llm

One command that turns an NVIDIA Jetson into a local Qwen server, on native
llama.cpp. It reads the board, JetPack, memory and disks, then picks the build
flags and the largest Qwen that fits.

**Status: 0.1, single node.** Farm mode (many Jetsons behind one address) and
pool mode (one model split across Jetsons) are next. See [Roadmap](#roadmap).

## Install

Look first, change nothing:

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | bash -s -- --check
```

Install:

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash
```

The install compiles llama.cpp on the Jetson (about an hour on a Xavier) and
downloads the model (up to 37 GB). When it finishes it runs a text prompt and,
for vision models, an image prompt, then prints the address and where the API
key is.

## What it supports

| JetPack | Boards | Status |
| --- | --- | --- |
| 5 (L4T 35, CUDA 11.4) | AGX Xavier, Xavier NX | The reference node's recipe. The installer itself has not yet done a full run on a blank board. |
| 5 | Orin | Same recipe, not yet run |
| 6 (L4T 36, CUDA 12) | Orin | Same recipe, not yet run |
| 7 (L4T 38/39, CUDA 13) | Orin, Thor | Same recipe, not yet run |
| 4 (L4T 32, CUDA 10.2) | Nano, TX1, TX2 | Refused: its compiler cannot build the pinned llama.cpp |

"Not yet run" means exactly that. If you try one, please open an issue with the
`--check` output and the result.

## Which model you get

Chosen from the memory the board reports:

| Memory | Model | Download |
| --- | --- | --- |
| 56 GB and up | Qwen4-35B-A3B, UD-Q4_K_XL, with vision | 37.5 GB |
| 28 GB and up | Qwen4-35B-A3B, UD-Q3_K_XL, with vision | 31.8 GB |
| 12 GB and up | Qwen2.5-Coder-7B-Instruct, Q4_K_M | 4.7 GB |
| 6 GB and up | Qwen3-4B, Q4_K_M | 2.5 GB |
| under 6 GB | Qwen3-1.7B, Q8_0 | 1.8 GB |

Every file is checked against a pinned sha256. Force a tier with
`--model xl|large|medium|small|tiny`.

## Fresh or used

A freshly flashed Jetson just installs. A Jetson that already runs a local
model server (another llama.cpp service, Ollama, or anything on the chosen
port) is refused unless you pass `--wipe`. That lists what it will stop or
remove and asks you to type the hostname. It never touches the operating
system, user accounts or home folders, and it does not format drives.

The installer keeps to its own footprint: a build-and-models folder on the
roomiest disk, `/etc/anyjetson`, a service user `anyjetson`, and two systemd
units. `--uninstall` removes them; add `--purge` to delete the models too.

## Power mode

The install switches the board to its highest power mode: `MAXN_SUPER` where it
exists, then `MAXN`, otherwise the mode with the most watts and cores. Pass
`--power keep` to leave it alone. Some boards need a reboot for the change; the
installer says so instead of rebooting.

## What is on the Jetson afterwards

- `anyjetson-llama.service`: `llama-server` in router mode, OpenAI-compatible,
  on port 8090, with a generated API key in `/etc/anyjetson/llama-server.env`.
- `anyjetson-cache-guard.service` (JetPack 5 only): empties the page cache as a
  model starts loading. On these boards the GPU allocator fails instead of
  reclaiming cache, so a big model otherwise fails to load on a busy system.
- A build with CUDA, RPC and `GGML_CUDA_NO_VMM`, the last of which stops image
  prompts crashing on Tegra.

## Roadmap

1. **Single node** (this version).
2. **Farm mode**: `--role head` and `--join`. Every node runs its own Qwen; the
   head sends each request to the least busy node. Works across sites over
   Tailscale.
3. **Pool mode**: one model split across nodes on the same wired network using
   llama.cpp RPC, for boards too small to hold the model alone.
4. **Prebuilt binaries** per JetPack, to skip the compile.

## Credit

Pool mode builds on [XavierNX-LLM](https://github.com/Ar-Ray-code/XavierNX-LLM)
by Ar-Ray-code, which runs Qwen4-35B-A3B across five Xavier NX boards. Its
llama.cpp patches are included unmodified in
[`patches/xaviernx-llm/`](patches/xaviernx-llm/), and this installer pins the
llama.cpp commit they apply to. See [NOTICE](NOTICE).

The single-node recipe (build flags, router presets, the cache guard) comes
from a working AGX Xavier 32 GB that serves Qwen4-35B-A3B day to day.

## Tests

```bash
tests/run.sh
```

Runs `--check` against synthetic Jetsons of each generation and checks the
decisions. It tests the logic, not the hardware.

## License

Apache License 2.0. See [LICENSE](LICENSE).
