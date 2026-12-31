# anyjetson-llm

One command that turns an NVIDIA Jetson into a local LLM server, and a second
that joins Jetsons into a farm behind one address. Native llama.cpp, open
weights, your own hardware.

It reads the board, JetPack, memory and disks, picks the build flags, and
installs the largest Qwen that fits, or any GGUF model you point it at.

**Status: 0.3.** Single node and farm mode work. Pool mode (one model split
across Jetsons) is next. See [Roadmap](#roadmap).

## Local by design

- **Open weights only.** Models are GGUF files that run on the node's own GPU.
- **No cloud fallback.** Nothing here calls a hosted model, and there is no
  setting that makes it.
- **The farm is closed.** The gateway only accepts nodes on a private network
  (LAN or Tailscale) that hold your join token. It refuses to register a public
  address, so a hosted API cannot be slipped in as a "node".
- **Pooling, not renting.** More capacity comes from adding boards, yours or a
  friend's.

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

## Any GGUF model

Qwen is the default, not a requirement. Point the installer at any GGUF:

```bash
# a Hugging Face path: owner/repo/file.gguf
... | sudo bash -s -- --gguf owner/repo/Some-Model-Q4_K_M.gguf

# a direct link, a vision projector, a name and a context size
... | sudo bash -s -- --gguf https://example.com/model.gguf --mmproj https://example.com/mmproj.gguf \
      --model-name mymodel --ctx 16384

# a file already on the Jetson
... | sudo bash -s -- --gguf /data/models/model.gguf
```

Multi-part files (`-00001-of-0000N.gguf`) are fetched whole. Pass `--sha256`
to pin the checksum; without it the installer prints the checksum it got. A
download that is not a GGUF file is rejected.

Models add up. On an installed node:

```bash
sudo anyjetson model add owner/repo/Another-Model-Q4_K_M.gguf
sudo anyjetson model list
sudo anyjetson model remove another-model-q4_k_m --delete-files
```

One model is loaded at a time; asking for another swaps it in. In a farm, a
node's new model shows up at the farm address within seconds.

A custom model is not checked against the board's memory. If it does not fit,
the self-test fails and says so.

## Farm mode

A farm is several Jetsons that each run their own Qwen, behind one
OpenAI-compatible address. The head sends each request to the least busy node
that has the requested model, and queues requests when every node is busy.
Ten nodes do ten jobs at once. A single answer is no faster than on one node.

On the first Jetson:

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash -s -- --role head
```

It prints the farm address, the farm API key and a ready-made join command.
On every other Jetson, run that join command:

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash -s -- --join HEAD:8900 --token TOKEN
```

Then, on the head:

```bash
sudo anyjetson status         # nodes, models, load, tokens per second
sudo anyjetson join-command   # print the join command again
```

How it behaves:

- Ask for a model by name and the request goes to a node that has it. Ask for
  `auto`, or leave the model out, and any free node answers with its own model.
- Each node takes one request at a time; the rest wait in line (15 minutes by
  default) instead of piling onto a busy board.
- If a node stops answering, its requests go to another node and it is marked
  down until it comes back.
- Streaming replies pass straight through.

**Network.** Joining sends the node's API key to the head over plain HTTP, and
the head talks to nodes the same way. Run a farm over Tailscale or another
private network, not across the open internet. Nodes at other sites work fine
over Tailscale.

**A Jetson that already serves a model** can become the head without being
rebuilt: `--role head --adopt-existing http://127.0.0.1:8090 --adopt-key-file
/etc/llama-server.env` adds only the gateway in front of the server that is
already there.

The gateway is one Python file with no dependencies
([`cluster/gateway.py`](cluster/gateway.py)).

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

1. **Single node** (done).
2. **Farm mode** (this version).
3. **Pool mode**: one model split across nodes on the same wired network using
   llama.cpp RPC, for boards too small to hold the model alone.
4. **Prebuilt binaries** per JetPack, to skip the compile. `--build-only`
   already produces them on a board without starting anything.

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
tests/test_gateway.py
```

The first runs `--check` against synthetic Jetsons of each generation and
checks the decisions. The second runs the farm gateway against stand-in model
servers: routing, queueing, failover, streaming, joining. Both test the logic,
not the hardware.

## License

Apache License 2.0. See [LICENSE](LICENSE).
