[CmdletBinding()]
param([switch]$LibraryOnly)

$script:ResumeSources = @('AGY','CLAUDE','CODEX','CODEX2','CODEX3','OPENCODE','OPENCODE2','OPENCODE3','KILO')
$script:ResumeUuid = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
$script:ResumeLabels = @{
    AGY='AGY / Antigravity'; CLAUDE='Claude'; CODEX='Codex'; CODEX2='Codex 2'; CODEX3='Codex 3'
    OPENCODE='OpenCode'; OPENCODE2='OpenCode 2'; OPENCODE3='OpenCode 3'; KILO='Kilo'
}
$script:ResumeExternalSources = @('OPENCODE','OPENCODE2','OPENCODE3','KILO')

. (Join-Path $PSScriptRoot 'ResumeTranscript.ps1')

function New-ResumeRow($Source,$Id,[datetime]$Date,$Title='',$Directory='',$CodexHome='',$LogPath='') {
    [pscustomobject]@{
        Source=$Source; Id=[string]$Id; Date=$Date; Title=[string]$Title
        Directory=[string]$Directory; CodexHome=[string]$CodexHome; LogPath=[string]$LogPath
    }
}

function Sort-ResumeRows($Rows) {
    $seen = @{}
    foreach($item in ($Rows | Sort-Object @{ Expression='Date'; Descending=$true },Source,Id)) {
        $key = "$($item.Source):$($item.Id)"
        if(!$seen.ContainsKey($key)) {
            $seen[$key]=$true
            $item
        }
    }
}

function Get-LocalResumeRows([string]$Source) {
    $profileDir = $env:USERPROFILE
    switch($Source) {
        AGY {
            $root = Join-Path $profileDir '.gemini\antigravity-cli'
            $times = @{}
            foreach($dir in Get-ChildItem -LiteralPath (Join-Path $root 'brain') -Directory -ErrorAction SilentlyContinue) {
                if($dir.Name -match "^$script:ResumeUuid$") { $times[$dir.Name] = $dir.LastWriteTime }
            }
            foreach($file in Get-ChildItem -LiteralPath (Join-Path $root 'conversations') -File -ErrorAction SilentlyContinue) {
                if($file.Name -match "^($script:ResumeUuid)\.db(?:-wal)?$") {
                    $id = $Matches[1]
                    if(!$times.ContainsKey($id) -or $file.LastWriteTime -gt $times[$id]) { $times[$id] = $file.LastWriteTime }
                }
            }
            foreach($id in $times.Keys) { New-ResumeRow AGY $id $times[$id] }
        }
        CLAUDE {
            foreach($base in '.claude','.claude-work','.claude-personal') {
                $root = Join-Path (Join-Path $profileDir $base) 'projects'
                foreach($file in Get-ChildItem -LiteralPath $root -Filter '*.jsonl' -File -Recurse -ErrorAction SilentlyContinue) {
                    if($file.BaseName -match "^$script:ResumeUuid$") {
                        New-ResumeRow CLAUDE $file.BaseName $file.LastWriteTime -LogPath $file.FullName
                    }
                }
            }
        }
        { $_ -in 'CODEX','CODEX2','CODEX3' } {
            $root=Join-Path $profileDir ('.'+$Source.ToLowerInvariant())
            $sessionRoot=Join-Path $root 'sessions'
            foreach($file in Get-ChildItem -LiteralPath $sessionRoot -Filter 'rollout-*.jsonl' -File -Recurse -ErrorAction SilentlyContinue) {
                if($file.BaseName -match "($script:ResumeUuid)$") {
                    New-ResumeRow $Source $Matches[1] $file.LastWriteTime -CodexHome $root -LogPath $file.FullName
                }
            }
        }
    }
}

function Convert-ResumeTime($Value) {
    if($null -eq $Value){ return }
    if($Value -is [datetime]) { return $Value.ToLocalTime() }
    if($Value -is [datetimeoffset]) { return $Value.LocalDateTime }
    $epoch = [long]0
    if([long]::TryParse([string]$Value,[ref]$epoch)) {
        if($epoch -le 0){ return }
        try {
            if($epoch -ge 100000000000) { return [datetimeoffset]::FromUnixTimeMilliseconds($epoch).LocalDateTime }
            return [datetimeoffset]::FromUnixTimeSeconds($epoch).LocalDateTime
        } catch { return }
    }
    $time = [datetimeoffset]::MinValue
    if([datetimeoffset]::TryParse([string]$Value,[ref]$time)) { $time.LocalDateTime }
}

function Get-CliResumePage([string]$Source,[int]$Count) {
    $commandArgs = @('session','list','--format','json','-n',"$Count")
    if($Source -eq 'KILO'){ $commandArgs += '--all' }
    $rows = Invoke-ResumeCliJson $Source $commandArgs
    foreach($entry in $rows) {
        if($entry.id -notmatch '^ses_[a-zA-Z0-9_-]+$') { continue }
        $activityDate = Convert-ResumeTime $entry.updated
        if(!$activityDate){ $activityDate = Convert-ResumeTime $entry.time.updated }
        if(!$activityDate){ $activityDate = Convert-ResumeTime $entry.created }
        if(!$activityDate){ $activityDate = Convert-ResumeTime $entry.time.created }
        if($activityDate){ New-ResumeRow $Source $entry.id $activityDate $entry.title $entry.directory }
    }
}

function Get-ResumeView {
    param(
        [ValidateSet('Recent','Today','Source')][string]$View,
        [ValidateSet('AGY','CLAUDE','CODEX','CODEX2','CODEX3','OPENCODE','OPENCODE2','OPENCODE3','KILO')][string]$Source,
        [datetime]$Now=(Get-Date)
    )
    if($View -eq 'Source' -and !$Source){ throw 'Source view needs a CLI source.' }
    $sources = if($View -eq 'Source'){ @($Source) }else{ $script:ResumeSources }
    $day = $Now.Date
    $rows = @(foreach($cli in $sources) {
        $limit = if($View -eq 'Source'){20}elseif($View -eq 'Recent'){4}else{32}
        if($cli -in $script:ResumeExternalSources) {
            try {
                do {
                    $page = @(Sort-ResumeRows @(Get-CliResumePage $cli $limit))
                    $moreToday = $View -eq 'Today' -and $page.Count -ge $limit -and $page[-1].Date -ge $day
                    if($moreToday){ $limit *= 2 }
                } while($moreToday)
            } catch {
                Write-Warning "Could not read $($script:ResumeLabels[$cli]) sessions: $($_.Exception.Message -replace '[\r\n]+',' ')"
                continue
            }
        } else {
            $page = @(Sort-ResumeRows @(Get-LocalResumeRows $cli))
        }
        if($View -eq 'Today') {
            $page | Where-Object { $_.Date -ge $day -and $_.Date -lt $day.AddDays(1) }
        } else {
            $page | Select-Object -First $limit
        }
    })
    Sort-ResumeRows $rows
}

function Quote-ResumeArgument([string]$Value) {
    "'" + $Value.Replace("'","''") + "'"
}

function Start-SelectedResume($Row) {
    Assert-ResumeSessionId $Row
    $cmd = switch($Row.Source) {
        AGY { 'agy --conversation ' }
        CLAUDE { 'resume-claude ' }
        CODEX { 'codex resume ' }
        CODEX2 { 'codex2 resume ' }
        CODEX3 { 'codex3 resume ' }
        OPENCODE { 'opencode -s ' }
        OPENCODE2 { 'opencode2 -s ' }
        OPENCODE3 { 'opencode3 -s ' }
        KILO { 'kilo --session ' }
        default { throw 'Unknown session source.' }
    }
    $scriptText = ''
    if($Row.Directory -and (Test-Path -LiteralPath $Row.Directory -PathType Container)) {
        $scriptText += 'Set-Location -LiteralPath ' + (Quote-ResumeArgument $Row.Directory) + '; '
    }
    if($Row.CodexHome) {
        $scriptText += '$env:CODEX_HOME = ' + (Quote-ResumeArgument $Row.CodexHome) + '; '
    }
    $scriptText += $cmd + (Quote-ResumeArgument $Row.Id)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($scriptText))
    $shellExe = (Get-Process -Id $PID).Path
    $shellArgs = "-NoLogo -NoExit -EncodedCommand $encoded"
    $wt = Get-Command wt.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if($wt) {
        Start-Process -FilePath $wt.Source -ArgumentList ('-w 0 new-tab "'+$shellExe+'" '+$shellArgs)
    } else {
        Start-Process -FilePath $shellExe -ArgumentList $shellArgs
    }
}

function Get-ResumeDisplayText($Row) {
    $value = ($Row.Title -replace '[\p{Cc}\p{Cf}]', ' ').Trim()
    if(!$value){ $value=$Row.Id }
    if($value.Length -gt 80){ $value=$value.Substring(0,77)+'...' }
    $value
}

function Read-ResumeSource {
    Write-Host "Select a CLI / model source (latest 20):" -ForegroundColor Cyan
    for($i=0;$i -lt $script:ResumeSources.Count;$i++){
        Write-Host (' [{0}] {1}' -f ($i+1),$script:ResumeLabels[$script:ResumeSources[$i]])
    }
    $answer = ([string](Read-Host 'Source number (Enter to cancel)')).Trim()
    $n = 0
    if([int]::TryParse($answer,[ref]$n) -and $n -ge 1 -and $n -le $script:ResumeSources.Count){
        $script:ResumeSources[$n-1]
    }
}

function Invoke-ResumeMenu {
    try { $Host.UI.RawUI.WindowTitle = 'PIKA POKE - AI Session Resumer' } catch {}
    $view = 'Recent'
    $source = $null
    $notice = ''
    $viewCache = @{}
    while($true) {
        try { Clear-Host } catch {}
        Write-Host '=== PIKA POKE - AI SESSION RESUMER ===' -ForegroundColor Cyan
        if($view -eq 'Today'){ $heading="Today's activity - $(Get-Date -Format 'ddd, dd MMM yyyy')" }
        elseif($view -eq 'Source'){ $heading="$($script:ResumeLabels[$source]) - latest 20" }
        else{ $heading='Recent sessions - up to 4 per CLI' }
        Write-Host ("  $heading | newest first") -ForegroundColor Yellow
        $params=@{View=$view}
        if($view -eq 'Source'){ $params.Source=$source }
        $cacheKey = if($view -eq 'Source') { "Source:$source" }
            elseif($view -eq 'Today') { Get-Date -Format "yyyyMMdd'-Today'" }
            else { 'Recent' }
        if(!$viewCache.ContainsKey($cacheKey)){ $viewCache[$cacheKey]=@(Get-ResumeView @params) }
        $rows = $viewCache[$cacheKey]
        if(!$rows.Count){ Write-Host '  No sessions in this view.' -ForegroundColor DarkGray }
        for($i=0;$i -lt $rows.Count;$i++){
            $row=$rows[$i]
            Write-Host (' [{0,2}] {1,-10} {2:MMM dd HH:mm}  {3}' -f ($i+1),$row.Source,$row.Date,(Get-ResumeDisplayText $row))
        }
        if($notice){ Write-Host ("  "+$notice) -ForegroundColor Yellow; $notice='' }
        Write-Host ''
        Write-Host " [T] Today's sessions    [S] By CLI / model source    [V] View transcript (.txt)"
        Write-Host ' [M] Main menu           [R] Refresh    [Q] Quit'
        $choice = ([string](Read-Host 'Enter a session number or menu letter')).Trim().ToUpperInvariant()
        switch($choice) {
            'Q' { return }
            'R' { $viewCache.Clear(); continue }
            'M' { $view='Recent'; continue }
            'T' { $view='Today'; continue }
            'S' {
                $picked=Read-ResumeSource
                if($picked){ $source=$picked; $view='Source' }
                continue
            }
            'V' {
                if(!$rows.Count){ $notice='There is no session in this view to open.'; continue }
                $selection=([string](Read-Host 'Session number for transcript (Enter to cancel)')).Trim()
                if(!$selection){ continue }
                $n=0
                if(![int]::TryParse($selection,[ref]$n) -or $n -lt 1 -or $n -gt $rows.Count){
                    $notice='Invalid transcript session number.'
                    continue
                }
                try {
                    Write-Host '  Preparing the saved transcript...' -ForegroundColor DarkGray
                    [void](Open-ResumeTranscript $rows[$n-1])
                    $notice='Opened the saved transcript in Notepad. No session was started.'
                } catch { $notice="Could not open transcript: $($_.Exception.Message)" }
                continue
            }
            default {
                $n=0
                if([int]::TryParse($choice,[ref]$n) -and $n -ge 1 -and $n -le $rows.Count){
                    try {
                        Start-SelectedResume $rows[$n-1]
                        $notice="Opening $($rows[$n-1].Source) session in a terminal."
                    } catch { $notice="Could not open session: $($_.Exception.Message)" }
                } else { $notice='Invalid selection.' }
            }
        }
    }
}

if(!$LibraryOnly){ Invoke-ResumeMenu }
