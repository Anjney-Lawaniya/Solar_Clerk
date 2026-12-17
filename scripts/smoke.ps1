# Solar_Clerk/scripts/smoke.ps1
# powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1
# powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1 -BaseUrl https://xxxx.execute-api.ap-south-1.amazonaws.com
<#
.SYNOPSIS
    Solar Clerk end-to-end smoke: health, a pinned preset run, the evidence list, a
    session-isolation check and a refused import.
.DESCRIPTION
    Spec: ROADMAP.md section 4 ("scripts/smoke.ps1 checks health, core run, evidence,
    ready and refused import") and section 8 ("end to end"). One PASS or FAIL line per
    check, then a summary; the exit code is the number of failures, so a CI step or a
    human can tell at a glance. Nothing here prints a session id, a header or a body.
.PARAMETER BaseUrl
    API root. Defaults to the local Plan B server started with
    `python -m backend.api --serve --port 8000`.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8000"
)

$ErrorActionPreference = "Stop"
$script:Passed = 0
$script:Failed = 0
$script:RunId = $null
$script:Session = [guid]::NewGuid().ToString()
$script:Other = [guid]::NewGuid().ToString()
$script:Key = [guid]::NewGuid().ToString()

function Write-Pass([string]$Name) {
    $script:Passed = $script:Passed + 1
    Write-Host ("PASS " + $Name) -ForegroundColor Green
}

function Write-Fail([string]$Name, [string]$Detail) {
    $script:Failed = $script:Failed + 1
    Write-Host ("FAIL " + $Name + " :: " + $Detail) -ForegroundColor Red
}

function Check([string]$Name, [scriptblock]$Test) {
    try {
        $result = & $Test
        if ($result -eq $false) { throw "assertion returned false" }
        Write-Pass $Name
    }
    catch {
        Write-Fail $Name $_.Exception.Message
    }
}

function Read-Json([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    return ($Text | ConvertFrom-Json)
}

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        $Body = $null,
        [hashtable]$Headers = @{}
    )
    $uri = $BaseUrl.TrimEnd("/") + $Path
    $request = @{
        Uri = $uri
        Method = $Method
        UseBasicParsing = $true
        Headers = $Headers
        TimeoutSec = 30
    }
    if ($null -ne $Body) {
        $request["Body"] = ($Body | ConvertTo-Json -Depth 8 -Compress)
        $request["ContentType"] = "application/json"
    }
    try {
        $response = Invoke-WebRequest @request
        return [pscustomobject]@{
            Status = [int]$response.StatusCode
            Body = (Read-Json ([string]$response.Content))
        }
    }
    catch {
        $web = $_.Exception.Response
        if ($null -eq $web) { throw }
        $text = ""
        if ($null -ne $web.PSObject.Properties["Content"] -and $null -ne $web.Content) {
            $text = [string]$web.Content
        }
        elseif ($null -ne $web.GetResponseStream) {
            $reader = New-Object System.IO.StreamReader($web.GetResponseStream())
            $text = $reader.ReadToEnd()
            $reader.Close()
        }
        return [pscustomobject]@{ Status = [int]$web.StatusCode; Body = (Read-Json $text) }
    }
}

Write-Host ("Solar Clerk smoke against " + $BaseUrl)

# 1. Health. A false capability means this deployment cannot serve that path.
Check "health answers with v1 and a build id" {
    $health = Invoke-Api -Method GET -Path "/v1/health"
    if ($health.Status -ne 200) { throw ("status " + $health.Status) }
    if ($health.Body.ok -ne $true) { throw "ok is not true" }
    if ($health.Body.v -ne 1) { throw "v is not 1" }
    if ([string]::IsNullOrWhiteSpace([string]$health.Body.build)) { throw "no build id" }
    Write-Host ("      build=" + $health.Body.build + " ai=" + $health.Body.ai_enabled +
        " workflow=" + $health.Body.workflow_enabled + " evidence=" + $health.Body.evidence_enabled)
    return $true
}

# 2. The locked delhi-fog preset, with an evidence receipt.
Check "delhi-fog preset returns a complete replay ledger" {
    $body = @{
        v = 1
        source = @{ kind = "preset"; preset_id = "delhi-fog" }
        save_evidence = $true
        tariff_inr_kwh = 8
    }
    $headers = @{ "X-Solar-Session" = $script:Session; "Idempotency-Key" = $script:Key }
    $run = Invoke-Api -Method POST -Path "/v1/runs" -Body $body -Headers $headers
    if ($run.Status -ne 200) { throw ("status " + $run.Status) }
    if ($run.Body.source.weather -ne "replay") { throw ("weather is " + $run.Body.source.weather) }
    if ($run.Body.source.clock -notlike "2024-01-14T13:00*") { throw ("clock is " + $run.Body.source.clock) }
    if ($null -eq $run.Body.forecast) { throw "forecast is null" }
    if (@($run.Body.forecast).Count -ne 72) { throw ("forecast has " + @($run.Body.forecast).Count + " rows") }
    if (@($run.Body.history_days).Count -lt 1) { throw "no history day" }
    if ([string]::IsNullOrWhiteSpace([string]$run.Body.action.code)) { throw "no action code" }
    if ([string]::IsNullOrWhiteSpace([string]$run.Body.brief.hi)) { throw "no Hindi brief" }
    $script:RunId = [string]$run.Body.run_id
    Write-Host ("      run=" + $script:RunId + " action=" + $run.Body.action.code +
        " target=" + $run.Body.backup.target_pct + " warnings=" + ($run.Body.warnings -join ","))
    return $true
}

# 3. The evidence list sees this session's receipt.
Check "evidence list shows the saved receipt" {
    $headers = @{ "X-Solar-Session" = $script:Session }
    $list = Invoke-Api -Method GET -Path "/v1/evidence" -Headers $headers
    if ($list.Status -ne 200) { throw ("status " + $list.Status) }
    if (@($list.Body.items).Count -lt 1) { throw "no evidence item" }
    $match = @($list.Body.items | Where-Object { $_.run_id -eq $script:RunId })
    if ($match.Count -lt 1) { throw "this run is not in the list" }
    return $true
}

# 4. Session isolation: a second capability sees nothing, and none is refused.
Check "a different session sees no evidence" {
    $headers = @{ "X-Solar-Session" = $script:Other }
    $list = Invoke-Api -Method GET -Path "/v1/evidence" -Headers $headers
    if ($list.Status -ne 200) { throw ("status " + $list.Status) }
    if (@($list.Body.items).Count -ne 0) { throw ("saw " + @($list.Body.items).Count + " items") }
    return $true
}

Check "evidence without a session is refused" {
    $list = Invoke-Api -Method GET -Path "/v1/evidence"
    if ($list.Status -ne 400) { throw ("status " + $list.Status) }
    if ($list.Body.error.code -ne "BAD_REQUEST") { throw ("code " + $list.Body.error.code) }
    return $true
}

# 5. A non-table image must not become readings: REFUSED with a reason code, or a
#    review the human still has to confirm. Either way the job is terminal.
Check "an unusable image import ends refused or in review" {
    $png = [byte[]](0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A) + [byte[]](@(1..40) | ForEach-Object { 0 })
    $body = @{
        v = 1
        mime = "image/png"
        data_b64 = [Convert]::ToBase64String($png)
        consent = $true
        site_ratings = @{ dc_kwp = 3; ac_kw = 3 }
    }
    $headers = @{ "X-Solar-Session" = $script:Session; "Idempotency-Key" = $script:Key }
    $upload = Invoke-Api -Method POST -Path "/v1/imports" -Body $body -Headers $headers
    if ($upload.Status -ne 202) { throw ("status " + $upload.Status) }
    $importId = [string]$upload.Body.import_id
    if ($importId -notlike "imp_*") { throw "no import id" }
    $allowed = @("NOT_TABLE", "INVALID_SCHEMA", "UNIT_OR_METER", "DATE_OR_ORDER",
        "COUNTER_RESET", "PHYSICAL_BOUND", "MANUAL_CHECK", "AI_UNAVAILABLE", "TIMEOUT")
    $status = $null
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        $poll = Invoke-Api -Method GET -Path ("/v1/imports/" + $importId) -Headers $headers
        if ($poll.Status -ne 200) { throw ("poll status " + $poll.Status) }
        $status = $poll
        if ($status.Body.status -ne "PENDING" -and $status.Body.status -ne "PROCESSING") { break }
        Start-Sleep -Milliseconds 500
    }
    if ($null -eq $status) { throw "no status read" }
    if ($status.Body.status -eq "REFUSED") {
        if ($allowed -notcontains $status.Body.reason) { throw ("reason " + $status.Body.reason) }
    }
    elseif ($status.Body.status -eq "REVIEW_REQUIRED") {
        if (@($status.Body.rows).Count -lt 1) { throw "review without rows" }
        Write-Host "      AI accepted the fixture: review rows still need a human"
    }
    else {
        throw ("job stayed " + $status.Body.status)
    }
    Write-Host ("      import=" + $importId + " status=" + $status.Body.status +
        " reason=" + $status.Body.reason)
    $otherHeaders = @{ "X-Solar-Session" = $script:Other }
    $hidden = Invoke-Api -Method GET -Path ("/v1/imports/" + $importId) -Headers $otherHeaders
    if ($hidden.Status -ne 404) { throw ("cross-session read gave " + $hidden.Status) }
    return $true
}

Write-Host ""
if ($script:Failed -eq 0) {
    Write-Host ("SMOKE PASS: " + $script:Passed + " checks, 0 failures") -ForegroundColor Green
}
else {
    Write-Host ("SMOKE FAIL: " + $script:Passed + " passed, " + $script:Failed + " failed") -ForegroundColor Red
}
exit $script:Failed
