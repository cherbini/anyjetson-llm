# Roadmap

What is planned, roughly in order of value, with where each idea came from.
Nothing here is built unless it says so. Measured results live in
[experiments/](../experiments/README.md).

## Next: get real boards on it

These are not features. They are the runs that turn "should work" into "works".

- **A full install on a blank Jetson.** The build step has run on real hardware;
  the whole installer, end to end, has not.
- **An Orin on JetPack 6 and one on JetPack 7.** Same recipe, never run.
- **Two separate boards in a farm.** Everything multi-node has been tested with
  stand-ins or with two servers sharing one GPU.
- **A remote node over Tailscale**, using `--tailscale-authkey` and the access
  rules in [remote-nodes.md](remote-nodes.md).
- **A small board as a pool worker** over a real switch.

## Speed

- **Draft and verify as a default.** Qwen4's GGUF carries its own draft head.
  The test and its result are in experiments (E4). If it holds up across more
  prompts, the installer should turn it on per model and per board.
- **Prebuilt binaries per JetPack.** `--build-only` already produces them. Publish
  them as release files so an install skips the hour of compiling. Needs one
  build per JetPack generation, on real hardware.
- **Models from the head over the LAN.** A new node on the same network should
  copy the model from the head instead of downloading 30 GB again.
- **Pool mode power and network tuning**, from XavierNX-LLM's notes: the 2-core
  power mode on Xavier NX and lower Ethernet interrupt coalescing. Measure both
  on a real pool before making either a default.

## Smarter routing

From game engines, by way of
[quake3-model](https://github.com/bigattichouse/quake3-model): spend effort
where it shows.

- **Level of detail for requests.** Let a request say how hard it is, or let the
  gateway guess from its size, and send easy work to small boards and hard work
  to big ones. Today a request names a model or takes any free node.
- **Small first, big if unsure.** A small model answers; if its confidence is
  low the request is passed to a larger one. This would make small boards useful
  in a farm without pooling them.
- **Node-aware queueing.** The gateway already records each node's measured
  tokens per second. Use it: when two nodes are free, prefer the faster one.

## Resilience

- **A standby head ("Wiglaf").** The farm survives losing any worker, but every
  request goes through one head. If the head goes down the whole farm is
  unreachable, though every other board is fine. A second node should hold a
  copy of the head's state (the node list, the farm key and the join token) and
  take over the farm address when the head stops answering. Named for the one
  companion who stood by Beowulf against the dragon when the rest ran: the poem
  ends by warning what happens to a people who relied on a single hero.
  Open questions: how clients find the standby (a shared address, or a list of
  two), and how the two heads avoid both believing they are in charge.
- **Head state backup.** Short of a standby: a command that saves and restores
  the head's state, so a replacement head can be brought up by hand.

## A Jetson swarm

Shared farms are built: contributor IDs, invites, a credit log, owner-first
priority and requests that stay on your own boards
([swarm.md](swarm.md)). That is enough for people who know each other. These
are the steps from there towards boards that belong to people who do not, in
the order they would be needed. Most of the lessons come from
[Mesh LLM](https://github.com/Mesh-LLM/mesh-llm),
[AI Horde](https://github.com/Haidra-Org/AI-Horde) and
[Petals](https://github.com/bigscience-workshop/petals).

- **Models passed board to board.** A new board downloads up to 31 GB from
  Hugging Face. Any board in the farm that already has the file could serve it
  instead, checked against the pinned checksum. This needs no trust at all and
  is the one thing BitTorrent does that carries over unchanged.
- **Name a model by its bytes.** A node reports the SHA-256 of the GGUF it
  serves, and the farm treats two nodes as having the same model only when the
  hashes match. Today a model is whatever a node says its name is. From Mesh
  LLM.
- **Credit for pool workers.** A pool worker lends memory and earns nothing
  yet. Share a pooled model's credit among the boards that hold it, by the
  memory each lends.
- **Spot checks.** Rerun a sample of each outside node's answers on another
  board and compare. Mesh LLM signs a receipt for every turn and has peers
  audit them; that is the design to study. Token counts used for credit would
  be checked the same way.
- **Escrow for newcomers.** Hold a new contributor's earned credit until they
  have done a set amount of checked work over a set number of days. From AI
  Horde, which needed it.
- **A front-door filter and a house policy.** Whoever serves strangers is
  generating whatever arrives. AI Horde filters prompts on the server; a public
  farm would need the same, and node owners would need a say in what their
  board will serve.
- **Boards that dial out.** A stranger cannot be put on a private Tailscale
  network. Nodes would hold an outbound connection to a meeting point instead.
  Mesh LLM does this with iroh.
- **A head that only introduces.** Today every request passes through the
  head, so its owner can read all of them and the farm stops when it does. The
  head should match a caller to a board and step aside.
- **A wider trust level.** `X-Anyjetson-Trust` knows `own` and `known`. A third
  level, for boards nobody vouches for, comes only after the items above.
- **A bridge to Mesh LLM.** Mesh LLM is a larger system of the same kind, and
  its release does not start on JetPack 5 (experiment E7). A farm speaks the
  same OpenAI-style API, so a Mesh LLM node on a newer machine could offer a
  Jetson farm's models to a mesh. Not yet checked that Mesh LLM can front an
  outside server.

What stays out of reach whatever is built: a prompt sent to someone else's
board can be read by that board's owner. Only hardware enclaves change that,
and Jetsons do not have them.

## Trust

- **Spot-check outside nodes.** For a job that runs partly on someone else's
  board, rerun a sample of its work on one of your own and compare. The gateway
  can already pin a request to a node (`X-Anyjetson-Node`), which is the piece
  this needs. Outputs from different GPU generations will not always match token
  for token, so the comparison has to tolerate small differences.
- **Keep-at-home models.** Per request this is built: `X-Anyjetson-Trust: own`.
  Still to do: marking a model so that every request for it stays home without
  the caller having to ask.
- **Node keys that rotate.** Today the head keeps a copy of each node's API key
  from the moment it joined.

## Jobs

- **Batched test runs in `job edit`.** Tests run once per task, on the
  coordinator, which becomes the bottleneck with many boards. Test several
  patches together and split a batch only when it fails.
- **A planning pass that fixes interfaces.** `job plan` drafts tasks. A stronger
  version would first write the shared names and signatures to a file every task
  reads.
- **`job edit` on a second machine's checkout.** Today the coordinator needs the
  repository on its own disk.

## Small boards

- **More context in less memory.** Store the conversation memory (the KV cache)
  at lower precision so an 8 GB board can hold longer conversations.
  quake3-model found that recent context needs full precision and only old
  context tolerates 8 bits; llama.cpp's setting is all or nothing, so the quality
  cost has to be measured before this becomes a default.
- **A pool that gets faster, not only bigger.** Pool mode splits a model by
  layers, so boards work one after another. Splitting within each layer lets them
  work at the same time. [distributed-llama](https://github.com/b4rtaz/distributed-llama)
  does this with its own engine and model format; quake3-model's notes point out
  that the number of messages per token, not their size, sets the cost. A
  research item, not a near-term one.
- **A tier below Jetson.** The gateway only needs a node to answer HTTP. A
  Raspberry Pi running a small engine such as quake3-model's `q3pi` could join a
  farm for tagging-sized jobs. A novelty at a few tokens per second, and that
  project has no license file yet, so this waits on its author.

## Method

- **An experiment log.** Every speed claim in this repository should point to a
  numbered entry in [experiments/](../experiments/README.md) that says what was
  run, on what, and whether the number was measured or estimated. Started.
- **`anyjetson bench` everywhere.** Built. Each node that joins should run it and
  report, so a scaling chart can be drawn from measured numbers.
- **Failures written down.** An idea that was tried and did not work belongs in
  the experiment log too, so nobody tries it twice.

## Not planned

- **A hosted-model fallback.** This project runs open weights on hardware you
  control. That is the point of it.
- **Formatting drives during an install.** Too easy to get wrong.
- **JetPack 4.** Its compiler cannot build current llama.cpp.
