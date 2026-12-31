# Sharing a farm: invites, credit and trust

A farm can be more than one person's boards. Each person gets a contributor
ID, every board they add is credited to them, and the work their boards do for
other people earns them a place nearer the front of the line.

This is built for people who know each other. What it would take to open a
farm to strangers is in the [roadmap](roadmap.md#a-jetson-swarm), not here.

## Inviting someone

On the head:

```bash
sudo anyjetson invite kevin
```

That prints two things for Kevin:

1. **One line to run on each Jetson he wants to add.** It ends in an invite
   code, which carries the head's address and a join token that is his alone.
2. **His own API key and the farm address**, for using the farm from any
   OpenAI-compatible app.

Both are secrets. To withdraw them:

```bash
sudo anyjetson revoke kevin
```

His key and join token stop working at once and his boards leave the farm. His
history stays in the credit log. A later `invite kevin` issues new secrets.

A board at another site has to be able to reach the head first; see
[remote-nodes.md](remote-nodes.md). Add `--tailscale-authkey KEY` to the line.

## Farm node or pool worker: the head decides

A joining board does not have to choose a role. The installer tells the head
how much memory the board has and whether its link is wired, and the head
answers with a role and the reason, which `--check` shows before anything is
installed:

| The board | Role | Why |
| --- | --- | --- |
| Reaches the head over Tailscale | farm node | pooling needs a wired switch beside the head |
| On Wi-Fi | farm node | pooling needs a wired link |
| Wired, beside the head, under 6 GB | pool worker | too small to run a useful model alone, so it lends its memory to a bigger model on the head |
| Wired, beside the head, 6 GB or more | farm node | it can run its own model and answer by itself |

`--role pool-worker` or `--role single` overrides the answer. The 6 GB line is
`pool_below_gb` in `/etc/anyjetson/gateway.json`.

The short version of the two roles:

- **Farm node:** runs its own model and answers whole requests. More farm
  nodes means more requests at once. This is the role that earns credit.
- **Pool worker:** holds no model. It lends memory so the head can run a model
  too big for any one board. A pooled model is never faster than a single
  board that fits it. A pool worker earns no credit yet; see the roadmap.

## Credit

```bash
sudo anyjetson credits
```

```
CONTRIBUTOR    NODES        GAVE       USED    BALANCE    OWN USE  REQUESTS
owner          1            25.6        0.0       25.6       16.4         1
kevin          0             0.0       25.6      -25.6        0.0         1
```

- **One credit is one token written.** A token read counts 0.2, because a board
  reads several times faster than it writes (`input_weight` in the gateway
  config). Prompt tokens a node already had cached are not counted.
- **GAVE** is work your boards did for other people. **USED** is work other
  people's boards did for you. Work on your own boards moves no credit and is
  shown as OWN USE.
- **Nobody is refused for a low balance.** Credit only orders the line when
  boards are busy:
  1. the owner of a board goes first on that board;
  2. then whoever has the higher balance;
  3. then whoever has waited longest.

So adding a board never costs you your own board, and a small board that works
through the night for others earns its owner a turn on the big ones.

The log is `/var/lib/anyjetson-run/ledger.jsonl`: one line per piece of work,
appended and never edited. Balances are worked out from it each time the
gateway starts.

**What credit is not.** It is not money, it cannot be transferred, and it is
counted by the head from token counts the serving node reports. A dishonest
node could overstate its work. Between people who know each other that is an
acceptable risk; the checks that would remove it are on the roadmap.

## Keeping a request on your own boards

Every request can say how far it may travel:

```bash
curl http://HEAD:8900/v1/chat/completions \
  -H "Authorization: Bearer YOUR_KEY" -H "X-Anyjetson-Trust: own" ...
```

| Header | The request may run on |
| --- | --- |
| `X-Anyjetson-Trust: own` | only boards you added |
| `X-Anyjetson-Trust: known` (the default) | any member's board |

A request is never sent wider than it asked for. With `own` and none of your
boards able to take it, the answer is a `503 no_own_node` error, not another
person's board.

Every reply names the board and its owner in the `X-Anyjetson-Node` and
`X-Anyjetson-Owner` headers.

**What `own` does not protect.** Every request passes through the head, so
whoever runs the head can see it. `own` keeps your prompt off other members'
boards. It does not hide it from the head's owner.

## What a member can and cannot do

| | Owner of the head | Invited member |
| --- | --- | --- |
| Use the farm | yes | yes, with their own key |
| Add boards | yes | yes, credited to them |
| Replace or remove someone else's board | remove only | no |
| Invite or revoke people | yes | no |
| See the node list and the credit table | yes | yes |
| See anyone's keys | their own | their own |

## A reply that is too fast

A node that suddenly reports several times its own usual speed is either
broken or not doing the work. The gateway counts such a reply, keeps it out of
the node's average, and writes a `flag` line to the credit log.
`anyjetson status` shows the count. Nothing is blocked automatically.

## Where these ideas came from

- [Mesh LLM](https://github.com/Mesh-LLM/mesh-llm): a request that states how
  far it may travel and fails closed, a join token treated as something to
  scope and revoke, and putting the owner first on their own hardware.
- [AI Horde](https://github.com/Haidra-Org/AI-Horde): contribution that buys
  priority and not access, credit kept as an append-only log, and cheap signs
  of a cheating worker such as an impossible speed.
- [Petals](https://github.com/bigscience-workshop/petals): the BitTorrent
  framing, and its plain advice to keep sensitive work in a private swarm.

No code from any of them is used. Mesh LLM is the fuller system if your
machines can run it; its release build does not start on JetPack 5 (see
[experiment E7](../experiments/README.md)).
