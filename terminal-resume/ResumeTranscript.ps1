# Metadata-only CLI calls and local transcript rendering for the terminal resume menu.

function Assert-ResumeSessionId($Row) {
    if($Row.Source -notin $script:ResumeSources){ throw 'Unknown CLI source.' }
    if($Row.Source -in $script:ResumeExternalSources) {
        if($Row.Id -notmatch '^ses_[a-zA-Z0-9_-]+$'){ throw 'Invalid session ID.' }
    } elseif($Row.Id -notmatch "^$script:ResumeUuid$") { throw 'Invalid session ID.' }
}

function Invoke-ResumeCliJson([string]$Source,[string[]]$CommandArgs,[string]$Directory) {
    if($Source -notin $script:ResumeExternalSources){ throw 'Unknown external CLI.' }
    $cliName=$Source.ToLowerInvariant()
    $command = Get-Command $cliName -CommandType Application,ExternalScript -ErrorAction SilentlyContinue |
        Select-Object -First 1
    $commandPath=$command.Source
    if(!$commandPath) {
        if($Source -eq 'KILO') { $commandPath=Join-Path $env:APPDATA 'npm\kilo.ps1' }
        else { $commandPath=Join-Path $env:USERPROFILE ('.local\bin\'+$cliName+'.ps1') }
        if(!(Test-Path -LiteralPath $commandPath -PathType Leaf)){ throw "$Source is not installed." }
    }
    # The profile wrappers change process-level environment variables. Run them
    # in a child PowerShell so identities and settings never bleed into another row.
    $payload = ''
    if($Directory -and (Test-Path -LiteralPath $Directory -PathType Container)){
        $payload = 'Set-Location -LiteralPath '+(Quote-ResumeArgument $Directory)+'; '
    }
    $payload += '& '+(Quote-ResumeArgument $commandPath)+' --pure '
    $payload += (($CommandArgs | ForEach-Object { Quote-ResumeArgument $_ }) -join ' ')
    $payload += '; exit $LASTEXITCODE'
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($payload))
    $shellExe = (Get-Process -Id $PID).Path
    $raw = (& $shellExe -NoLogo -NoProfile -NonInteractive -EncodedCommand $encoded 2>$null) -join "`n"
    if($LASTEXITCODE -ne 0){ throw "$Source could not read the selected session data (exit $LASTEXITCODE)." }
    if(!$raw.Trim()){ return }
    try { ConvertFrom-Json -InputObject $raw -ErrorAction Stop }
    catch { throw "$Source returned invalid session JSON." }
}

function Find-ResumeTranscriptLog($Row) {
    if($Row.Source -ne 'AGY'){
        if($Row.LogPath -and (Test-Path -LiteralPath $Row.LogPath -PathType Leaf)){ return $Row.LogPath }
        throw 'The original session log is no longer at its saved path. Refresh the menu and try again.'
    }
    $localRoot=Join-Path $env:USERPROFILE '.gemini\antigravity-cli\brain'
    $archiveRoot=Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'sessions history\Agents Chats Exported\gemini-antigravity\brain'
    foreach($root in $localRoot,$archiveRoot) {
        $folder=Join-Path $root $Row.Id
        foreach($relative in '.system_generated\logs\transcript_full.jsonl','transcript_full.jsonl',
                '.system_generated\logs\transcript.jsonl','transcript.jsonl'){
            $candidate=Join-Path $folder $relative
            if((Test-Path -LiteralPath $candidate -PathType Leaf) -and
                (Get-Item -LiteralPath $candidate).Length -gt 0) { return $candidate }
        }
    }
    throw 'No saved AGY text transcript was found for this session.'
}

function Write-ResumeValue([IO.TextWriter]$Writer,$Value) {
    if($null -eq $Value){ return }
    if($Value -is [string]){ $Writer.WriteLine($Value); return }
    $Writer.WriteLine((ConvertTo-Json -InputObject $Value -Compress -Depth 100 -WarningAction SilentlyContinue))
}

function Write-ResumeTextBlocks([IO.TextWriter]$Writer,$Blocks) {
    if($null -eq $Blocks){ return }
    foreach($block in $Blocks) {
        if($null -eq $block){ continue }
        if($block -is [string]){ $Writer.WriteLine($block); continue }
        switch -Regex ([string]$block.type) {
            '^(?:text|input_text|output_text)$' { Write-ResumeValue $Writer $block.text; break }
            '^(?:thinking|redacted_thinking|reasoning|step-start|step-finish|compaction)$' { break }
            '^(?:input_image|image|file|audio|input_audio)$' { $Writer.WriteLine('[Attachment omitted from plain text]'); break }
            '^tool_use$' {
                $Writer.WriteLine(('[Tool call: {0}]' -f $block.name))
                Write-ResumeValue $Writer $block.input
                break
            }
            '^tool_result$' {
                $Writer.WriteLine('[Tool result]')
                Write-ResumeTextBlocks $Writer $block.content
                break
            }
            '^tool$' {
                $Writer.WriteLine(('[Tool: {0}]' -f $block.tool))
                Write-ResumeValue $Writer $block.state.input
                Write-ResumeValue $Writer $block.state.output
                Write-ResumeValue $Writer $block.state.error
                break
            }
            default {
                if($block.text -is [string]){ $Writer.WriteLine($block.text) }
                elseif($block.content -is [string]){ $Writer.WriteLine($block.content) }
            }
        }
    }
}

function Write-ResumeHeader([IO.TextWriter]$Writer,[string]$Role,$When) {
    $Writer.WriteLine()
    if($When){ $Writer.WriteLine(('=== {0} | {1} ===' -f $Role,$When)) }
    else { $Writer.WriteLine(('=== {0} ===' -f $Role)) }
}

function Write-ResumeCliTranscript([IO.TextWriter]$Writer,$Export) {
    $count=0
    foreach($message in $Export.messages){
        $role=[string]$message.info.role
        if($role -notin 'user','assistant','tool'){ continue }
        $stamp=Convert-ResumeTime $message.info.time.created
        Write-ResumeHeader $Writer $role.ToUpperInvariant() $stamp
        Write-ResumeTextBlocks $Writer $message.parts
        $count++
    }
    $count
}

function Write-ResumeJsonTranscript([IO.TextWriter]$Writer,[string]$Source,[string]$LogPath,[switch]$CodexFallback) {
    $count=0
    $unreadable=0
    # A CLI may still have the log open for writes while the transcript is requested.
    $shared = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $inputStream=[IO.File]::Open($LogPath,[IO.FileMode]::Open,[IO.FileAccess]::Read,$shared)
    $reader=[IO.StreamReader]::new($inputStream,[Text.Encoding]::UTF8,$true)
    try {
    while($null -ne ($line=$reader.ReadLine())){
        if(!$line.Trim()){ continue }
        try { $record=ConvertFrom-Json -InputObject $line -ErrorAction Stop }
        catch { $unreadable++; continue }
        if($Source -eq 'AGY'){
            if(!$record.content -or $record.type -match '(?i)reasoning|thinking|system_prompt'){ continue }
            $role=if($record.type -eq 'USER_INPUT'){'USER'}elseif($record.type){[string]$record.type}else{'MESSAGE'}
            Write-ResumeHeader $Writer $role $record.created_at
            Write-ResumeValue $Writer $record.content
            $count++
        } elseif($Source -eq 'CLAUDE'){
            if($record.type -notin 'user','assistant'){ continue }
            Write-ResumeHeader $Writer $record.type.ToUpperInvariant() $record.timestamp
            Write-ResumeTextBlocks $Writer $record.message.content
            $count++
        } else {
            $item=$record.payload
            if($CodexFallback){
                if($record.type -ne 'event_msg' -or $item.type -notin 'user_message','agent_message' -or !$item.message){ continue }
                $role=if($item.type -eq 'user_message'){'USER'}else{'ASSISTANT'}
                Write-ResumeHeader $Writer $role $record.timestamp
                Write-ResumeValue $Writer $item.message
                $count++
            } elseif($record.type -eq 'response_item') {
                if($item.type -eq 'message' -and $item.role -in 'user','assistant','tool'){
                    Write-ResumeHeader $Writer $item.role.ToUpperInvariant() $record.timestamp
                    Write-ResumeTextBlocks $Writer $item.content
                    $count++
                } elseif($item.type -in 'function_call','custom_tool_call','function_call_output','custom_tool_call_output') {
                    $label = if($item.name){"$($item.type): $($item.name)"}else{$item.type}
                    Write-ResumeHeader $Writer $label $record.timestamp
                    foreach($value in $item.arguments,$item.input,$item.output) { Write-ResumeValue $Writer $value }
                }
            }
        }
    }
    } finally { $reader.Dispose() }
    if($count -and $unreadable){
        $Writer.WriteLine()
        $Writer.WriteLine("[Skipped $unreadable incomplete or unreadable log record(s).]")
    }
    $count
}

function Export-ResumeTranscript {
    param(
        [Parameter(Mandatory)]$Row,
        [string]$OutputDirectory=(Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Terminal Resume\Transcripts')
    )
    Assert-ResumeSessionId $Row
    $isCli=$Row.Source -in $script:ResumeExternalSources
    if($isCli){
        $data=Invoke-ResumeCliJson $Row.Source @('export',$Row.Id) $Row.Directory
        if($null -eq $data -or $data.info.id -ne $Row.Id){ throw 'The CLI did not return the selected session.' }
    } else { $logPath=Find-ResumeTranscriptLog $Row }
    [void][IO.Directory]::CreateDirectory($OutputDirectory)
    $name=$Row.Source.ToLowerInvariant()+'-'+$Row.Id+'-'+[guid]::NewGuid().ToString('N').Substring(0,8)+'.txt'
    $destination=Join-Path $OutputDirectory $name
    $stream=[IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    $writer=[IO.StreamWriter]::new($stream,[Text.UTF8Encoding]::new($false))
    $complete=$false
    try {
        $writer.WriteLine(('Session transcript — {0}' -f $script:ResumeLabels[$Row.Source]))
        $writer.WriteLine(('ID: {0}' -f $Row.Id))
        $writer.WriteLine(('Saved activity: {0:yyyy-MM-dd HH:mm:ss}' -f $Row.Date))
        $writer.WriteLine('Plain text of the saved conversation and tool events; binary attachments and internal metadata are omitted.')
        $writer.Flush()
        $headerEnd=$stream.Position
        $count=if($isCli){ Write-ResumeCliTranscript $writer $data }
            else { Write-ResumeJsonTranscript $writer $Row.Source $logPath }
        if(!$count -and $Row.Source -in 'CODEX','CODEX2','CODEX3') {
            $writer.Flush()
            $stream.SetLength($headerEnd)
            $stream.Position=$headerEnd
            $count=Write-ResumeJsonTranscript $writer $Row.Source $logPath -CodexFallback
        }
        if(!$count){ throw 'There are no saved conversation messages to open for this session.' }
        $writer.Flush()
        $complete=$true
    } finally {
        $writer.Dispose()
        if(!$complete){ [IO.File]::Delete($destination) }
    }
    $destination
}

function Open-ResumeTranscript($Row) {
    $path=Export-ResumeTranscript -Row $Row
    Start-Process -FilePath 'notepad.exe' -ArgumentList ('"'+$path+'"')
    $path
}
