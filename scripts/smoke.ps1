# Solar_Clerk/scripts/smoke.ps1
# powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1
# powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1 -BaseUrl https://xxxx.execute-api.ap-southeast-2.amazonaws.com
<#
.SYNOPSIS
    Solar Clerk end-to-end smoke: health, a pinned preset run, the evidence list, a
    session-isolation check and a refused import.
.DESCRIPTION
    Spec: ROADMAP.md section 4 ("scripts/smoke.ps1 checks health, core run, evidence,
    ready and refused import") and section 8 ("end to end"). One PASS or FAIL line per
    check, then a summary; the exit code is the number of failures, so a CI step or a
    human can tell at a glance. Nothing here prints a session id, a header or a body.
    Runs unchanged on Windows PowerShell 5.1 and PowerShell 7: every request goes
    through System.Net.HttpWebRequest, so a 4xx is one exception path in both, the
    status code comes from the exception response and the body from a StreamReader.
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

# Windows PowerShell 5.1 defaults to Ssl3/Tls, which API Gateway rejects, and waits on
# an Expect: 100-continue round trip for every POST body.
try {
    $script:Tls = [System.Net.ServicePointManager]::SecurityProtocol -bor
        [System.Net.SecurityProtocolType]::Tls12
    [System.Net.ServicePointManager]::SecurityProtocol = $script:Tls
    [System.Net.ServicePointManager]::Expect100Continue = $false
}
catch {
    Write-Verbose ("could not raise the TLS floor: " + $_.Exception.Message)
}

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

function Read-Body($Response) {
    # Both PowerShell 5.1 (HttpWebResponse) and 7 hand back a readable stream here.
    if ($null -eq $Response) { return "" }
    $stream = $null
    $reader = $null
    try {
        $stream = $Response.GetResponseStream()
        if ($null -eq $stream) { return "" }
        $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
        return $reader.ReadToEnd()
    }
    finally {
        if ($null -ne $reader) { $reader.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        $Body = $null,
        [hashtable]$Headers = @{}
    )
    $uri = $BaseUrl.TrimEnd("/") + $Path
    $request = [System.Net.WebRequest]::Create($uri)
    $request.Method = $Method
    $request.Timeout = 30000
    $request.ReadWriteTimeout = 30000
    $request.AllowAutoRedirect = $true
    $request.UserAgent = "solar-clerk-smoke/1"
    foreach ($name in $Headers.Keys) {
        # Content-Type is a restricted header: it needs the property, not the collection.
        if ([string]$name -ieq "Content-Type") { $request.ContentType = [string]$Headers[$name] }
        else { $request.Headers[[string]$name] = [string]$Headers[$name] }
    }
    if ($null -ne $Body) {
        $json = $Body | ConvertTo-Json -Depth 8 -Compress
        [byte[]]$bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
        $request.ContentType = "application/json"
        $request.ContentLength = $bytes.Length
        $stream = $request.GetRequestStream()
        try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
    }
    $response = $null
    try {
        $response = $request.GetResponse()
    }
    catch [System.Net.WebException] {
        # A 4xx/5xx is a WebException; its Response still carries the status and body.
        $response = $_.Exception.Response
        if ($null -eq $response) { throw }
    }
    try {
        $status = [int]$response.StatusCode
        $text = Read-Body $response
    }
    finally {
        if ($null -ne $response) { $response.Close() }
    }
    return [pscustomobject]@{
        Status = $status
        Body = (Read-Json $text)
        Raw = $text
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
    # ConvertFrom-Json turns an ISO timestamp into a DateTime on both hosts, so the
    # pinned clock is read from the raw body, not from the parsed value.
    if ($run.Raw -notmatch '"clock"\s*:\s*"2024-01-14T13:00') {
        throw ("clock is " + $run.Body.source.clock)
    }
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
    [byte[]]$png = [byte[]](0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A) + [byte[]]::new(40)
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
