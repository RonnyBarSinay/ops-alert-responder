# The single alert path for every scheduled job on the server.
#
# Why one script: jobs used to have no alerting at all, and one crawler failed
# silently for six weeks. Now every job calls this on failure, so there aren't five
# implementations that each break differently.
#
# Usage:
#   & ".\Send-Alert.ps1" -Subject "X failed" -Body $logTail -Source "X" [-Level info|report]
#
# Order matters:
#   1. append to the local inbox (alerts.jsonl) FIRST - even if email delivery fails,
#      the record exists and Claude sessions see it through a hook;
#   2. on "fail", start the unattended responder (scheduled task);
#   3. notify a human (email / push). Plug in your own notifier below.
param(
    [Parameter(Mandatory = $true)][string]$Subject,
    [Parameter(Mandatory = $true)][string]$Body,
    [string]$Source = '',
    [ValidateSet('fail', 'info', 'report')][string]$Level = 'fail'
)

# 1. Local inbox. AppendAllText with UTF-8 *without* BOM: Add-Content -Encoding UTF8
#    in PowerShell 5.1 writes a BOM and breaks line-by-line JSON parsing.
try {
    $rec = [ordered]@{
        id      = (Get-Date -Format 'yyMMddHHmmss') + '-' + (Get-Random -Maximum 1000)
        time    = (Get-Date -Format 's')
        level   = $Level
        source  = $Source
        subject = $Subject
        body    = $Body
    }
    [IO.File]::AppendAllText("$PSScriptRoot\alerts.jsonl",
        ($rec | ConvertTo-Json -Compress) + "`n", (New-Object Text.UTF8Encoding $false))
} catch { Write-Output "alerts.jsonl write failed: $($_.Exception.Message)" }

# 2. A failure starts the unattended responder - but never from inside the responder
#    itself (CLAUDE_ALERT_RESPONDER=1), or it would loop. The task also throttles
#    itself (one run per 6h) and IgnoreNew prevents parallel runs.
if ($Level -eq 'fail' -and $env:CLAUDE_ALERT_RESPONDER -ne '1') {
    try { & schtasks.exe /Run /TN 'Claude Alert Responder' 2>&1 | Out-Null } catch { }
}

# 3. Notify a human. Replace with your channel (SMTP, Slack/Teams webhook, push...).
#    Tip: if the notifier needs SSH to a host, base64 the text - PowerShell strips
#    outer quotes and the remote shell chokes on free text (caught in testing).
if ($env:OPS_ALERT_WEBHOOK) {
    try {
        $json = [ordered]@{ subject = $Subject; body = $Body; level = $Level; source = $Source } | ConvertTo-Json -Compress
        Invoke-RestMethod -Uri $env:OPS_ALERT_WEBHOOK -Method Post -TimeoutSec 10 `
            -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($json)) | Out-Null
    } catch { Write-Output "notify failed: $($_.Exception.Message)" }
}
Write-Output "alert[$Level] '$Subject' recorded"
