# Launch the installed console script from pwsh, independent of the AI tool's shell.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = Join-Path ([IO.Path]::GetTempPath()) ("Sevolo 中文 " + [guid]::NewGuid())
$source = Join-Path $PSScriptRoot '../examples/plugins/offline-demo'
New-Item -ItemType Directory -Path $root | Out-Null
Push-Location $root
try {
    Get-ChildItem Env:SEVOLO_* | Remove-Item
    $env:HOME = $env:USERPROFILE = $root
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $default = sevolo --self-check
    if ($LASTEXITCODE -or $default -notmatch 'Bash') { throw "Expected Git Bash or Bash: $default" }
    $ref = (sevolo install $source --json | ConvertFrom-Json).result.ref
    if (!$ref) { throw 'Package installation failed' }
    sevolo enable $ref --json
    sevolo config set api offline --json
    sevolo '第一轮测试'
    $first = (sevolo tasks --json | ConvertFrom-Json).result
    if ($first.tasks[0].status -ne 'succeeded') { throw 'Initial task failed' }
    $env:SEVOLO_BASH = (Get-Command pwsh -CommandType Application | Select-Object -First 1).Source
    $fallback = sevolo --self-check
    if ($LASTEXITCODE -or $fallback -notmatch 'pwsh') { throw "pwsh check failed: $fallback" }
    sevolo '第二轮测试'
    $stats = (sevolo stats --json | ConvertFrom-Json).result
    if ($stats.model_calls -ne 1 -or $stats.statuses.succeeded -ne 1) { throw 'Missing task counters' }
    $events = (sevolo events --session $first.session_id --json | ConvertFrom-Json).result.events
    if ($events[-1].kind -ne 'task.finished') { throw 'History was lost' }
    Write-Output 'pwsh launcher, both command backends and persistent records passed'
} finally {
    Pop-Location
    Remove-Item -Recurse -Force -LiteralPath $root
}
