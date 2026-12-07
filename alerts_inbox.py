# -*- coding: utf-8 -*-
"""
Local alert inbox that Claude Code reads by itself.

Before this, alerts only reached the owner's email, and Claude knew about a failure
only if a human copy-pasted it. Now:

  Send-Alert.ps1 appends every alert to alerts.jsonl BEFORE notifying anyone.
  Claude Code hooks (see settings.example.json) run this file:
    SessionStart      -> all open fail alerts (not yet acked)
    UserPromptSubmit  -> only what arrived since this session last saw the inbox
  Nothing new -> empty output, no noise.

Manual use:
  python alerts_inbox.py list [--all]       open alerts (or everything)
  python alerts_inbox.py show <id>          full body
  python alerts_inbox.py ack <id>... | --all  mark handled
"""
import json
import os
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, 'alerts.jsonl')
ACKED = os.path.join(HERE, 'alerts_acked.txt')
SEEN = os.path.join(HERE, '.alerts_seen.json')   # session_id -> rows already shown
OPEN_DAYS = 14          # older open alerts stop being injected (still in list --all)
BODY_PREVIEW = 1200     # long bodies (log tails) are trimmed in the hook; full text via show


def load():
    if not os.path.exists(INBOX):
        return []
    rows = []
    with open(INBOX, encoding='utf-8-sig') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                rows.append({'id': '?', 'time': '', 'level': 'fail', 'source': 'alerts_inbox',
                             'subject': 'corrupt line in alerts.jsonl', 'body': line[:500]})
    return rows


def acked():
    if not os.path.exists(ACKED):
        return set()
    with open(ACKED, encoding='utf-8') as f:
        return {l.split()[0] for l in f if l.strip()}


def is_open(r, ack, now):
    if r.get('level') == 'info' or r.get('id') in ack:
        return False
    try:
        t = datetime.fromisoformat(r['time'][:19])
    except (KeyError, ValueError):
        return True
    return now - t < timedelta(days=OPEN_DAYS)


def fmt(r, preview=True):
    body = r.get('body', '')
    if preview and len(body) > BODY_PREVIEW:
        body = '...' + body[-BODY_PREVIEW:]   # keep the tail: that's where the error is
    return f"[{r.get('id')}] {r.get('time', '')[:16]} · {r.get('source') or '-'} · {r.get('subject')}\n{body}"


def hook():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    event = data.get('hook_event_name', '')
    sid = data.get('session_id', 'unknown')
    rows = load()
    ack = acked()
    now = datetime.now()

    seen = {}
    if os.path.exists(SEEN):
        try:
            with open(SEEN, encoding='utf-8') as f:
                seen = json.load(f)
        except ValueError:
            seen = {}

    if event == 'SessionStart':
        show = [r for r in rows if is_open(r, ack, now)]
        header = f"Ops inbox: {len(show)} open fail alerts (not acked)"
    else:
        start = seen.get(sid, len(rows))
        show = [r for r in rows[start:] if r.get('level') != 'info']
        fails = sum(1 for r in show if r.get('level') == 'fail')
        header = (f"New fail alert just arrived ({fails})" if fails else
                  "New report from the unattended responder: summarize it for the user and ack")

    seen[sid] = len(rows)
    if len(seen) > 200:
        seen = dict(list(seen.items())[-100:])
    try:
        with open(SEEN, 'w', encoding='utf-8') as f:
            json.dump(seen, f)
    except OSError:
        pass

    if not show:
        return
    out = [header, '']
    out += [fmt(r) + '\n' for r in show[-8:]]
    if len(show) > 8:
        out.append(f"(and {len(show) - 8} older - see list)")
    out.append(
        "Instruction to Claude: investigate the failure yourself (task log, scheduler, server); "
        "the user should never have to paste the email. Tell them briefly what failed and what you did. "
        f"When handled: python \"{os.path.join(HERE, 'alerts_inbox.py')}\" ack <id>. Full body: show <id>.")
    sys.stdout.write('\n'.join(out) + '\n')


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    args = sys.argv[1:]
    cmd = args[0] if args else 'list'
    if cmd == 'hook':
        try:
            # utf-8-sig: a pipe from PowerShell adds a BOM and json.load silently fell
            # back to {} (caught in testing: SessionStart showed nothing)
            sys.stdin.reconfigure(encoding='utf-8-sig')
            hook()
        except Exception as e:   # a crashing hook must never break a session
            sys.stdout.write(f"(alerts_inbox hook error: {e})\n")
        return
    rows = load()
    ack = acked()
    if cmd == 'list':
        now = datetime.now()
        sel = rows if '--all' in args else [r for r in rows if is_open(r, ack, now)]
        for r in sel:
            # ! = open failure (only these start the responder) · r = responder report
            lv = r.get('level')
            mark = '✓' if r.get('id') in ack else {'info': 'i', 'report': 'r'}.get(lv, '!')
            print(f"{mark} [{r.get('id')}] {r.get('time', '')[:16]} · {r.get('source') or '-'} · {r.get('subject')}")
        print(f"({len(sel)} shown of {len(rows)})")
    elif cmd == 'show':
        for r in rows:
            if r.get('id') in args[1:]:
                print(fmt(r, preview=False))
    elif cmd == 'ack':
        ids = [r.get('id') for r in rows if r.get('id') not in ack] if '--all' in args else args[1:]
        with open(ACKED, 'a', encoding='utf-8') as f:
            for i in ids:
                f.write(f"{i} {datetime.now().isoformat(timespec='seconds')}\n")
        print(f"acked {len(ids)}")
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
