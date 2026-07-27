param(
    [Parameter(Mandatory = $true)]
    [string]$Executable
)

$ErrorActionPreference = "Stop"
$tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd("\")
$smokeRoot = Join-Path $tempBase ("BigboxSmoke-" + [guid]::NewGuid().ToString("N"))
$workspace = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$executablePath = [IO.Path]::GetFullPath($Executable)

if (-not (Test-Path -LiteralPath $executablePath -PathType Leaf)) {
    throw "Packaged executable was not found: $executablePath"
}

New-Item -ItemType Directory -Path $smokeRoot | Out-Null
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = ([Net.IPEndPoint]$listener.LocalEndpoint).Port
$listener.Stop()
$launched = $null
$report = $null

try {
    $env:WEB_HOST = "127.0.0.1"
    $env:WEB_PORT = [string]$port
    $env:LLM_PROVIDER = "local"
    $env:MEMORY_BACKEND = "local"
    $env:BIGBOX_MEMORY_DIR = Join-Path $smokeRoot "data"
    $env:USAGE_LOG_PATH = Join-Path $smokeRoot "usage.jsonl"
    $env:AGENT_WORKSPACE = $workspace

    $launched = Start-Process `
        -FilePath $executablePath `
        -ArgumentList "--web" `
        -WorkingDirectory $workspace `
        -WindowStyle Hidden `
        -PassThru

    $baseUrl = "http://127.0.0.1:$port"
    $status = $null
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        try {
            $status = Invoke-RestMethod -Uri "$baseUrl/api/status" -TimeoutSec 2
            break
        }
        catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if ($null -eq $status) {
        throw "Packaged web server did not become ready"
    }

    $idle = Get-Process -Id $launched.Id
    $xlsx = Join-Path $smokeRoot "probe.xlsx"
    python -c (
        "from openpyxl import Workbook; import sys; " +
        "book=Workbook(); book.active.append(['project','status']); " +
        "book.active.append(['Bigbox','optimized']); book.save(sys.argv[1])"
    ) $xlsx
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create XLSX fixture"
    }

    $uploadBody = @{
        filename = "probe.xlsx"
        content_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        data_base64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($xlsx))
    } | ConvertTo-Json -Compress
    $upload = Invoke-RestMethod `
        -Uri "$baseUrl/api/attachments" `
        -Method Post `
        -ContentType "application/json" `
        -Body $uploadBody `
        -TimeoutSec 10

    $chatBody = @{
        message = "Read the attachment and confirm its content"
        thread_id = "packaged-memory-smoke"
        attachment_ids = @($upload.id)
    } | ConvertTo-Json -Compress
    $chat = Invoke-RestMethod `
        -Uri "$baseUrl/api/chat" `
        -Method Post `
        -ContentType "application/json" `
        -Body $chatBody `
        -TimeoutSec 30

    $after = Get-Process -Id $launched.Id
    $heavyModules = @(
        $after.Modules |
            Where-Object { $_.ModuleName -match "numpy|openblas" } |
            Select-Object -ExpandProperty ModuleName
    )
    $report = [pscustomobject]@{
        PID = $launched.Id
        Port = $port
        StatusProvider = $status.provider
        MemoryBackend = $status.memory
        ChatStatus = $chat.output.status
        IdleWorkingMB = [math]::Round($idle.WorkingSet64 / 1MB, 1)
        IdlePrivateMB = [math]::Round($idle.PrivateMemorySize64 / 1MB, 1)
        IdleThreads = $idle.Threads.Count
        AfterXlsxWorkingMB = [math]::Round($after.WorkingSet64 / 1MB, 1)
        AfterXlsxPrivateMB = [math]::Round($after.PrivateMemorySize64 / 1MB, 1)
        AfterXlsxThreads = $after.Threads.Count
        HeavyModules = $heavyModules -join ","
    }
}
finally {
    if ($null -ne $launched -and -not $launched.HasExited) {
        Stop-Process -Id $launched.Id -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $launched.Id -Timeout 10 -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $smokeRoot) {
        $resolved = (Resolve-Path -LiteralPath $smokeRoot).Path
        if ($resolved.StartsWith(
            $tempBase + "\",
            [StringComparison]::OrdinalIgnoreCase
        )) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
        else {
            throw "Refusing to remove unexpected smoke path: $resolved"
        }
    }
}

$report | Format-List
