# -*- coding: utf-8 -*-
"""
PreToolUse hook for the unattended alert-responder session.

The prompt tells the agent "never do anything irreversible". A prompt is a
request, not a boundary, so this hook enforces it in code:

  * Active ONLY when CLAUDE_ALERT_RESPONDER=1 (set by Start-AlertResponder.ps1).
    In a normal interactive session it exits immediately and changes nothing.
  * Blocks destructive shell commands (deletes, force-push, DROP/TRUNCATE/DELETE,
    killing processes by name, editing scheduled tasks, spending money...).
  * Write/Edit are allowed only inside a git repo (the launcher snapshotted every
    repo before the run) or inside the run directory. Anything else has no
    restore point, so it is refused.

Blocking = exit code 2 + a reason on stderr, which Claude Code feeds back to the
model so it can describe the needed action in REPORT.md instead.
"""
import json
import os
import re
import subprocess
import sys

DENY = [
    (r'\brm\s+(-\w*\s+)*-\w*[rf]', 'recursive/forced delete (rm -r/-f)'),
    (r'\brm\s+[^|;&]*\*', 'delete with a wildcard'),
    (r'Remove-Item\b', 'Remove-Item: move the file into the run directory instead'),
    (r'\b(del|erase|rmdir|rd)\s+/', 'cmd delete'),
    (r'\bshred\b|\bunlink\b|\btruncate\s+-s', 'destroying a file'),
    (r'git\s+push\b[^|;&]*(\s-f\b|--force)', 'git push --force'),
    (r'git\s+reset\s+--hard', 'git reset --hard'),
    (r'git\s+clean\b', 'git clean'),
    (r'git\s+(branch|tag)\s+-D\b', 'deleting a branch/tag'),
    (r'git\s+(checkout|restore)\s+(--\s+)?\.(\s|$)', 'discarding the whole worktree'),
    (r'git\s+(stash\s+(drop|clear)|update-ref\s+-d|reflog\s+expire|gc\b|filter-branch|filter-repo)',
     'deleting history / restore points'),
    (r'\b(DROP\s+(TABLE|DATABASE|SCHEMA|COLUMN|INDEX)|TRUNCATE\b|ALTER\s+TABLE\s+\S+\s+DROP)', 'DROP/TRUNCATE'),
    (r'\bDELETE\s+FROM\b', 'DELETE FROM: left to a human'),
    (r'\b(taskkill|Stop-Process|kill)\b(?![^|;&]*(/PID|-Id\s|\s\d{2,}))', 'killing a process not by PID'),
    (r'schtasks\s+/(Delete|Change)|Unregister-ScheduledTask|Disable-ScheduledTask', 'changing scheduled tasks'),
    (r'\b(Restart-Computer|Stop-Computer|shutdown|reboot|format\s+[a-z]:)', 'reboot/shutdown/format'),
    (r'\beas\s+(build|update|submit)\b|\bnpm\s+publish\b', 'an action that costs money or publishes'),
    (r'crontab\s+(-r|-)', 'replacing/removing a crontab'),
    (r'(>\s*|Set-Content\s+|Out-File\s+)[^|;&]*(\.claude[\\/]settings|\.git-credentials|\.ssh[\\/])',
     'writing a sensitive config file'),
    (r'\bmv\s+[^|;&]*\s/dev/null|>\s*/dev/null\s*<', 'destroying data'),
]


def git_root(path):
    d = path if os.path.isdir(path) else os.path.dirname(path)
    while d and not os.path.isdir(d):
        d = os.path.dirname(d)
    try:
        r = subprocess.run(['git', '-C', d, 'rev-parse', '--show-toplevel'],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def block(reason):
    sys.stderr.write(
        f"Blocked by responder_guard: {reason}.\n"
        "This unattended session may not do anything without a full restore point. "
        "If the fix really needs this, do not do it: describe it in REPORT.md and leave it to the owner.\n")
    sys.exit(2)


def main():
    if os.environ.get('CLAUDE_ALERT_RESPONDER') != '1':
        return
    sys.stdin.reconfigure(encoding='utf-8-sig')
    try:
        data = json.load(sys.stdin)
    except ValueError:
        block('unreadable hook input')   # fail closed
    tool = data.get('tool_name', '')
    inp = data.get('tool_input', {}) or {}

    if tool in ('Bash', 'PowerShell'):
        cmd = inp.get('command', '')
        for pat, why in DENY:
            if re.search(pat, cmd, re.IGNORECASE):
                block(why)
    elif tool in ('Write', 'Edit', 'NotebookEdit'):
        path = os.path.abspath(inp.get('file_path') or inp.get('notebook_path') or '')
        run_dir = os.environ.get('CLAUDE_RESPONDER_RUN_DIR', '')
        if run_dir and os.path.normcase(path).startswith(os.path.normcase(os.path.abspath(run_dir))):
            return
        if '.claude' in path.lower().split(os.sep):
            block('editing Claude config/memory: propose it in REPORT.md instead')
        if not git_root(path):
            block(f'editing a file outside any git repo ({path}): it has no restore point')


if __name__ == '__main__':
    main()
