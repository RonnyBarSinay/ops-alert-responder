# Starts an unattended (headless) Claude Code session that investigates and, where
# safe, fixes the open ops alerts. Triggered by Send-Alert.ps1 on every "fail" alert
# via a scheduled task (MultipleInstances=IgnoreNew prevents double runs).
#
# The restore point is created HERE, before the model starts, and does not rely on
# the model remembering to make one:
#   * every git repo under $ProjectsRoot is snapshotted, including uncommitted files,
#     to refs/restore-points/<run-id> (via a temporary index: worktree and real index
#     are untouched);
#   * responder_guard.py (PreToolUse hook) blocks deletes and irreversible actions;
#   * for remote servers / databases the prompt requires a backup before every write,
#     logged in RESTORE.md.
param(
    [string]$ProjectsRoot = "$env:USERPROFILE\projects",
    [int]$ThrottleHours = 6,      # at most one run per 6h; still-open alerts wait for the next one
    [int]$TimeoutMin    = 75,
    [double]$BudgetUsd  = 5       # hard per-run cap, enforced by Claude Code (--max-budget-usd)
)
$ErrorActionPreference = 'Continue'
$Ops    = Split-Path $PSScriptRoot -Parent
$Here   = $PSScriptRoot
$StateF = "$Here\.last_run"
$LogF   = "$Here\responder.log"

function Log($m) { Add-Content -Path $LogF -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $m" -Encoding UTF8 }

$env:CLAUDE_ALERT_RESPONDER = '1'   # arms the guard hook; also stops Send-Alert from re-triggering us

$open = & python "$Ops\alerts_inbox.py" list | Where-Object { $_ -match '^! ' }
if (-not $open) { Log 'no open fail alerts, exiting'; exit 0 }

if (Test-Path $StateF) {
    $last = [datetime]::Parse((Get-Content $StateF -Raw).Trim())
    if (((Get-Date) - $last).TotalHours -lt $ThrottleHours) {
        Log "throttled: previous run at $last ($(@($open).Count) open alerts will wait)"; exit 0
    }
}
(Get-Date -Format 's') | Set-Content $StateF

$RunId  = Get-Date -Format 'yyMMdd-HHmmss'
$RunDir = "$Here\runs\$RunId"
New-Item -ItemType Directory -Force $RunDir | Out-Null
$env:CLAUDE_RESPONDER_RUN_DIR = $RunDir
Log "run $RunId - $(@($open).Count) open alerts"

# ── Restore point: snapshot every repo, including uncommitted changes.
$restore = @("# Restore point - run $RunId", '',
    'State of every repo before the run (including uncommitted work). To restore repo files:',
    '```', 'git -C <repo> restore --source=<sha> --worktree --staged -- .', '```',
    'Files the run created: `git -C <repo> diff --name-only --diff-filter=A <sha>`', '',
    '| repo | HEAD | snapshot |', '|---|---|---|')
$tmpIdx = "$RunDir\snapshot.index"
foreach ($d in Get-ChildItem $ProjectsRoot -Directory) {
    if (-not (Test-Path "$($d.FullName)\.git")) { continue }
    $head = (git -C $d.FullName rev-parse HEAD 2>$null)
    if (-not $head) { continue }
    $env:GIT_INDEX_FILE = $tmpIdx
    git -C $d.FullName read-tree HEAD 2>$null
    git -C $d.FullName add -A 2>$null
    $tree = git -C $d.FullName write-tree 2>$null
    Remove-Item Env:\GIT_INDEX_FILE
    Remove-Item $tmpIdx -ErrorAction SilentlyContinue
    $snap = git -C $d.FullName commit-tree $tree -p $head -m "restore point $RunId (alert responder)" 2>$null
    if ($snap) {
        git -C $d.FullName update-ref "refs/restore-points/$RunId" $snap
        $restore += "| $($d.Name) | $($head.Substring(0,10)) | $snap |"
    } else {
        $restore += "| $($d.Name) | $($head.Substring(0,10)) | snapshot FAILED |"
    }
}
$restore += @('', '## Server / DB changes (the agent adds one line per change, BEFORE making it)', '')
$restore | Set-Content "$RunDir\RESTORE.md" -Encoding UTF8
Log 'restore point created'

$prompt = (Get-Content "$Here\responder_prompt.md" -Raw -Encoding UTF8).
    Replace('{RUN_ID}', $RunId).Replace('{RUN_DIR}', $RunDir).Replace('{OPS}', $Ops)
[IO.File]::WriteAllText("$RunDir\prompt.md", $prompt, (New-Object Text.UTF8Encoding $false))

# Not Get-Command claude: on Windows that returns the npm .ps1 shim, and Start-Process
# on a .ps1 silently runs nothing (the first test run exited instantly with no output).
$claude = "$env:APPDATA\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
$args_ = @('-p', '"Handle the open ops alerts exactly per the appended instructions."',
           '--append-system-prompt-file', "`"$RunDir\prompt.md`"",
           '--permission-mode', 'bypassPermissions', '--max-budget-usd', $BudgetUsd)
$p = Start-Process -FilePath $claude -ArgumentList $args_ -WorkingDirectory $ProjectsRoot -PassThru -NoNewWindow `
        -RedirectStandardOutput "$RunDir\output.txt" -RedirectStandardError "$RunDir\stderr.txt"
$null = $p.Handle   # without this, ExitCode comes back empty in Windows PowerShell 5.1
if (-not $p.WaitForExit($TimeoutMin * 60 * 1000)) {
    & taskkill /PID $p.Id /T /F | Out-Null
    Log "run $RunId killed after $TimeoutMin minutes (PID $($p.Id))"
    $code = 'timeout'
} else { $code = $p.ExitCode }
Log "run $RunId finished: $code"

# The watcher is watched: no clean exit or no report => a fail alert of its own.
# (Send-Alert won't re-trigger the responder because CLAUDE_ALERT_RESPONDER=1.)
if ("$code" -ne '0' -or -not (Test-Path "$RunDir\REPORT.md")) {
    $tail = ((Get-Content "$RunDir\stderr.txt", "$RunDir\output.txt" -Tail 25 -ErrorAction SilentlyContinue) -join "`n")
    & "$Ops\Send-Alert.ps1" -Subject "Alert responder did not finish cleanly ($code)" `
        -Body "run $RunId, dir: $RunDir`nrestore point: $RunDir\RESTORE.md`n`n$tail" -Source 'claude-responder' -Level fail | Out-Null
}
exit 0
