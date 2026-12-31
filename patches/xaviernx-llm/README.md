# Patches from XavierNX-LLM

These three llama.cpp patches are by **Ar-Ray-code** and come, unmodified, from
[Ar-Ray-code/XavierNX-LLM](https://github.com/Ar-Ray-code/XavierNX-LLM)
(`llm_bench/qwen-nx/common/patches/`, commit `59ab491ea77c406a2c97eaae78033da25271b48a`),
licensed under the Apache License 2.0.

They apply to llama.cpp `59b716523f1ba73be12a9f0f51eb4c072b7fa523`, which is why
`install.sh` pins that commit.

| patch | what it does | switch (off unless set) |
| --- | --- | --- |
| `0001-rpc-batch-request-graph-cache` | RPC: sends each small request in one write; makes the graph cache limit configurable, since the default exhausts memory on 8 GB boards | `GGML_RPC_BATCH_REQUEST=1`, `GGML_RPC_GRAPH_CACHE_MAX=32` |
| `0002-sched-early-inputs` | Scheduler: uploads inputs of single-split backends at graph start so they overlap earlier splits | `GGML_SCHED_EARLY_INPUTS=1` |
| `0003-cuda-sm72-dense-rows` | CUDA on Xavier (SM72): a faster path for large dense Q4_K/Q6_K matrix-vector products | `GGML_CUDA_SM72_DENSE_ROWS=1` |

All three are gated by environment variables, so a build with them behaves like
stock llama.cpp until a switch is set.

- Pool workers and the pooled model on the head run with all of them on.
- A single node on a Xavier (SM72) runs with `GGML_CUDA_SM72_DENSE_ROWS=1`.
  Measured on an AGX Xavier 32 GB with the same binary, switch off and on:
  Qwen2.5-Coder-7B Q4_K_M 15.7 to 17.5 tokens/second; Qwen4-35B-A3B UD-Q3_K_XL
  16.4 to 16.5 (within noise, as the patch leaves the expert path alone).

Not included here: XavierNX-LLM's MTP draft-vocabulary patches and its per-model
patches. See that repository for them and for its benchmark and validation suite.

sha256 of the files as copied:

```
24c65e269f2edccb05ddfbf5448b33072d4db4c41eaf100d77d5b42446a16b0f  0001-rpc-batch-request-graph-cache.patch
c0794a85da9a357f0dad08e978edfd5745311864f875a198a8f266a71bcf1001  0002-sched-early-inputs.patch
cb8e196fc5599c1cca36b4f3f1916a85f9402fa3c15eb4308f2105f75afd6615  0003-cuda-sm72-dense-rows.patch
```
