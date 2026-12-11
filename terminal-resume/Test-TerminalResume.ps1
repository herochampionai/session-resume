$ErrorActionPreference = 'Stop'

. (Join-Path $PSScriptRoot 'resume-on-boot.ps1') -LibraryOnly

$script:fixtureClock = [datetime]::Today.AddHours(12)
$script:fixtureId = '11111111-0000-0000-0000-000000000000'

function Get-CliResumePage($Source,$Count) {
    if ($Source -ne 'KILO') { return }
    for ($i = 0; $i -lt [math]::Min(47,$Count); $i++) {
        $when = if ($i -lt 40) { $script:fixtureClock.AddMinutes(-$i) } else { $script:fixtureClock.Date.AddMinutes(-$i) }
        New-ResumeRow KILO "ses_fixture$i" $when
    }
}
function Get-LocalResumeRows($Source) {
    if ($Source -ne 'AGY') { return }
    foreach ($i in 24..0) {
        New-ResumeRow AGY ('11111111-0000-0000-0000-{0:000000000000}' -f $i) $script:fixtureClock.AddMinutes(-$i)
    }
}

$main = @(Get-ResumeView -View Recent -Now $script:fixtureClock)
if (@($main | Where-Object Source -eq KILO).Count -ne 4) { throw 'The main view did not show four Kilo sessions.' }
$agy = @(Get-ResumeView -View Source -Source AGY -Now $script:fixtureClock)
if ($agy.Count -ne 20 -or $agy[0].Id -ne $script:fixtureId) { throw 'AGY source limit or date ordering failed.' }
$today = @(Get-ResumeView -View Today -Now $script:fixtureClock)
if (@($today | Where-Object Source -eq KILO).Count -ne 40 -or @($today | Where-Object { $_.Date.Date -ne $script:fixtureClock.Date }).Count) {
    throw 'Today pagination or local-date filtering failed.'
}

$script:fixtureActions = @()
$script:fixtureKeys = [Collections.Generic.Queue[string]]::new()
foreach ($key in 'S','1','V','2','1','T','M','R','Q') { $script:fixtureKeys.Enqueue($key) }
function Read-Host { param([string]$Prompt) $script:fixtureKeys.Dequeue() }
function Clear-Host {}
function Open-ResumeTranscript($Row) { $script:fixtureActions += "view:$($Row.Id)" }
function Start-SelectedResume($Row) { $script:fixtureActions += "resume:$($Row.Id)" }
$rendered = @(Invoke-ResumeMenu 6>&1 | ForEach-Object { [string]$_ })
if (($script:fixtureActions -join '|') -ne 'view:11111111-0000-0000-0000-000000000001|resume:11111111-0000-0000-0000-000000000000' -or
    -not ($rendered -match "Today's activity") -or ($rendered -match 'Resume ALL')) {
    throw 'The transcript and resume actions did not stay separate.'
}

$tmp = Join-Path ([IO.Path]::GetTempPath()) ('terminal-resume-test-'+[guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($tmp)
$logPath = Join-Path $tmp 'fixture.jsonl'
$txtPath = $null
$log = [IO.File]::Open($logPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::ReadWrite,[IO.FileShare]::Read)
try {
    $fixture = @(
        @{type='response_item';payload=@{type='message';role='user';content=@(@{type='input_text';text='Unicode fixture 文'})}},
        @{type='response_item';payload=@{type='message';role='developer';content=@(@{type='input_text';text='omit metadata'})}},
        @{type='response_item';payload=@{type='function_call_output';output='saved tool event'}},
        @{type='response_item';payload=@{type='message';role='assistant';content=@(@{type='output_text';text='final fixture message'})}}
    )
    $bytes = [Text.Encoding]::UTF8.GetBytes((($fixture | ForEach-Object { $_ | ConvertTo-Json -Depth 6 -Compress }) -join "`n") + "`n")
    $log.Write($bytes,0,$bytes.Length)
    $log.Flush()
    $row = New-ResumeRow CODEX3 $script:fixtureId $script:fixtureClock -LogPath $logPath
    $txtPath = Export-ResumeTranscript -Row $row -OutputDirectory $tmp
    $text = [IO.File]::ReadAllText($txtPath)
    if ($text -notmatch 'Unicode fixture 文' -or $text -notmatch 'saved tool event' -or $text -notmatch 'final fixture message' -or $text -match 'omit metadata') {
        throw 'Open-log UTF-8 transcript rendering failed.'
    }
    $rejected = $false
    try { Assert-ResumeSessionId (New-ResumeRow OPENCODE2 'ses_bad;extra' $script:fixtureClock) } catch { $rejected = $true }
    if (!$rejected) { throw 'An invalid session ID was accepted.' }
} finally {
    $log.Dispose()
    if ($txtPath) { [IO.File]::Delete($txtPath) }
    [IO.File]::Delete($logPath)
    [IO.Directory]::Delete($tmp)
}

Write-Output 'Terminal Resume fixtures passed. No real sessions were read or launched.'
