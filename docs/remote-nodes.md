# Nodes at another site

A farm node does not have to be in the same building. Any Jetson that can reach
the head over a private network can join, and Tailscale is the simple way to
get that across home routers with no port forwarding.

Remote nodes are **farm nodes only**. Pool mode needs a wired switch.

## What the owner of the farm does

1. In the Tailscale admin console, create an **auth key** for the new node.
   Make it single-use, give it a short expiry, and give it a tag such as
   `tag:aj-node` so the node is owned by the tailnet and not by a person.
2. Add access rules so that node can reach the farm and nothing else (below).
3. On the head, run `sudo anyjetson invite THEIR-NAME` and send the friend the
   line it prints plus the auth key. The invite gives them their own
   contributor ID, so their board is credited to them
   ([swarm.md](swarm.md)).

## What the friend runs

```bash
curl -fsSL https://raw.githubusercontent.com/cherbini/anyjetson-llm/main/install.sh | sudo bash -s -- \
  --tailscale-authkey tskey-auth-XXXX --invite aj1.XXXX
```

The installer installs Tailscale if it is missing, connects with the key, then
installs the model server and joins the farm. `--check` first is a good idea;
it changes nothing.

## Limiting what a friend's node can reach

By default every device on a tailnet can reach every other. A friend's Jetson
should reach the farm gateway and nothing else of yours. In the Tailscale
access controls, rules of this shape do that:

```json
{
  "tagOwners": {
    "tag:aj-node": ["autogroup:admin"]
  },
  "acls": [
    {"action": "accept", "src": ["autogroup:member"], "dst": ["*:*"]},
    {"action": "accept", "src": ["tag:aj-node"],      "dst": ["100.64.0.10:8900"]},
    {"action": "accept", "src": ["100.64.0.10"],  "dst": ["tag:aj-node:8090"]}
  ]
}
```

Replace `100.64.0.10` with your head's Tailscale address.

- The first rule keeps your own devices talking to each other as before.
- The second lets tagged nodes reach the gateway port on the head.
- The third lets the head send work to the nodes' model servers.

Tagged nodes get nothing else: they cannot reach your other machines or each
other.

**This is a starting point, not a tested policy.** Merge it into the rules you
already have instead of replacing them, and use the admin console's preview to
confirm who can reach what before saving. A mistake here can cut your own
devices off from each other.

## What both sides should know

- **The head sees the node's API key.** Joining hands it over so the head can
  send work. Traffic between head and node is plain HTTP inside the Tailscale
  tunnel, which encrypts it.
- **Prompts run on the friend's hardware.** Whoever owns a node can read what
  is sent to it. Do not send a friend's node anything you would not show them.
  To keep sensitive work at home, ask for a model that only your own nodes
  serve.
- **A node can leave at any time.** The gateway marks it down and sends work
  elsewhere. To remove it for good, on the head:
  `curl -H "Authorization: Bearer JOIN_TOKEN" -d '{"name":"NODE"}' http://127.0.0.1:8900/cluster/leave`
- **Revoke by key.** Deleting the node in the Tailscale console cuts it off
  whatever it is running.
