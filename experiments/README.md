# Experiments

Every speed or quality claim in this repository points here. Each entry says
what was run, on what, and what came out. Numbers are **measured** unless an
entry says otherwise. An experiment that did not work stays in the log.

The habit is borrowed from
[quake3-model](https://github.com/bigattichouse/quake3-model), which numbers
every experiment and records the failures next to the wins.

**Reference node** for everything below: Jetson AGX Xavier 32 GB, JetPack 5
(L4T 35.6.4), CUDA 11.4, power mode MAXN. Build: llama.cpp `59b7165` with CUDA,
RPC and the three XavierNX-LLM patches, made by `install.sh --build-only`.

Decode speeds are tokens per second as reported by llama-server, temperature 0,
128 generated tokens, thinking off, after a warm-up request.

## E1. Does pooling work on this build, and what does a hop cost?

2026-12-30. Qwen2.5-Coder-7B Q4_K_M. The RPC worker and the server ran on the
same board and talked over loopback, with half the layers on each
(`--tensor-split 1,1`). Two runs per row.

| Setup | Decode |
| --- | --- |
| One board, no pooling | 15.4, 15.5 |
| Pooled, stock settings | 14.6, 14.8 |
| Pooled, XavierNX-LLM switches on | 16.5, 16.6 |

**Result:** pooling works. A hop over loopback costs about 5%. The patch
switches more than recover it on a Xavier GPU.

**Limits:** one board. Loopback has none of a real network's latency, and both
halves shared one GPU. This says the mechanism works, not how a pool of
separate boards performs.

## E2. Does the Xavier patch help a single board?

2026-12-30. Same binary, `GGML_CUDA_SM72_DENSE_ROWS` off and on, no pooling.
Three runs per row.

| Model | Off | On | Change |
| --- | --- | --- | --- |
| Qwen2.5-Coder-7B Q4_K_M | 15.68, 15.74, 15.71 | 17.54, 17.57, 17.51 | +12% |
| Qwen4-35B-A3B UD-Q3_K_XL | 16.45, 16.31, 16.37 | 16.52, 16.48, 16.52 | +1% |

**Result:** a clear gain on a dense model, none worth the name on a
mixture-of-experts model. That matches the patch's own description: it speeds
up large dense matrices and leaves the expert path alone. The installer turns
the switch on for Xavier boards.

**Limits:** output with the switch on was not compared token for token with
the switch off.

**Side finding:** loading Qwen4 by hand on this board fails with an NvMap
out-of-memory error unless the process is memory-capped and the page cache is
emptied while it loads. The installer's service units do both.

## E3. Does the job runner work with a real model?

2026-12-30. `anyjetson job edit` with Qwen2.5-Coder-7B. A toy repository of four
Python modules. Six tasks over five files, two of them claiming the same file,
a test command after every merge, and a changelog assembled from a fragment.
Two units at a time: the node's own server and a pooled copy of the same model.

| Measure | Value |
| --- | --- |
| Tasks merged on the first attempt | 6 of 6 |
| Rejected patches, test failures, reruns | 0, 0, 0 |
| Most tasks at once | 2 |
| Wall time | 30 s |

The resulting code ran correctly. `job map` over four short notes with a
combining step took 5 s.

**Limits:** both units shared the one board's GPU, so this exercises the
software, not cross-board speed (each unit ran at roughly half its usual rate).
The tasks were easy and the model got every one right, so the retry, rerun and
test-failure paths were not exercised by a real model. They are covered in
`tests/test_jobs.py` with a scripted stand-in.

## E4. Draft and verify on Qwen4 (multi-token prediction)

2026-12-30. Qwen4-35B-A3B UD-Q3_K_XL, context 16384, with the Xavier switch
on. Qwen4's GGUF carries its own draft head, so this needs no second model:
`--spec-type draft-mtp --spec-draft-n-max N`. One run per cell, three kinds of
prompt.

| Draft length | Prose | Code | List | Draft tokens accepted |
| --- | --- | --- | --- | --- |
| 0 (off) | 16.27 | 16.51 | 16.28 | |
| 1 | 19.39 | 23.35 | 22.26 | 83% |
| 2 | 18.48 | 25.11 | 24.01 | 75% |
| 3 | 18.06 | 28.60 | 21.12 | 56% |

(The acceptance figure is the server's, for the last prompt of each run.)

**Result:** faster at every draft length, by 11% to 19% on prose and 41% to 73%
on code. Longer drafts help predictable text (code) and hurt less predictable
text (prose). Draft length 1 or 2 is the sensible range on this board.

**The catch: the text changes.** With drafting on, the answer to the same
prompt at temperature 0 is not the same text as with drafting off. On the prose
prompt the two agreed for the first 47 characters and then used different
wording; on the code prompt, for the first 323. Each mode is repeatable: the
same prompt twice gives the same text. Both versions read as equally good, but
that is an impression from two prompts, not a measurement.

**Limits:** one run per cell, three prompts, one board. Answer quality with
drafting on has not been measured. Drafting holds about 2 GB more memory
according to the model's publisher; that was not measured here.

**Not done:** the installer does not turn this on. It should be a per-model
setting once quality has been checked on more prompts. See the
[roadmap](../docs/roadmap.md).

## E5. First `anyjetson bench` run

2026-12-30. The standard test (three prompts, 128 tokens each, temperature 0,
one warm-up) through the farm gateway, pinned to the node. This measures the
reference node's own production server, which is a different llama.cpp build
(`0f8f3d7`, no XavierNX-LLM patches) from the one used in E1 to E4.

| Node | Model | Decode (median) | Low | High | Prompt |
| --- | --- | --- | --- | --- | --- |
| nvidia-desktop | Qwen2.5-Coder-7B Q4_K_M | 15.37 | 15.25 | 15.38 | 108.3 |
| nvidia-desktop | Qwen4-35B-A3B UD-Q3_K_XL | 16.62 | 16.51 | 16.70 | 58.2 |

**Result:** the baseline every later node and setting should be compared with.
The two builds agree closely with the switch off (15.4 here, 15.7 in E2 for the
coder model; 16.6 here, 16.4 in E2 for Qwen4).

## E6. A shared farm on one board

2026-12-30. Gateway 0.6.0 on the reference node, in front of its production
server. A contributor `testfriend` was invited and given no board, so the
"friend" is a second API key on the same Jetson. Model: Qwen2.5-Coder-7B,
40 tokens at most per request.

| Step | Result |
| --- | --- |
| Friend's key, one request | 200, served by `nvidia-desktop` (owner `owner`); 33 tokens read, 19 written |
| Owner's key, one request | 200; 7 new tokens read (26 cached), 15 written |
| Credit table | owner gave 25.6, own use 16.4; friend used 25.6, balance -25.6 |
| Friend's key with `X-Anyjetson-Trust: own` | 503 `no_own_node`, in 3 ms, nothing sent to the board |
| Real installer, `--check --invite CODE` | "farm node: it reaches the head over Tailscale" |
| Revoke, then the friend's key | 401 |

**Result:** the arithmetic matches the rule (19 + 33 x 0.2 = 25.6;
15 + 7 x 0.2 = 16.4). The gateway's own test suite passed on the board's
Python 3.8.10 (26 tests).

**Limits:** one board and one model. No second person, no second board, no
contention, so the priority order was only exercised by the stand-in tests.
The role question was asked from the head itself, so only the Tailscale answer
was seen on hardware. The test entries were removed from the credit log
afterwards.

## E7. Does Mesh LLM run on a JetPack 5 board?

2026-12-30. [Mesh LLM](https://github.com/Mesh-LLM/mesh-llm) v0.81.0,
`mesh-llm-aarch64-unknown-linux-gnu.tar.gz` from its GitHub release, unpacked
into a trial folder on the reference node. Only `mesh-llm --version` was run:
no setup, no service, no mesh joined.

**Result: it does not start.** The program needs glibc 2.39 and its bundled
engine library needs 2.38; JetPack 5 (Ubuntu 20.04) has 2.31. Its Linux
aarch64 GPU builds are for CUDA 12 and 13; JetPack 5 has CUDA 11.4. The plain
aarch64 archive carries a CPU-only engine.

**Read across, not tested:** JetPack 6 is Ubuntu 22.04 with glibc 2.35, which
is also below the requirement.

**Not tried:** building it from source on the board, running it in a
container, or putting a Mesh LLM node on another machine in front of a farm.
The trial folder was removed afterwards.
