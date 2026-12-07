# ops-alert-responder

An unattended Claude Code agent that wakes up when a scheduled job fails, finds the
cause, fixes it when it's safe to, and sends me a plain-language report with the
exact restore command. It has been running in production on my Windows server since
October 2026. It's covered 100+ runs over a dozen jobs: nightly DB backups for ~40
databases, web crawlers, and security and supply-chain checks.

This is a cleaned copy of the real thing. Hosts, paths, credentials and client
names have been removed. The logic is unchanged.

## The loop

```
scheduled job fails
   └─> Send-Alert.ps1 ── 1. append to alerts.jsonl  (local inbox, written first)
                      ── 2. schtasks /Run "Claude Alert Responder"
                      ── 3. notify a human (email / push)
                              │
Start-AlertResponder.ps1 <────┘
   ├─ throttle: max 1 run / 6h, IgnoreNew = never two at once
   ├─ restore point: snapshot EVERY git repo (incl. uncommitted) to refs/restore-points/<run>
   ├─ claude -p  --append-system-prompt-file responder_prompt.md
   │             --permission-mode bypassPermissions  --max-budget-usd 5   (75 min timeout)
   │     └─ responder_guard.py (PreToolUse) blocks anything irreversible
   ├─ agent writes REPORT.md + RESTORE.md, emails the report, acks what it fully handled
   └─ no clean exit or no REPORT.md  =>  a fail alert about the responder itself
```

## How I know it's wrong

- **An alert stays open until it's acked.** The agent acks only what it fully handled.
  Every interactive Claude session I open also gets the open alerts injected by a
  hook (`alerts_inbox.py`), so nothing quietly sits in an inbox.
- **The watcher is watched.** A non-zero exit, a timeout or a missing `REPORT.md` raises
  its own fail alert. The env flag `CLAUDE_ALERT_RESPONDER=1` stops it from
  re-triggering itself.
- **Every change can be traced and undone.** A git snapshot is taken before the
  model starts. Remote file and DB changes are backed up first, and each one has a
  line in `RESTORE.md` with the exact undo command.

## Why the boundary is in code, not in the prompt

The prompt says "never do anything irreversible", but a prompt is a request.
`responder_guard.py` turns it into a rule. It blocks deletes, force-push,
`DROP`/`TRUNCATE`/`DELETE`, killing processes by name, editing scheduled tasks,
anything that costs money, and writes outside a git repo (which would have no
restore point). When the agent is blocked, it writes what's needed into the report
and leaves it to me. It's told not to look for another way around the block.

## Model and harness

- **Claude Code in headless mode (`claude -p`)**, not a custom agent loop. The
  failures cross systems: Windows Task Scheduler, cPanel over SSH, MySQL, PHP and
  Python crawlers. Claude Code already has the tools, the hook system and my
  per-project `CLAUDE.md` files, so the agent works with the same context I have.
- **Opus**, because a wrong "fix" in production costs far more than the tokens do.
- **Cost:** a hard cap of `$5` per run via `--max-budget-usd`. Typical runs take 1-10
  minutes.

## A real run

The nightly backup job exited with code 1. That was by design: it fails if the
hosting account has a database that isn't in the backup list. A new client's
database had been created the day before. The agent:

1. read the site config on the server to get the DB credentials, without printing the password,
2. added the database to the backup list (after keeping a `.bak` of the list),
3. verified a real `mysqldump` (11 tables),
4. deliberately did **not** re-run the full backup, so the good dumps from that night
   weren't overwritten,
5. reported, with the one-line restore command.

It took 4 minutes, before I woke up.

## Files

| file | role |
|---|---|
| `Send-Alert.ps1` | the single alert path for all jobs |
| `alerts_inbox.py` | local inbox, CLI, and Claude Code hook |
| `responder/Start-AlertResponder.ps1` | throttle, restore point, headless run, watchdog |
| `responder/responder_prompt.md` | the agent's operating rules |
| `responder/responder_guard.py` | PreToolUse hook that enforces "nothing irreversible" |
| `settings.example.json` | hook wiring |
