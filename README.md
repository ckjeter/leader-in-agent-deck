# leader

A leader harness for coding agents, built on [agent-deck](https://github.com/asheshgoplani/agent-deck). One agent session becomes the leader: it splits a task, hands each piece to a worker session running a harness and model you chose, checks what comes back, and writes a grade to a ledger. Over time the ledger shows which harness and model is good at which kind of work.

**TL;DR** Hand this repo to your agent and let it set itself up:

```
Set up https://github.com/ckjeter/leader-in-agent-deck for me. Follow its ONBOARD.md.
```

It installs the skill, asks what you have, and writes a roster that fits. After that, start a task with `/leader`, or just ask for leader mode.

This is a personal project and is not part of agent-deck. agent-deck does the heavy lifting: it starts the worker sessions, carries messages between them, and keeps every worker visible as a terminal pane you can open and read.

## The loop

![The leader loop: split, launch, wait, verify, log](docs/loop.svg)

1. **Split** the task into pieces and give each a class: `impl`, `review`, `research`, `bulk`, `read`, `write`.
2. **Launch** a worker for each piece with a written brief. The roster says which harness and model goes first for that class.
3. **Wait** for the worker to finish, hit a limit, or ask a question.
4. **Verify** the result. If it needs fixing, send it back to the same worker while its context is warm.
5. **Log** a grade from 1 to 3 to the ledger, including the pieces the leader did itself.

The leader is an ordinary agent session with a skill loaded, so it keeps full capability. It delegates when a brief is cheaper than doing the work, and does the rest itself.

Demo: the loop running in a real agent-deck setup, on a sample project made for the recording. Waits are sped up.

https://github.com/user-attachments/assets/67aa3caf-e339-42eb-9568-be68dba1a68c

## What agent-deck gives it

- **Sessions talk to each other.** A brief goes out as a message, a follow-up goes to the same worker, and a worker that is blocked can ask its leader a question. Nothing is hidden inside one harness's private subagents.
- **Handoffs are files.** Every run has a folder with `brief.md`, `result.md` and each follow-up, so another session, or you, can pick a piece of work up from what was written down.
- **Mixed harnesses.** Claude Code, Codex and pi workers sit side by side in the same group, launched the same way.
- **More than one machine.** See below.

## Across machines

This is how I run it. Each machine has agent-deck, and they are joined with `agent-deck remote add <name> <user@host>`. I recommend [Tailscale](https://tailscale.com/) for the network between them, so every host is reachable by name without opening ports.

With that in place a leader is not tied to the machine you are sitting at. From one deck you can open a leader on any host, message it, read its output and hand work from a session on one machine to a session on another. Each leader launches its workers on its own host, next to the code it is working on. Each host writes its own ledger file, so ledgers from several machines merge by concatenating them.

## Quickstart

You need agent-deck working first, with at least one agent CLI it can launch. [ONBOARD.md](ONBOARD.md) is the same setup written for an agent to follow. By hand:

```sh
git clone https://github.com/ckjeter/leader-in-agent-deck ~/.claude/skills/leader
mkdir -p ~/.config/leader
cp ~/.claude/skills/leader/roster.example.toml ~/.config/leader/roster.toml
uv run ~/.claude/skills/leader/scripts/leader.py health
```

`health` should print `"mode": "normal"`. The example roster lists more workers than most people have. Workers whose CLI is not installed are marked `available: false` and the leader skips them, so it runs as is with only Claude Code. A CLI that is installed but has no access to a listed model still fails at launch, so remove the workers you cannot run. Then start a Claude Code session through agent-deck and type:

```
/leader add retry with backoff to the fetch client, with tests
```

For Codex and pi, clone into `~/.agents/skills/leader` instead and ask the agent to run the task in leader mode.

Asking in plain words works too. An agent may also suggest leader mode on its own for a large task, but the skill tells it to describe the split and wait for your yes before it launches anything.

## The roster

`roster.example.toml` is close to the lineup I run. It records what I chose to try and why, not a verdict on any model. The rules behind it:

- Subscriptions I already pay for do most of the work.
- The strongest model stays on the leader.
- The same model appears under two harnesses on purpose, so the ledger can tell the model from the harness.
- Models I am only curious about get no default slot. New workers get tried through bakeoffs: one piece per round goes to the default and to a challenger, when both pools have room. The challenger is a worker I put on trial or the next choice for that class, and a pair that has been compared twice in 30 days is left alone. It is on by default and the user can turn it off for a task by saying so.

## The ledger

One JSON line per piece of work, in `~/.local/share/leader/ledger/<host>.jsonl`. The rows below are invented for illustration and shortened. The full format is in [references/ledger-v1.md](references/ledger-v1.md).

```json
{"v":1,"type":"dispatch","id":"20260301-101502-a1b2","host":"laptop","route":"delegate","via":"agent-deck","worker":{"id":"codex/gpt-6.1-sol","pool":"codex"},"class":"impl","task":"Add retry with backoff to the fetch client","why":"default for impl, Claude window at 85%","explore":false,"verify":"tests pass, read diff","outcome":"done","grade":2,"rework":"jitter was missing","followups":1}
{"v":1,"type":"dispatch","id":"20260301-101733-c3d4","host":"laptop","route":"delegate","via":"agent-deck","worker":{"id":"pi/deepseek-v4-pro","pool":"opencode-go"},"class":"review","task":"Review the retry change for races","why":"exploration slot, low risk","explore":true,"verify":"checked both findings by hand","outcome":"done","grade":3,"rework":null,"followups":0}
```

`leader roster --class impl` puts quota next to the roster. The leader picks by the roster order and by what each pool has left:

```json
"pools": {"codex": {"windows": [{"label": "5h", "used_percentage": 85}], "ok": false, "why": ["5h window at 85%"]}},
"route": {"impl": {"pick": "claude/opus-5.5", "bakeoff_challenger": null}}
```

The leader does not route on grades. A few dozen self-assigned grades move too much to rank workers. The ledger is for you to analyze, and the order in `defaults` changes when you decide it should.

The ledger holds only what the leader knows: why a worker was picked and how good the result was. Tokens, cost and duration are left to whatever reads the harness transcripts.

## Not built yet

- **Roster upkeep for Claude models.** `leader roster --drift` reports where the roster has fallen behind the models your CLIs offer, and with `[upkeep] auto = true` the leader keeps the roster current by itself. It reads the model lists Codex and pi keep on disk. Claude Code keeps no such list, so Claude workers are not checked.
- **Usage for every pool.** The leader routes around a pool that is running low, but today it can read remaining usage only for Claude. Reading the other pools would make that routing decision better informed.

## Requirements

- [agent-deck](https://github.com/asheshgoplani/agent-deck). Developed against v1.16.
- [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. The helper uses only the standard library.
- At least one worker CLI that agent-deck can launch: `claude`, `codex` or `pi`.

## Known limitations

- **The leader trusts the folders it works in.** By default `launch` marks the worker's folder as trusted, so Claude Code and Codex do not stop at "trust this folder?". A trusted folder's own settings and hooks can run code. Set `trust_folders = false` under `[agent_deck]` in the roster when the leader works in code you did not write.
- **Without that, a new folder stops at the trust prompt.** This also happens to a Codex worker launched with `--worktree`. The worker waits on the prompt. `launch` can time out and the brief may not be delivered. Open the folder once with that CLI first, or accept the prompt in the worker's pane and resend the run's `brief.md` with `agent-deck session send`.
- **A full group queues the worker.** When the agent-deck group is at its concurrency cap the session is queued. The leader's own session holds a slot, so in a group that allows one session the worker never starts. `launch` reports `queued` and `wait` returns `queued` after two minutes. Raise the group's cap, or name a worker group under `[agent_deck]` in the roster.
- **A queued Codex session can start without its brief.** `wait` returns `idle` when a worker sits at a prompt with no completion line. Resend `brief.md` to it with `leader send`.
- **A message sent to a busy Codex pane can sit typed but unsent.** It goes through when Tab is pressed in the pane. Send follow-ups after the worker has stopped.
- **On macOS the ledger file name can drift.** The ledger is named after `hostname -s`, and a Mac reports different short names on different networks. Each new name starts a new ledger file, so the stats split. Map every name your Mac reports to one short name under `[hosts]` in the roster, or set `LEADER_HOST`.
- **Classes are fixed.** `leader log --class` accepts the six classes above and nothing else, so the stats stay comparable.
- **Usage gauges cover three pools, and any other through your own command.** Claude through `agent-deck usage`, Codex through its session files, OpenCode Go through its usage endpoint. That endpoint is not documented and may change. For any other pool, `gauge = "command"` runs a command you name and reads its JSON (format in `roster.example.toml`). When any gauge fails, the pool shows `source: null` and the leader only knows when a worker last hit a limit.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The short version: one problem per pull request, a test that fails without your change, and `sh scripts/check.sh` before you open it. Never post raw ledger rows or briefs, since they contain your paths and task text.

## License

MIT. See [LICENSE](LICENSE).
