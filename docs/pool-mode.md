# Pool mode: small boards, one bigger model

A farm gives every board its own model. That is the right shape when each board
can hold the model you want. An 8 GB Jetson cannot hold Qwen4-35B, and a farm of
8 GB boards is a farm of small models.

Pool mode is for that case. Several boards lend their GPU memory to **one**
model that lives on the head. The model's layers are spread across the boards
with llama.cpp's RPC backend. The pooled model then shows up at the farm
address like any other, so clients do not need to know it is pooled.

## What it does and does not buy

| | Farm | Pool |
| --- | --- | --- |
| What grows as you add boards | jobs at once | size of model you can load |
| Speed of one answer | one board's speed | slower than one board that could hold it |
| Works across sites | yes, over Tailscale | no, same wired switch only |
| Maturity | plain HTTP between servers | llama.cpp calls its RPC "proof of concept" |

Pool mode never makes an answer faster. Layers run one board after another, so
the time per token is the sum over the boards plus a network hop for each.

Use it when the boards are too small for the model. Do not use it on boards
that can hold the model alone: run those as a farm.

## Set it up

You need a head (`--role head`, or an adopted one) and one or more small boards
on the same switch.

**On each small board:**

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash -s -- \
  --role pool-worker --invite aj1.XXXX
```

This builds llama.cpp and starts only its RPC worker
(`anyjetson-rpc.service`, port 50052). It downloads no model. `sudo anyjetson
join-command` on the head prints the invite code. Leave `--role` out and the
head picks the role itself: a wired board under 6 GB beside the head becomes a
pool worker ([swarm.md](swarm.md)).

**On the head:**

```bash
sudo anyjetson pool status                       # the workers that have joined
sudo anyjetson pool up --model /path/to/model.gguf --ctx 16384
sudo anyjetson pool down                         # stop it and free the memory
```

`--model` is a model name from `anyjetson model list` or a path to a GGUF on
the head. The model file only has to exist on the head; the workers receive
their share over the network on first load and cache it on their own disk.

The pooled model is served as `pool-<file name>` (or `--name`). Ask the farm
address for that model name.

Options for `pool up`:

- `--ctx N`: context size. Smaller contexts leave more memory for layers.
- `--mmproj /path`: vision projector, if the model has one.
- `--lazy-load`: for Qwen4-style files whose large lookup table must stay on
  disk. Without it that table is sent to a GPU and the load runs out of memory.
- `--tensor-split 3,3,2`: share of the model per device, workers first, head
  last. By default llama.cpp splits by free memory.

If the head has no anyjetson-llm build (an adopted head, for example), run the
installer once with `--build-only`. It compiles and starts nothing.

## What is measured, and what is not

**Measured** on the reference node, an AGX Xavier 32 GB on JetPack 5, with the
worker and the head on the same board talking over loopback
(Qwen2.5-Coder-7B Q4_K_M, half the layers on the worker):

| Setup | Decode speed |
| --- | --- |
| One board, no pooling | 15.4 tokens/second |
| Pooled, stock llama.cpp settings | 14.7 tokens/second |
| Pooled, XavierNX-LLM patch switches on | 16.5 tokens/second |

So the mechanism works on this build, the cost of a hop over loopback is about
5%, and the XavierNX-LLM patches more than pay for it on a Xavier GPU.

`anyjetson pool up` was then run the same way (worker on the same board): the
pooled model loaded in 25 seconds, registered with the farm, and answered at
15.1 tokens/second through the farm address.

**Not measured by this project:** two or more separate boards over a real
switch. For that, see
[XavierNX-LLM](https://github.com/Ar-Ray-code/XavierNX-LLM), which this mode
builds on: Qwen4-35B-A3B across five Xavier NX 8 GB boards at 13.3
tokens/second, with full method and raw results.

## Rules that are easy to break

- **Same llama.cpp commit on every board.** The RPC protocol is not stable
  between versions. The installer pins one commit for exactly this reason; do
  not mix anyjetson-llm versions in one pool.
- **Wired Ethernet.** Every token crosses the network once per board. Wi-Fi and
  internet links make it unusable.
- **Private network only.** llama.cpp's RPC has no authentication and no
  encryption. The worker listens only on the address that faces the head, but
  anyone on that network segment can reach it. Do not put pool workers on a
  network you do not control.
- **One pooled model at a time.** `pool up` replaces the one that was running.
  A worker serves a single connection, so it can belong to one pooled model and
  one head. While that model is up, `anyjetson status` shows the worker as
  "in use" and the gateway does not probe it.
- **The head lends memory too.** While a pooled model is up it holds GPU memory
  on the head, alongside whatever the head's own server has loaded.
  `pool down` gives it back.

## Tuning notes from XavierNX-LLM

These come from that project's measurements on Xavier NX boards and are worth
trying before anything else:

- On Xavier NX, the 20 W 2-core power mode was faster for pooled decoding than
  the 6-core mode, because the head's per-token work is serial. This installer
  defaults to the highest power mode; try `nvpmodel` mode `MODE_20W_2CORE` on NX
  pool boards and compare.
- Lowering Ethernet interrupt coalescing on each board cut round-trip time from
  0.62 ms to 0.13 ms. See `host/systemd/eth-lowlatency.service` in that repo.
- Build with at most 2 compile jobs on an 8 GB board. The installer does this
  for you.

## Credit

The three llama.cpp patches that make this practical, the environment switches
the worker and head run with, and the tuning notes above are from XavierNX-LLM
by Ar-Ray-code (Apache-2.0). See [`patches/xaviernx-llm/`](../patches/xaviernx-llm/)
and [NOTICE](../NOTICE).
