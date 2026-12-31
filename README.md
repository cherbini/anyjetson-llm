# anyjetson-llm

One command that turns an NVIDIA Jetson into a local LLM server, and a second
that joins Jetsons into a farm behind one address. Native llama.cpp, open
weights, your own hardware.

It reads the board, JetPack, memory and disks, picks the build flags, and
installs the largest Qwen that fits, or any GGUF model you point it at.

**Status: 0.6.** Single node, farm mode, pool mode for small boards, a job
runner that puts the whole farm on one project, and shared farms where each
person's boards earn them credit. What has and has not been run on real
hardware is listed under [Tested](#tested).

| You have | Use | Guide |
| --- | --- | --- |
| One Jetson | the plain install | this page |
| Several Jetsons that each hold the model | farm mode | this page |
| Jetsons at different sites | farm mode over Tailscale | [docs/remote-nodes.md](docs/remote-nodes.md) |
| Small boards that cannot hold the model | pool mode | [docs/pool-mode.md](docs/pool-mode.md) |
| One project for the whole farm | `anyjetson job` | [docs/jobs.md](docs/jobs.md) |
| Friends who want to add their boards | `anyjetson invite` | [docs/swarm.md](docs/swarm.md) |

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

It prints the farm address and the farm API key. To add another Jetson of your
own, ask the head for the line to run on it:

```bash
sudo anyjetson join-command
# prints: curl -fsSL .../install.sh | sudo bash -s -- --invite aj1.XXXX
```

The invite code carries the head's address and a join token. The board asks
the head which role suits it, a farm node or a pool worker, and `--check`
shows the answer and the reason before anything is installed.

Then, on the head:

```bash
sudo anyjetson status         # nodes, their owners, models, load, tokens per second
```

### Sharing a farm

```bash
sudo anyjetson invite kevin   # his own join line and his own API key
sudo anyjetson credits        # who has given and used how much
sudo anyjetson revoke kevin   # withdraw both
```

Each person's boards are credited to them. Work a board does for someone else
earns its owner credit, and credit decides who goes first when boards are
busy: the owner of a board on that board, then the higher balance. Nobody is
refused for a low balance. A request sent with `X-Anyjetson-Trust: own` stays
on the caller's own boards or fails. The whole design, and what it does not
protect against, is in [docs/swarm.md](docs/swarm.md).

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

## Pool mode

For boards too small to hold the model you want. They lend their GPU memory to
one model on the head, which then appears at the farm address like any other.

```bash
# on each small board
... | sudo bash -s -- --role pool-worker --invite aj1.XXXX
# on the head
sudo anyjetson pool up --model /path/to/model.gguf
```

It buys a bigger model, never a faster answer, and it only works on one wired
switch. Read [docs/pool-mode.md](docs/pool-mode.md) before relying on it.

## Jobs

`anyjetson job` splits one project across the farm.

```bash
sudo anyjetson job map  --prompt-file p.txt --inputs ./docs --out ./out   # one prompt, many inputs
sudo anyjetson job edit --repo ./project --tasks job.json                # many boards, one repository
```

`job edit` is built so boards do not collide: each task claims its files, boards
return patches and only the coordinator writes, stale work is redone, shared
files are assembled from fragments, and a test command can gate every merge.
See [docs/jobs.md](docs/jobs.md).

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

## Tested

Run on the reference node (AGX Xavier 32 GB, JetPack 5):

- `--check`, `--build-only` (a full llama.cpp build with CUDA, RPC and the
  patches), and adopting it as a farm head.
- Farm requests through the gateway: plain, streamed, queued, wrong key.
- `anyjetson pool up` and `pool down`, with the pool worker started by hand on
  the same board over loopback. The numbers are in
  [docs/pool-mode.md](docs/pool-mode.md).
- `anyjetson job edit` against a real model (Qwen2.5-Coder-7B): six tasks over
  five files, two at a time, two of them claiming the same file. All six merged
  on the first attempt with a test gate, and the result ran correctly.
- `anyjetson job map` with a combining step.
- `anyjetson bench`, and draft-and-verify on Qwen4 from the command line
  ([experiments](experiments/README.md), E4 and E5).
- Sharing: an invite, a request with the invited key, the credit table, a
  request held to the caller's own boards, the role question through the real
  installer, and a revoke ([experiments](experiments/README.md), E6). The
  "friend" was a second key on the same board.

One caveat on those last three: the "two units" were the node's own server and
the pooled model, both on the one board's GPU. That exercises the software end
to end. It says nothing about speed across separate boards.

Run against stand-ins only (`tests/`):

- The install decisions for every JetPack generation and board size.
- Gateway routing, failover and joining with several nodes.
- Who goes first when boards are busy, one member trying to replace another's
  board, the credit log after a crash, and the too-fast flag.
- The job runner's reruns on stale reads, rejected patches and failing tests.

Not yet run anywhere:

- A full install through the installer on a blank board.
- The `--role pool-worker` install.
- Any Orin or Thor, and JetPack 6 or 7.
- Two or more separate boards in a farm or a pool, and a join over Tailscale.
- A second person's real board in a shared farm, and the head choosing
  pool worker for a real small board.

If you run one of these, please open an issue with the `--check` output and
what happened.

## Roadmap and experiments

- [docs/roadmap.md](docs/roadmap.md): what is planned and where each idea came
  from.
- [experiments/](experiments/README.md): every measured number behind a claim
  on this page, with its method and its limits.

## Credit

**The Beowulf Project.** The idea this project borrows, many ordinary machines
on an ordinary network acting as one strong one, comes from the
[Beowulf Project](https://www.beowulf.org/overview/history.html). Thomas
Sterling and Donald Becker started it in 1994 at CESDIS, at NASA's Goddard
Space Flight Center, with sixteen 486-class processors on channel-bonded
Ethernet, and named it after the hero with the strength of thirty men in his
grip. Clusters built that way have been called Beowulf clusters ever since.
anyjetson-llm is that pattern with Jetsons for nodes and a language model for
the workload.

<p align="center">
  <img src="docs/banner.jpg" alt="Grendel's mother, dagger raised, over the fallen Beowulf" width="340"><br>
  <sub>Beowulf and Grendel's mother. J. R. Skelton, from <i>Stories of Beowulf</i> (1908). Public domain.</sub>
</p>

The picture is the fight that fits pool mode: the borrowed sword has failed,
and what wins is a blade no single man could lift.


Pool mode is built on [XavierNX-LLM](https://github.com/Ar-Ray-code/XavierNX-LLM)
by Ar-Ray-code, which runs Qwen4-35B-A3B across five Xavier NX boards. Its
llama.cpp patches are included unmodified in
[`patches/xaviernx-llm/`](patches/xaviernx-llm/), and this installer pins the
llama.cpp commit they apply to. See [NOTICE](NOTICE).

The single-node recipe (build flags, router presets, the cache guard) comes
from a working AGX Xavier 32 GB that serves Qwen4-35B-A3B day to day.

The experiment log, and several roadmap ideas, follow the example of
[quake3-model](https://github.com/bigattichouse/quake3-model) by bigattichouse.
No code from it is used here.

Shared farms borrow ideas, and no code, from three projects that got there
first: [Mesh LLM](https://github.com/Mesh-LLM/mesh-llm) (requests that state
how far they may travel, owner-first hardware),
[AI Horde](https://github.com/Haidra-Org/AI-Horde) (contribution that buys
priority, credit as an append-only log) and
[Petals](https://github.com/bigscience-workshop/petals) (the BitTorrent
framing). [docs/swarm.md](docs/swarm.md) says which idea came from where.

## Tests

```bash
tests/run.sh             # install decisions on synthetic Jetsons
tests/test_gateway.py    # farm gateway against stand-in model servers
tests/test_jobs.py       # job runner against a scripted farm
```

These test the logic, not the hardware.

## License

Apache License 2.0. See [LICENSE](LICENSE).
